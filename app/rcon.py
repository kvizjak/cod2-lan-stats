"""Remote console of a CoD2 server (UDP)."""
import re
import socket
import threading
from time import monotonic, sleep

PREFIX = b"\xff\xff\xff\xff"
STATUS = re.compile(r"^\s*(\d+)\s+(-?\d+)\s+(\S+)\s+(-?\d+)\s+(.*?)\s+(\d+)\s+"
                    r"(\d+\.\d+\.\d+\.\d+):(-?\d+)\s+(-?\d+)\s+(\d+)\s*$")


# The game silently ignores a command that comes less than 0.5 seconds after the previous one.
GAP = 0.7
_servers = {}  # (address, port) -> [lock, time of the last command]
_servers_lock = threading.Lock()


class RconError(Exception):
    pass


class NoAnswer(RconError):
    pass


def send(address, port, password, command, timeout=1.5, tries=3):
    """Send one command and return the reply text.

    Commands to the same server are spaced out, also when several threads send them. A command without an
    answer is sent again, so use tries=1 for a command that must not run twice.
    """
    if not password:
        raise RconError("no RCON password is saved")
    with _servers_lock:
        server = _servers.setdefault((address, port), [threading.Lock(), 0.0])
    with server[0]:
        for attempt in range(tries):
            sleep(max(0, server[1] + GAP - monotonic()))
            server[1] = monotonic()
            try:
                return _send_once(address, port, password, command, timeout)
            except NoAnswer:
                if attempt == tries - 1:
                    raise


def _send_once(address, port, password, command, timeout):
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
                raise NoAnswer("the server does not answer")
        except OSError:
            if not parts:  # Windows reports a closed port this way
                raise NoAnswer("the server does not answer")
    text = b"".join(parts).decode("cp1252", "replace")
    if re.search(r"(bad|invalid|wrong)\W*(rcon)?\W*password", text, re.I):
        raise RconError("the RCON password is wrong")
    return text


def parse_status(text):
    """Return (map name, [{slot, score, guid, name, ip}])."""
    found = re.search(r"^map:\s*(\S+)", text, re.M)
    players = []
    for line in text.splitlines():
        m = STATUS.match(line)
        if m:
            players.append(dict(slot=int(m[1]), score=int(m[2]), guid=m[4], name=re.sub(r"\^\d", "", m[5]).strip(), ip=m[7]))
    return (found[1] if found else ""), players


def has_value(address, port, password, name, value):
    """Is this the current value of a server setting?

    The reply looks like: "pam_mode" is: "comp^7" default: "comp_mr10^7". The default must not be mistaken
    for the current value.
    """
    current = send(address, port, password, name).split("default")[0]
    return re.search(rf'"{re.escape(value)}(\^7)?"', current) is not None


def status(address, port, password, tries=3):
    text = send(address, port, password, "status", tries=tries)
    game_map, players = parse_status(text)
    if not game_map:
        raise RconError(f"unexpected reply: {text.strip()[:80] or 'empty'}")
    return game_map, players
