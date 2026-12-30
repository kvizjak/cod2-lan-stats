"""Background work: read server logs, link devices to players, set up servers and finish matches."""
import logging
import re
import threading
import time
from pathlib import Path

from . import db, gamelog, rcon

log = logging.getLogger("cerje")
TAIL = 64
BLOCK = 1 << 20

connected = {}     # server id -> {slot: (identity, guid, name)}
running = {}       # server id -> dict(gametype, map, mode) from the last LogInfo line
log_status = {}    # server id -> text shown on the Servers page
rcon_status = {}   # server id -> text
setup = {}         # match id -> dict(password, message, next)
_cache = {}        # match id -> (line count, last line id, attempts)
_last_scores = {}   # match id -> the last three stored AppScore lines
_next_status = {}  # server id -> earliest time of the next status request


# ---------- matches and stored lines ----------

def attempts_of(con, match_id):
    count, last = con.execute("SELECT count(*), max(id) FROM raw_line WHERE match_id=?", (match_id,)).fetchone()
    if not count:
        return []
    known = _cache.get(match_id)
    if not known or known[:2] != (count, last):
        gametype = con.execute("SELECT s.gametype FROM matches m JOIN stage s ON s.id=m.stage_id WHERE m.id=?",
                               (match_id,)).fetchone()[0]
        lines = [r["text"] for r in con.execute(
            "SELECT text FROM raw_line WHERE match_id=? ORDER BY id", (match_id,))]
        known = _cache[match_id] = (count, last, gamelog.analyse(lines, gametype))
    return known[2]


def teams_of(con, match_id):
    """identity -> team id for this match; a substitute counts for the team they play for."""
    return {r["hwid"]: r["team"] for r in con.execute(
        "SELECT d.hwid, coalesce(x.team_id, p.team_id) team FROM device d JOIN player p ON p.id=d.player_id "
        "LEFT JOIN substitute x ON x.player_id=p.id AND x.match_id=?", (match_id,))}


def result_of(con, m):
    attempt = gamelog.chosen(attempts_of(con, m["id"]))
    return attempt, (gamelog.score(attempt, teams_of(con, m["id"]), m["team_a"], m["team_b"]) if attempt else None)


def conclude(con, m):
    """Save the result of a completed match, or mark it as a problem for the admin."""
    attempt, result = result_of(con, m)
    if not attempt or not attempt.complete:
        return False
    planned = con.execute("SELECT gametype FROM stage WHERE id=?", (m["stage_id"],)).fetchone()[0]
    if attempt.gametype != planned:
        result.problems.insert(0, f"The server played {attempt.gametype.upper()}, but this match is {planned.upper()}.")
    if result.problems:
        note = " ".join(result.problems)
        if m["state"] != "problem" or m["note"] != note:
            con.execute("UPDATE matches SET state='problem', note=? WHERE id=?", (note, m["id"]))
    else:
        con.execute("UPDATE matches SET state='finished', score_a=?, score_b=?, result_source='log', note='' "
                    "WHERE id=?", (result.score_a, result.score_b, m["id"]))
    return True


def store_lines(con, server_id, match_id, lines):
    now = time.time()
    con.executemany("INSERT INTO raw_line(server_id,match_id,read_at,text) VALUES (?,?,?,?)",
                    [(server_id, match_id, now, text) for text in lines])


def remember_devices(con, lines, server_id=None):
    for line in lines:
        f = gamelog.fields(line)
        if f[:1] == ["LogInfo"] and len(f) >= 6 and server_id is not None:
            running[server_id] = dict(gametype=f[3], map=f[4], mode=f[5])
        who = gamelog.person(f) if f and f[0] in ("Connected", "Disconnected", "RoundPlayer") else None
        if not who:
            continue
        key, guid, slot, name = who
        if server_id is not None:
            slots = connected.setdefault(server_id, {})
            if f[0] == "Disconnected":
                slots.pop(slot, None)
            else:
                slots[slot] = (key, guid, name)
        con.execute("INSERT INTO device(hwid,name,seen) VALUES (?,?,?) "
                    "ON CONFLICT(hwid) DO UPDATE SET name=excluded.name, seen=excluded.seen",
                    (key, name, time.time()))


