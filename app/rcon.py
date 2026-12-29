"""Remote console of a CoD2 server (UDP)."""
import re
import socket
import time

PREFIX = b"\xff\xff\xff\xff"
STATUS = re.compile(r"^\s*(\d+)\s+(-?\d+)\s+(\S+)\s+(-?\d+)\s+(.*?)\s+(\d+)\s+"
                    r"(\d+\.\d+\.\d+\.\d+):(-?\d+)\s+(-?\d+)\s+(\d+)\s*$")


class RconError(Exception):
    pass


def send(address, port, password, command, timeout=1.5):
    """Send one command and return the reply text."""
    if not password:
        raise RconError("no RCON password is saved")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        parts = []
        try:
            s.connect((address, port))  # only accept replies from this server
            s.send(PREFIX + f"rcon {password} {command}".encode("cp1252", "replace"))
            while True:
                data = s.recv(65535)
                parts.append(data.removeprefix(PREFIX).removeprefix(b"print\n"))
                s.settimeout(0.3)  # long replies arrive in several packets
        except TimeoutError:
            if not parts:
                raise RconError("the server does not answer")
        except OSError:
            if not parts:  # Windows reports a closed port this way
                raise RconError("the server does not answer")
    text = b"".join(parts).decode("cp1252", "replace")
    if re.search(r"(bad|invalid|wrong)\W*(rcon)?\W*password", text, re.I):
        raise RconError("the RCON password is wrong")
    return text


def parse_status(text):
    """Return (map name, [{slot, guid, name, ip}])."""
    found = re.search(r"^map:\s*(\S+)", text, re.M)
    players = []
    for line in text.splitlines():
        m = STATUS.match(line)
        if m:
            players.append(dict(slot=int(m[1]), guid=m[4], name=re.sub(r"\^\d", "", m[5]).strip(), ip=m[7]))
    return (found[1] if found else ""), players


def status(address, port, password):
    text = send(address, port, password, "status")
    game_map, players = parse_status(text)
    if not game_map:
        raise RconError(f"unexpected reply: {text.strip()[:80] or 'empty'}")
    return game_map, players


def pause():
    """The game ignores RCON commands that follow each other too quickly."""
    time.sleep(0.7)