# ---------- reading the logs ----------

def start_position(path):
    """Begin at the end of an existing log, so old matches are not counted."""
    try:
        size = Path(path).stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - TAIL))
            return size, f.read(TAIL).hex()
    except OSError:
        return 0, ""


def read_log(server_id):
    """Read new complete lines of one server log. Returns True if there may be more."""
    with db.read() as con:
        s = con.execute("SELECT * FROM server WHERE id=?", (server_id,)).fetchone()
    if not s or not s["log_path"]:
        return False
    offset, tail = s["log_offset"], bytes.fromhex(s["log_tail"])
    try:
        with open(s["log_path"], "rb") as f:
            f.seek(offset - len(tail))
            if f.read(len(tail)) != tail:  # the file was replaced or emptied
                offset, tail = 0, b""
            f.seek(offset)
            data = f.read(BLOCK)
    except FileNotFoundError:
        log_status[server_id] = "The log file does not exist yet."
        return False
    except OSError as error:
        log_status[server_id] = f"Cannot read the log file: {error.strerror or error}"
        return False
    log_status[server_id] = "Reading the log."
    end = data.rfind(b"\n") + 1  # the game may still be writing the last line
    if not end and len(data) < BLOCK:
        return False
    data = data[:end or len(data)]
    lines = data.decode("cp1252", "replace").splitlines()
    with db.write() as con:
        changed = con.execute(
            "UPDATE server SET log_offset=?, log_tail=? WHERE id=? AND log_path=? AND log_offset=?",
            (offset + len(data), (tail + data)[-TAIL:].hex(), server_id, s["log_path"], s["log_offset"]))
        if not changed.rowcount:
            return False  # the admin changed the settings meanwhile
        remember_devices(con, lines, server_id)
        assign_lines(con, server_id, lines)
    return len(data) >= BLOCK // 2


def assign_lines(con, server_id, lines):
    """Give the lines to the match being played on this server. Lines outside a match are not kept."""
    m = con.execute("SELECT m.* FROM matches m JOIN stage s ON s.id=m.stage_id WHERE s.state='open' "
                    "AND m.server_id=? AND m.state IN ('ready','live')", (server_id,)).fetchone()
    if not m:
        return
    start = 0
    for index, line in enumerate(lines):
        if gamelog.fields(line)[:1] == ["MatchEnd"]:
            store_lines(con, server_id, m["id"], lines[start:index + 1])
            start = index + 1
            if conclude(con, m):
                return
    store_lines(con, server_id, m["id"], lines[start:])
    if m["state"] == "ready":
        attempts = attempts_of(con, m["id"])
        if attempts and any(r.live for r in [*attempts[-1].rounds.values(), attempts[-1].current] if r):
            con.execute("UPDATE matches SET state='live' WHERE id=?", (m["id"],))


def recheck_problems():
    """Finish matches whose log is complete but that have no result yet.

    Linking a device or adding a substitute can solve a problem, and an app update can fix how a log is read.
    """
    with db.read() as con:
        waiting = [m["id"] for m in con.execute("SELECT * FROM matches WHERE state IN ('live','problem')").fetchall()
                   if (attempt := gamelog.chosen(attempts_of(con, m["id"]))) and attempt.complete]
    if waiting:
        with db.write() as con:
            for match_id in waiting:
                m = con.execute("SELECT * FROM matches WHERE id=? AND state IN ('live','problem')", (match_id,)).fetchone()
                if m:
                    conclude(con, m)


# ---------- RCON ----------

def link_devices(server_id, players):
    """Use the addresses from `status` to link game devices to registered players."""
    slots = dict(connected.get(server_id, {}))
    with db.write() as con:
        for p in players:
            key, guid, name = slots.get(p["slot"], (None, None, None))
            if key is None or (guid != p["guid"] if guid not in ("", "0") else name != p["name"]):
                continue
            con.execute("UPDATE device SET ip=? WHERE hwid=?", (p["ip"], key))
            device = con.execute("SELECT * FROM device WHERE hwid=?", (key,)).fetchone()
            owner = con.execute("SELECT id FROM player WHERE ip=?", (p["ip"],)).fetchone()
            if device["player_id"] is None and owner:
                con.execute("UPDATE device SET player_id=? WHERE hwid=?", (owner["id"], key))
            elif device["player_id"] is not None and owner is None:
                # A known PC got a new address: the browser should recognise it again.
                con.execute("UPDATE player SET ip=? WHERE id=?", (p["ip"], device["player_id"]))


def needs_status(con, server_id):
    slots = connected.get(server_id, {})
    return any(con.execute("SELECT 1 FROM device WHERE hwid=? AND (player_id IS NULL OR ip IS NULL)",
                           (key,)).fetchone() for key, _, _ in slots.values())


def wait_for_map(args, game_name):
    running = ""
    for _ in range(12):
        time.sleep(2.5)
        try:
            running = rcon.status(*args, tries=1)[0]
        except rcon.RconError:
            continue  # a server that is loading a map does not answer
        if running.lower() == game_name.lower():
            return
    raise rcon.RconError(f"the map did not change to {game_name} (now: {running or 'unknown'}). "
                         "Check the map name in Settings")


def set_up(m, server, address):
    """Set password, game type, map and mode of a match server, then mark the match as ready."""
    job = setup.get(m["id"])
    if not job or job["password"] != m["password"] or job["server"] != server["id"]:
        job = setup[m["id"]] = dict(password=m["password"], server=server["id"], next=0, message="Setting up the server…")
    if time.time() < job["next"]:
        return
    args = address, server["port"], server["rcon_password"]
    try:
        _, players = rcon.status(*args)
        # The new password first, so that nobody can come back with the old one.
        rcon.send(*args, f'set g_password "{m["password"]}"')
        if m["kick"] == "1" and players:
            # Without this the server blocks removed players for a while, also from their next match.
            rcon.send(*args, "set sv_kickBanTime 0")
            for p in players:
                rcon.send(*args, f"clientkick {p['slot']}")
        rcon.send(*args, f'set g_gametype "{m["gametype"]}"')
        try:
            rcon.send(*args, f"map {m['game_name']}", tries=1)
        except rcon.RconError:
            pass  # see wait_for_map
        job["message"] = "The server is loading the map…"
        wait_for_map(args, m["game_name"])
        # zPAM refuses a mode that does not fit the running game type, so the mode is set after the map has
        # loaded. zPAM then waits 3 seconds and loads the map again.
        if m["mode"] and not rcon.has_value(*args, "pam_mode", m["mode"]):
            job["message"] = f"The server is changing to mode {m['mode']}…"
            rcon.send(*args, f'set pam_mode "{m["mode"]}"')
            time.sleep(5)
            wait_for_map(args, m["game_name"])
            if not rcon.has_value(*args, "pam_mode", m["mode"]):
                raise rcon.RconError(f"zPAM did not accept the mode {m['mode']}. Check it in Settings")
        if not rcon.has_value(*args, "g_password", m["password"]):
            raise rcon.RconError("the match password was not accepted")
        with db.write() as con:
            con.execute("UPDATE matches SET state='ready' WHERE id=? AND state='preparing' AND password=?",
                        (m["id"], m["password"]))
        setup.pop(m["id"], None)
    except rcon.RconError as error:
        job["message"] = f"Automatic setup failed: {error}. Trying again; you can also enter the commands by hand."
        job["next"] = time.time() + 15


def score_tick(host):
    """CTF: read the players' scores from every server with a running match. See gamelog for the reason."""
    with db.read() as con:
        address = host(con)
        running = con.execute(
            "SELECT m.id match_id, v.* FROM matches m JOIN stage s ON s.id=m.stage_id JOIN server v ON v.id=m.server_id "
            "WHERE s.state='open' AND s.gametype='ctf' AND m.state IN ('ready','live') "
            "AND v.rcon_password<>'' AND v.log_path<>''").fetchall()
    for v in running:
        try:
            _, players = rcon.status(v["address"] or address, v["port"], v["rcon_password"], tries=1)
        except rcon.RconError as error:
            rcon_status[v["id"]] = f"RCON: {error}."
            continue
        rcon_status[v["id"]] = "RCON works."
        # First take in every kill that these scores already contain.
        while read_log(v["id"]):
            pass
        store_scores(v["id"], v["match_id"], players)


def store_scores(server_id, match_id, players):
    slots = connected.get(server_id, {})
    with db.write() as con:
        if not con.execute("SELECT 1 FROM matches WHERE id=? AND state IN ('ready','live')", (match_id,)).fetchone():
            return
        scores = {}
        for p in players:
            key, guid, _ = slots.get(p["slot"], (None, None, None))
            if key is None or guid not in ("", "0", p["guid"]):  # for example after a restart of the app
                row = con.execute("SELECT hwid FROM device WHERE ip=? ORDER BY seen DESC", (p["ip"],)).fetchone()
                key = row["hwid"] if row else None
            if key:
                scores[key] = p["score"]
        line = gamelog.score_line(scores)
        # A change must be confirmed by equal readings after it; more than three equal ones add nothing.
        last = _last_scores.get(match_id, [])
        if scores and last != [line] * 3:
            store_lines(con, server_id, match_id, [line])
            _last_scores[match_id] = [*last, line][-3:]


def rcon_tick(host):
    """host: function that returns the address of this PC."""
    with db.read() as con:
        address = host(con)
        servers = {s["id"]: s for s in con.execute("SELECT * FROM server WHERE rcon_password<>''")}
        jobs = con.execute("SELECT m.*, mp.game_name, s.gametype, coalesce(x.value,'') mode, "
                           "(SELECT value FROM setting WHERE name='kick_others') kick FROM matches m JOIN stage s ON s.id=m.stage_id "
                           "JOIN maps mp ON mp.id=s.map_id LEFT JOIN setting x ON x.name='mode_'||s.gametype "
                           "WHERE m.state='preparing' AND s.state='open'").fetchall()
        ask = [s for i, s in servers.items() if time.time() >= _next_status.get(i, 0) and needs_status(con, i)]
    work = [threading.Thread(target=set_up, args=(m, servers[m["server_id"]], servers[m["server_id"]]["address"] or address))
            for m in jobs if m["server_id"] in servers]
    for t in work:
        t.start()
    for s in ask:
        _next_status[s["id"]] = time.time() + 10
        if any(m["server_id"] == s["id"] for m in jobs):
            continue
        try:
            _, players = rcon.status(s["address"] or address, s["port"], s["rcon_password"], tries=1)
            rcon_status[s["id"]] = "RCON works."
            link_devices(s["id"], players)
        except rcon.RconError as error:
            rcon_status[s["id"]] = f"RCON: {error}."
    for t in work:
        t.join()


# ---------- threads ----------

def log_tick():
    with db.read() as con:
        ids = [r["id"] for r in con.execute("SELECT id FROM server WHERE log_path<>''")]
    for server_id in ids:
        while read_log(server_id):
            pass
    recheck_problems()


def start(host):
    """Start both loops. Returns a function that stops them."""
    stop = threading.Event()

    def loop(work):
        while not stop.wait(1):
            try:
                work()
            except Exception:  # keep going: one bad read must not stop the party
                log.exception("Background task failed; trying again")

    for work in (log_tick, lambda: rcon_tick(host), lambda: score_tick(host)):
        threading.Thread(target=loop, args=(work,), daemon=True).start()
    return stop.set


def forget(con, match_id):
    """Release the lines of a match, for a replay."""
    con.execute("DELETE FROM raw_line WHERE match_id=?", (match_id,))
    _cache.pop(match_id, None)
    _last_scores.pop(match_id, None)
    setup.pop(match_id, None)


def safe_password(text):
    return re.fullmatch(r"[!-~]+", text) and not re.search(r'[";\\]', text)
