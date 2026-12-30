"""Web pages and actions for the Cerje LAN tournament app."""
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, gamelog, rcon, tournament, tracker

HERE = Path(__file__).parent
SESSION_SECONDS = 7 * 24 * 3600
DONE = ("finished", "void")
BACKGROUND = True  # the tests switch this off
WEIGHTS = ("kills", "kd", "kpr", "plants", "defuses")
GAMETYPES = {"ctf": "Capture the Flag", "sd": "Search and Destroy"}  # in the order they are played
LEG_NAMES = ["Not played", "Single", "Double", "Triple", "Quadruple"]


@asynccontextmanager
async def lifespan(_):
    db.init()
    stop = tracker.start(host_ip) if BACKGROUND else lambda: None
    yield
    stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
# Browsers must fetch the new style and script after an update of the app.
templates.env.globals["version"] = max(int(f.stat().st_mtime) for f in (HERE / "static").glob("*.*"))
templates.env.globals["gametypes"] = GAMETYPES
templates.env.filters["clock"] = lambda t: time.strftime("%H:%M", time.localtime(t)) if t else ""


class UserError(Exception):
    """A problem the person can fix; shown as a message on the page they came from."""


class NeedLogin(Exception):
    pass


# ---------- helpers ----------

def go(path, message=None, error=False):
    response = RedirectResponse(path, 303)
    if message:
        response.set_cookie("flash", quote(("!" if error else "") + message), max_age=30,
                            httponly=True, samesite="strict")
    return response


@app.exception_handler(UserError)
async def user_error(request: Request, exc: UserError):
    back = urlsplit(request.headers.get("referer", "")).path
    return go(back if re.match(r"/(?!/)", back) else "/", str(exc), error=True)


@app.exception_handler(NeedLogin)
async def need_login(request: Request, exc: NeedLogin):
    return go("/admin/login")


@app.middleware("http")
async def same_site_posts_only(request: Request, call_next):
    """Stop other websites from sending forms to this app through a visitor's browser."""
    origin = request.headers.get("origin")
    if request.method == "POST" and origin and urlsplit(origin).netloc != request.headers.get("host"):
        return PlainTextResponse("Request from another site was blocked.", 403)
    response = await call_next(request)
    if not request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-store"
    return response


def detect_host_ip():
    """LAN address of this PC. Connecting a UDP socket sends no traffic."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.168.255.255", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def host_ip(con):
    return db.get(con, "host_ip") or detect_host_ip()


def is_loopback(request):
    try:
        ip = ipaddress.ip_address(request.client.host)
    except (ValueError, AttributeError):
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def client_ip(request, con):
    """The visitor's IPv4 address; the host PC always counts as its LAN address."""
    if is_loopback(request):
        return host_ip(con)
    return request.client.host.removeprefix("::ffff:")


def valid_ip(text):
    try:
        return str(ipaddress.IPv4Address(text.strip()))
    except ValueError:
        raise UserError(f"“{text.strip()}” is not a valid IPv4 address. Example: 192.168.1.20")


def clean_name(text, what, longest=20):
    name = " ".join(text.split())
    if not 2 <= len(name) <= longest or not name.isprintable():
        raise UserError(f"{what} must have 2 to {longest} characters.")
    return name


def one(con, sql, args=(), missing="That item no longer exists. Reload the page."):
    row = con.execute(sql, args).fetchone()
    if row is None:
        raise UserError(missing)
    return row


def is_admin(request, con):
    token = request.cookies.get("admin")
    return bool(token) and con.execute(
        "SELECT 1 FROM admin_session WHERE token=? AND created>?",
        (hashlib.sha256(token.encode()).hexdigest(), time.time() - SESSION_SECONDS)).fetchone() is not None


def check_admin(request, con):
    if not is_admin(request, con):
        raise NeedLogin


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.scrypt(password.encode(), salt=salt.encode(), n=2**14, r=8, p=1).hex()


def start_session(con):
    token = secrets.token_urlsafe(32)
    con.execute("INSERT INTO admin_session VALUES (?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), time.time()))
    response = go("/admin", "You are logged in as admin.")
    response.set_cookie("admin", token, max_age=SESSION_SECONDS, httponly=True, samesite="strict")
    return response


def page(request, con, template, **data):
    flash = unquote(request.cookies.get("flash", ""))
    data |= dict(admin=is_admin(request, con), event=db.get(con, "event_name"),
                 path=request.url.path, flash=flash.lstrip("!"), flash_error=flash.startswith("!"))
    response = templates.TemplateResponse(request, template, data)
    # The background refresh throws the message away, so only a real page view may use it up.
    if flash and request.headers.get("x-refresh") != "1":
        response.delete_cookie("flash")
    return response


MATCHES = """
SELECT m.*, s.number stage, s.leg, s.gametype, s.state stage_state, a.name name_a, b.name name_b,
       mp.name map, mp.game_name, sv.name server, sv.address, sv.port
FROM matches m JOIN stage s ON s.id=m.stage_id
JOIN team a ON a.id=m.team_a JOIN team b ON b.id=m.team_b
LEFT JOIN maps mp ON mp.id=s.map_id LEFT JOIN server sv ON sv.id=m.server_id
"""


def load_matches(con, where="1", args=()):
    rows = [dict(r) for r in con.execute(f"{MATCHES} WHERE {where} ORDER BY s.number, m.id", args)]
    for m in rows:
        if m["port"]:
            m["target"] = f"{m['address'] or host_ip(con)}:{m['port']}"
    return rows


def load_stages(con):
    stages = [dict(r) for r in con.execute(
        "SELECT s.*, mp.name map FROM stage s LEFT JOIN maps mp ON mp.id=s.map_id ORDER BY number")]
    matches = load_matches(con)
    teams = {r["id"]: r["name"] for r in con.execute("SELECT id,name FROM team ORDER BY name_key")}
    for s in stages:
        s["matches"] = [m for m in matches if m["stage_id"] == s["id"]]
        playing = {t for m in s["matches"] for t in (m["team_a"], m["team_b"])}
        s["resting"] = [name for i, name in teams.items() if i not in playing]
        s["done"] = all(m["state"] in DONE for m in s["matches"])
    return stages


def team_table(con, gametype=None):
    """Standings of one game type, or of the whole party if gametype is None."""
    teams = {r["id"]: r["name"] for r in con.execute("SELECT id,name FROM team")}
    finished = con.execute(
        "SELECT m.team_a,m.team_b,m.score_a,m.score_b FROM matches m JOIN stage s ON s.id=m.stage_id "
        "WHERE m.state='finished' AND (? IS NULL OR s.gametype=?)", (gametype, gametype)).fetchall()
    return tournament.standings(teams, finished, int(db.get(con, "points_win")), int(db.get(con, "points_draw")),
                                total=gametype is None)


def parts_of(stages):
    return [g for g in GAMETYPES if any(s["gametype"] == g for s in stages)]


def overall_table(con, stages):
    """Standings that decide the party. With one game type they are the standings of that game type."""
    parts = parts_of(stages)
    if len(parts) < 2:
        return team_table(con, parts[0] if parts else "sd")
    table = team_table(con)
    for g in parts:
        points = {r["id"]: r["points"] for r in team_table(con, g)}
        for r in table:
            r[g] = points[r["id"]]
    return table


def finished_attempts(con, gametype):
    """Completed attempts behind the finished matches. Results typed in by hand have none."""
    for m in con.execute("SELECT m.id FROM matches m JOIN stage s ON s.id=m.stage_id "
                         "WHERE m.state='finished' AND s.gametype=? ORDER BY m.id", (gametype,)).fetchall():
        attempt = gamelog.chosen(tracker.attempts_of(con, m["id"]))
        if attempt and attempt.complete:
            yield attempt


def player_table(con, gametype="sd"):
    """Totals of one game type per registered player; all PCs a player used are added together."""
    owner = {r["hwid"]: r["player_id"] for r in con.execute("SELECT * FROM device WHERE player_id IS NOT NULL")}
    people = {r["id"]: dict(id=r["id"], name=r["nickname"], team=r["team"] or "", **dict.fromkeys(gamelog.COUNTS, 0))
              for r in con.execute("SELECT p.id,p.nickname,t.name team FROM player p LEFT JOIN team t ON t.id=p.team_id")}
    for attempt in finished_attempts(con, gametype):
        for who, stats in gamelog.player_stats(attempt).items():
            if who in owner:
                p = people[owner[who]]
                for k, v in stats.items():
                    p[k] = max(p[k], v) if k == "longest" else p[k] + v
    return list(people.values())


TITLES = dict(headshots="Headshots", grenades="Grenade kills", plants="Bombs planted", defuses="Bombs defused",
              melee="Melee kills", first_kills="First kills", clutches="Clutches", longest="Longest kill",
              captures="Flags captured", returns="Flags returned")
CATEGORIES = dict(
    sd=("headshots", "grenades", "plants", "defuses", "melee", "first_kills", "clutches", "longest"),
    ctf=("headshots", "grenades", "captures", "returns", "melee", "longest"),
    total=("headshots", "grenades", "melee", "longest", "first_kills",
           "captures", "returns", "plants", "defuses", "clutches"))


def player_scores(con, gametype):
    """(all players, those with enough rounds or matches, best score first) for one game type."""
    players = player_table(con, gametype)
    weights = {k: float(db.get(con, f"weight_{k}")) for k in WEIGHTS}
    if gametype == "ctf":
        weights["captures"], weights["returns"] = weights.pop("plants"), weights.pop("defuses")
    return players, gamelog.leaderboard(players, weights, int(db.get(con, "min_rounds")) / 100)


def total_players(con):
    """Players over all game types. The score is the average of the scores of the game types played so far."""
    boards = {g: player_scores(con, g) for g in GAMETYPES}
    played = [g for g, (players, _) in boards.items() if any(p["rounds"] for p in players)]
    people = {}
    for g in played:
        scores = {r["id"]: r["score"] for r in boards[g][1]}
        for p in boards[g][0]:
            row = people.setdefault(p["id"], dict(p, parts={}) | dict.fromkeys(gamelog.COUNTS, 0))
            for k in gamelog.COUNTS:
                row[k] = max(row[k], p[k]) if k == "longest" else row[k] + p[k]
            row["parts"][g] = scores.get(p["id"], 0)
    rows = [r for r in people.values() if r["rounds"]]
    for r in rows:
        r["kd"] = r["kills"] / max(r["deaths"], 1)
        r["score"] = sum(r["parts"].values()) / len(played)
    rows.sort(key=lambda r: (-round(r["score"], 6), -r["kills"], r["deaths"], r["name"].casefold()))
    return rows, played


def categories(players, part):
    result = []
    for key in CATEGORIES[part]:
        title = TITLES[key]
        rows = sorted((p for p in players if p[key]), key=lambda p: (-p[key], p["name"].casefold()))[:5]
        result.append(dict(key=key, title=title, rows=[
            dict(name=p["name"], team=p["team"], value=f"{p[key] * 0.0254:.0f} m" if key == "longest" else p[key])
            for p in rows]))
    return result


def live_info(con, m):
    """What the log says about a running or finished match, for the admin page."""
    attempt, result = tracker.result_of(con, m)
    info = dict(score=None, warnings=[], playing=[], differences=[], round=None)
    server, mode = tracker.running.get(m["server_id"]), db.get(con, f"mode_{m['gametype']}")
    if mode and server and server["gametype"] == m["gametype"] and server["mode"] != mode:
        info["warnings"].append(f"The server runs in mode {server['mode']}, but Settings say {mode}.")
    if not attempt:
        return info
    if not result.problems:
        info["score"] = (result.score_a, result.score_b)
    info["round"] = len(attempt.rounds)
    # Between rounds the new line-up is not known yet, so keep showing the previous one.
    last = attempt.current
    if attempt.rounds and not (last and last.sides):
        last = next(reversed(attempt.rounds.values()))
    teams = tracker.teams_of(con, m["id"])
    names = {r["hwid"]: r["nickname"] for r in con.execute(
        "SELECT d.hwid,p.nickname FROM device d JOIN player p ON p.id=d.player_id")}
    label = {m["team_a"]: m["name_a"], m["team_b"]: m["name_b"]}
    unknown = []
    for who in last.sides:
        team = teams.get(who)
        if who not in names:
            unknown.append(attempt.names.get(who, "?"))
        elif team not in label:
            info["warnings"].append(f"{names[who]} is not in either team.")
        else:
            info["playing"].append(names[who])
    if unknown:
        info["warnings"].append(f"Unknown players: {', '.join(sorted(unknown))}. Link them on the Players page.")
    if attempt.gametype != m["gametype"]:
        info["warnings"].append(f"The server plays {attempt.gametype.upper()}, but this match is {m['gametype'].upper()}.")
    if attempt.map and m["game_name"] and attempt.map.lower() != m["game_name"].lower():
        info["warnings"].append(f"The server plays {attempt.map}, but the schedule says {m['game_name']}.")
    if attempt.complete:
        info["differences"] = gamelog.differences(attempt)
    else:
        info["warnings"] += [p for p in result.problems if p.startswith(("The teams", "The live score"))]
    return info


def tournament_over(con, stages):
    return bool(stages) and (db.get(con, "ended") == "1" or all(s["state"] == "finished" for s in stages))


def timing(con, stages, now=None):
    """Average stage length per game type and the expected finish of each leg."""
    now = now or time.time()
    average, measured = {}, {}
    for g in parts_of(stages):
        lengths = [s["finished"] - s["opened"] for s in stages if s["gametype"] == g and s["finished"] and s["opened"]]
        measured[g] = bool(lengths)
        planned = int(db.get(con, "stage_minutes" if g == "sd" else "stage_minutes_ctf")) * 60
        average[g] = sum(lengths) / len(lengths) if lengths else planned
    at, legs = now, {}
    for s in stages:
        if s["state"] == "open":
            at += max(0, average[s["gametype"]] - (now - s["opened"]))
        elif s["state"] == "planned":
            at += average[s["gametype"]]
        legs[s["gametype"], s["leg"]] = None if s["state"] == "finished" else at
    return dict(average=[dict(gametype=g, minutes=round(average[g] / 60), measured=measured[g]) for g in average],
                legs=[dict(gametype=g, leg=leg, finish=finish) for (g, leg), finish in legs.items()], end=at)


# ---------- player pages ----------

@app.get("/")
def my_team(request: Request):
    with db.read() as con:
        ip = client_ip(request, con)
        player = con.execute("SELECT p.*, t.name team FROM player p LEFT JOIN team t ON t.id=p.team_id "
                             "WHERE ip=?", (ip,)).fetchone()
        phone = bool(re.search(r"Mobile|Android|iPhone|iPad", request.headers.get("user-agent", "")))
        if player is None:
            return page(request, con, "register.html", ip=ip, phone=phone)
        stages = load_stages(con)
        over = tournament_over(con, stages)
        subs = {r["match_id"]: r["team_id"] for r in con.execute(
            "SELECT match_id,team_id FROM substitute WHERE player_id=?", (player["id"],))}
        mine = []
        for s in stages:
            if over and s["state"] == "planned":
                continue
            for m in s["matches"]:
                team = subs.get(m["id"], player["team_id"])
                if team not in (m["team_a"], m["team_b"]):
                    continue
                on_a = team == m["team_a"]
                m |= dict(sub=m["id"] in subs, opponent=m["name_b" if on_a else "name_a"],
                          own=m["name_a" if on_a else "name_b"], side="Allies" if on_a else "Axis",
                          us=m["score_a" if on_a else "score_b"], them=m["score_b" if on_a else "score_a"])
                mine.append(m)
        stage = next((s for s in stages if s["state"] == "open"), None)
        current = [m for m in mine if m["stage_state"] == "open"]
        # A substitute plays for the other team, so that match comes first.
        current.sort(key=lambda m: (not m["sub"], m["id"]))
        for m in current:
            info = tracker.result_of(con, m)[1] if m["state"] == "live" else None
            if info and not info.problems:
                first = m["side"] == "Allies"  # team_a starts as Allies
                m["live"] = (info.score_a, info.score_b) if first else (info.score_b, info.score_a)
        mates = con.execute("SELECT nickname,id FROM player WHERE team_id=? ORDER BY nick_key",
                            (player["team_id"],)).fetchall()
        place = next((r for r in overall_table(con, stages) if r["id"] == player["team_id"]), None)
        return page(request, con, "my_team.html", player=player, ip=ip, mates=mates, stage=stage,
                    current=current[0] if current else None, over=over, place=place, started=has_started(con),
                    upcoming=[m for m in mine if m["stage_state"] == "planned"],
                    played=[m for m in reversed(mine) if m["state"] == "finished"])


def has_started(con):
    return con.execute("SELECT 1 FROM stage WHERE state<>'planned'").fetchone() is not None


def save_nickname(con, player_id, nickname):
    name = clean_name(nickname, "Nickname")
    try:
        con.execute("UPDATE player SET nickname=?, nick_key=? WHERE id=?", (name, name.casefold(), player_id))
    except sqlite3.IntegrityError:
        raise UserError(f"The nickname “{name}” is already taken. Choose another one.")


def add_player(con, nickname, ip):
    name = clean_name(nickname, "Nickname")
    if con.execute("SELECT 1 FROM player WHERE nick_key=?", (name.casefold(),)).fetchone():
        raise UserError(f"The nickname “{name}” is already taken. Choose another one, or ask the admin "
                        "to link this PC if that is you.")
    con.execute("INSERT INTO player(nickname,nick_key,ip) VALUES (?,?,?)", (name, name.casefold(), ip))


@app.post("/nickname")
def nickname(request: Request, nickname: str = Form("")):
    with db.write() as con:
        ip = client_ip(request, con)
        player = con.execute("SELECT id FROM player WHERE ip=?", (ip,)).fetchone()
        if player is None:
            add_player(con, nickname, ip)
        elif has_started(con):
            raise UserError("The tournament has started. Ask the admin to change your nickname.")
        else:
            save_nickname(con, player["id"], nickname)
    return go("/", "Nickname saved.")


@app.get("/scoreboards")
@app.get("/scoreboards/{part}")
def scoreboards(request: Request, part: str = "total"):
    with db.read() as con:
        stages = load_stages(con)
        parts = parts_of(stages)
        if len(parts) < 2:
            part = parts[0] if parts else "sd"
        elif part != "total" and part not in parts:
            return go("/scoreboards")
        if part == "total":
            players, played = total_players(con)
            top, table = players, overall_table(con, stages)
        else:
            players, top = player_scores(con, part)
            played, table = [part], team_table(con, part)
        shown = [s for s in stages if part in ("total", s["gametype"])]
        return page(request, con, "scoreboards.html", part=part, parts=parts, table=table, stages=shown,
                    top=top[:10], played=played, weights={k: int(db.get(con, f"weight_{k}")) for k in WEIGHTS},
                    minimum=int(db.get(con, "min_rounds")), categories=categories(players, part),
                    any_stats=any(p["rounds"] for p in players),
                    open_stage=next((s for s in shown if s["state"] == "open"), None),
                    complete=bool(shown) and all(s["state"] == "finished" for s in shown),
                    started=any(s["state"] != "planned" for s in shown), over=tournament_over(con, stages))


# ---------- admin: login ----------

@app.get("/admin/login")
def login_page(request: Request):
    with db.read() as con:
        return page(request, con, "login.html", first=db.get(con, "admin_hash") is None,
                    local=is_loopback(request))


@app.post("/admin/login")
def login(request: Request, password: str = Form("")):
    with db.read() as con:
        stored = db.get(con, "admin_hash")
    if stored is None:
        # Only the host PC may choose the password, so a guest cannot take over the admin page.
        if not is_loopback(request):
            raise UserError("Set the admin password on the host PC first.")
        if len(password) < 6:
            raise UserError("The admin password must have at least 6 characters.")
        with db.write() as con:
            if db.get(con, "admin_hash") is not None:
                raise UserError("The admin password is already set.")
            db.put(con, "admin_hash", hash_password(password))
            return start_session(con)
    if not hmac.compare_digest(hash_password(password, stored.split("$")[0]), stored):
        time.sleep(1)
        raise UserError("Wrong password.")
    with db.write() as con:
        return start_session(con)


@app.post("/admin/logout")
def logout(request: Request):
    with db.write() as con:
        con.execute("DELETE FROM admin_session WHERE token=?",
                    (hashlib.sha256(request.cookies.get("admin", "").encode()).hexdigest(),))
    response = go("/")
    response.delete_cookie("admin")
    return response


# ---------- admin: live ----------

@app.get("/admin")
def admin_live(request: Request):
    with db.read() as con:
        check_admin(request, con)
        stages = load_stages(con)
        current = next((s for s in stages if s["state"] == "open"), None)
        if current:
            for m in current["matches"]:
                m["subs"] = con.execute(
                    "SELECT p.id,p.nickname,t.name team FROM substitute x JOIN player p ON p.id=x.player_id "
                    "JOIN team t ON t.id=x.team_id WHERE match_id=?", (m["id"],)).fetchall()
                m["info"] = live_info(con, m)
                m["setup"] = tracker.setup.get(m["id"], {}).get("message")
                server = con.execute("SELECT * FROM server WHERE id=?", (m["server_id"],)).fetchone()
                m["automatic"] = bool(server["rcon_password"])
                m["mode"] = db.get(con, f"mode_{m['gametype']}", "")
                m["log"] = tracker.log_status.get(m["server_id"], "") if server["log_path"] else None
        counts = dict(
            players=con.execute("SELECT count(*) FROM player").fetchone()[0],
            without_team=con.execute("SELECT count(*) FROM player WHERE team_id IS NULL").fetchone()[0],
            teams=con.execute("SELECT count(*) FROM team").fetchone()[0])
        return page(request, con, "admin_live.html", stages=stages, current=current, counts=counts,
                    next_stage=next((s for s in stages if s["state"] == "planned"), None),
                    can_skip=len({s["gametype"] for s in stages if s["state"] == "planned"}) > 1,
                    last_done=next((s for s in reversed(stages) if s["state"] == "finished"), None),
                    ended=db.get(con, "ended") == "1", over=tournament_over(con, stages),
                    timing=timing(con, stages), app_url=f"http://{host_ip(con)}:{request.url.port or 80}",
                    servers=con.execute("SELECT id,name FROM server WHERE enabled=1 ORDER BY id").fetchall(),
                    players=con.execute("SELECT id,nickname FROM player ORDER BY nick_key").fetchall())


def finish_open_stage(con):
    """Finish the open stage. Returns False if no stage was open."""
    stage = con.execute("SELECT * FROM stage WHERE state='open'").fetchone()
    if stage is None:
        return False
    waiting = con.execute("SELECT count(*) FROM matches WHERE stage_id=? AND state NOT IN ('finished','void')",
                          (stage["id"],)).fetchone()[0]
    if waiting:
        raise UserError(f"Stage {stage['number']} still has {waiting} unfinished match"
                        f"{'es' if waiting > 1 else ''}. Save a result or void each one first.")
    con.execute("UPDATE stage SET state='finished', finished=? WHERE id=?", (time.time(), stage["id"]))
    return True


def new_password():
    return "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(6))


@app.post("/admin/stage/next")
def open_next_stage(request: Request, expected: int = Form()):
    """Finish the open stage and open the next one. `expected` makes a double tap harmless."""
    with db.write() as con:
        check_admin(request, con)
        stage = con.execute("SELECT * FROM stage WHERE state='planned' ORDER BY number LIMIT 1").fetchone()
        if stage is None or stage["number"] != expected:
            raise UserError("That stage is already open.")
        if db.get(con, "ended") == "1":
            raise UserError("The tournament is ended. Choose “Continue the tournament” first.")
        closed = finish_open_stage(con)
        matches = con.execute("SELECT id FROM matches WHERE stage_id=? ORDER BY id", (stage["id"],)).fetchall()
        servers = con.execute("SELECT id FROM server WHERE enabled=1 ORDER BY id").fetchall()
        if len(servers) < len(matches):
            raise UserError(f"This stage needs {len(matches)} servers, but only {len(servers)} are switched on.")
        for m, server in zip(matches, servers):
            con.execute("UPDATE matches SET server_id=?, password=?, state='preparing' WHERE id=?",
                        (server["id"], new_password(), m["id"]))
        con.execute("UPDATE stage SET state='open', opened=? WHERE id=?", (time.time(), stage["id"]))
    if closed:
        db.backup(f"before_stage_{stage['number']}")
    return go("/admin", f"Stage {stage['number']} is open. Set up each server, then mark it ready.")


@app.post("/admin/stage/finish")
def finish_stage(request: Request):
    with db.write() as con:
        check_admin(request, con)
        if not finish_open_stage(con):
            raise UserError("No stage is open.")
    db.backup("stage_finished")
    return go("/admin", "Stage finished.")


@app.post("/admin/tournament/{action}")
def end_or_continue(request: Request, action: str):
    if action == "skip":
        with db.read() as con:
            check_admin(request, con)
        db.backup("before_skip")
    with db.write() as con:
        check_admin(request, con)
        if action == "end":
            finish_open_stage(con)
            db.put(con, "ended", "1")
            message = "The tournament has ended. The standings are final."
        elif action == "skip":
            finish_open_stage(con)
            planned = con.execute("SELECT * FROM stage WHERE state='planned' ORDER BY number").fetchall()
            if len({s["gametype"] for s in planned}) < 2:
                raise UserError("There is no other game type to continue with.")
            con.execute("DELETE FROM stage WHERE state='planned' AND gametype=?", (planned[0]["gametype"],))
            for number, s in enumerate(con.execute("SELECT id FROM stage ORDER BY number").fetchall(), 1):
                con.execute("UPDATE stage SET number=? WHERE id=?", (number, s["id"]))
            message = f"The remaining {GAMETYPES[planned[0]['gametype']]} stages were removed."
        elif action == "continue":
            db.put(con, "ended", "0")
            message = "The tournament continues."
        else:
            raise UserError("Unknown action.")
    return go("/admin", message)


@app.post("/admin/match/{match_id}/import")
def match_import(request: Request, match_id: int, file: UploadFile = File()):
    """Take a result and statistics from an uploaded games_mp.log: its last completed match."""
    with db.read() as con:
        check_admin(request, con)
    data = file.file.read(50_000_001)
    if len(data) > 50_000_000:
        raise UserError("The file is larger than 50 MB. Is it really a game log?")
    lines = data.decode("cp1252", "replace").splitlines()
    complete = [a for a in gamelog.analyse(lines) if a.complete]
    if not complete:
        raise UserError("This file contains no completed zPAM match.")
    lines = lines[complete[-1].first_line:complete[-1].last_line + 1]
    with db.write() as con:
        check_admin(request, con)
        m = one(con, "SELECT m.*, s.state stage_state FROM matches m JOIN stage s ON s.id=m.stage_id WHERE m.id=?",
                (match_id,))
        if m["stage_state"] != "open":
            raise UserError("Open the stage of this match first.")
        tracker.forget(con, match_id)
        tracker.store_lines(con, m["server_id"], match_id, lines)
        tracker.remember_devices(con, lines)
        tracker.conclude(con, m)
        state = one(con, "SELECT * FROM matches WHERE id=?", (match_id,))
    if state["state"] == "problem":
        return go("/admin", "The log was imported, but it needs your attention: " + state["note"], error=True)
    return go("/admin", f"Result from the log: {state['score_a']} : {state['score_b']}.")


@app.post("/admin/match/{match_id}/{action}")
def match_action(request: Request, match_id: int, action: str, score_a: str = Form(""), score_b: str = Form(""),
                 player_id: int = Form(0), team_id: int = Form(0), server_id: int = Form(0)):
    with db.write() as con:
        check_admin(request, con)
        m = one(con, "SELECT m.*, s.state stage_state FROM matches m JOIN stage s ON s.id=m.stage_id "
                     "WHERE m.id=?", (match_id,))
        if m["stage_state"] == "planned":
            raise UserError("That stage is not open yet.")
        if action != "result" and m["stage_state"] != "open":
            raise UserError("That stage is finished. You can still correct the score on the Schedule page.")
        message = "Saved."
        if action == "ready" and m["state"] == "preparing":
            con.execute("UPDATE matches SET state='ready' WHERE id=?", (match_id,))
            message = "Players can now see the connect command."
        elif action == "result":
            if not (re.fullmatch(r"[0-9]{1,2}", score_a) and re.fullmatch(r"[0-9]{1,2}", score_b)):
                raise UserError("Enter both scores as whole numbers from 0 to 99.")
            con.execute("UPDATE matches SET state='finished', score_a=?, score_b=?, result_source='manual', note='' "
                        "WHERE id=?", (int(score_a), int(score_b), match_id))
            message = "Result saved."
        elif action == "void":
            con.execute("UPDATE matches SET state='void', score_a=NULL, score_b=NULL, result_source=NULL, note='' "
                        "WHERE id=?", (match_id,))
            message = "The match is void and does not count."
        elif action == "replay" and m["state"] in (*DONE, "problem"):
            tracker.forget(con, match_id)
            con.execute("UPDATE matches SET state='preparing', score_a=NULL, score_b=NULL, result_source=NULL, note='', "
                        "password=? WHERE id=?", (new_password(), match_id))
            message = "Set up the server again for the replay."
        elif action == "server" and m["state"] not in (*DONE, "problem"):
            one(con, "SELECT id FROM server WHERE id=? AND enabled=1", (server_id,), "Choose a server.")
            if con.execute("SELECT 1 FROM matches WHERE stage_id=? AND server_id=? AND id<>?",
                           (m["stage_id"], server_id, match_id)).fetchone():
                raise UserError("Another match in this stage uses that server.")
            con.execute("UPDATE matches SET server_id=?, state='preparing', password=? WHERE id=?",
                        (server_id, new_password(), match_id))
            message = "Server changed. Set it up, then mark it ready."
        elif action == "substitute":
            if team_id not in (m["team_a"], m["team_b"]):
                raise UserError("Choose one of the two teams.")
            p = one(con, "SELECT * FROM player WHERE id=?", (player_id,), "Choose a player.")
            if p["team_id"] == team_id:
                raise UserError(f"{p['nickname']} is already in that team.")
            con.execute("INSERT INTO substitute VALUES (?,?,?) ON CONFLICT DO UPDATE SET team_id=excluded.team_id",
                        (match_id, player_id, team_id))
            message = f"{p['nickname']} is a substitute in this match."
        elif action == "unsubstitute":
            con.execute("DELETE FROM substitute WHERE match_id=? AND player_id=?", (match_id, player_id))
        else:
            raise UserError("That is not possible for this match now. Reload the page.")
    back = "/admin" if m["stage_state"] == "open" else "/admin/schedule"
    return go(back, message)


# ---------- admin: players and teams ----------

@app.get("/admin/players")
def players_page(request: Request):
    with db.read() as con:
        check_admin(request, con)
        return page(request, con, "admin_players.html",
                    players=con.execute("SELECT * FROM player ORDER BY nick_key").fetchall(),
                    devices=con.execute("SELECT d.*, p.nick_key, o.nickname other FROM device d "
                                        "LEFT JOIN player p ON p.id=d.player_id "
                                        "LEFT JOIN player o ON o.ip=d.ip AND o.id<>d.player_id "
                                        "ORDER BY d.player_id IS NOT NULL, d.seen DESC").fetchall(),
                    teams=con.execute("SELECT * FROM team ORDER BY name_key").fetchall())


@app.post("/admin/players/add")
def player_add(request: Request, nickname: str = Form(""), ip: str = Form("")):
    with db.write() as con:
        check_admin(request, con)
        address = valid_ip(ip) if ip.strip() else None
        if address and con.execute("SELECT 1 FROM player WHERE ip=?", (address,)).fetchone():
            raise UserError(f"{address} already belongs to another player.")
        add_player(con, nickname, address)
    return go("/admin/players", "Player added.")


@app.post("/admin/devices/link")
def device_link(request: Request, hwid: str = Form(), player_id: int = Form(0)):
    with db.write() as con:
        check_admin(request, con)
        if player_id:
            one(con, "SELECT id FROM player WHERE id=?", (player_id,), "Choose a player.")
        con.execute("UPDATE device SET player_id=? WHERE hwid=?", (player_id or None, hwid))
    tracker.recheck_problems()
    return go("/admin/players", "Game linked to the player." if player_id else "Link removed.")


def check_team(con, team_id):
    if team_id:
        one(con, "SELECT id FROM team WHERE id=?", (team_id,), "That team no longer exists.")
    return team_id or None


@app.post("/admin/players/{player_id}/save")
def player_save(request: Request, player_id: int, nickname: str = Form(""), ip: str = Form(""),
                skill: int = Form(3), team_id: int = Form(0)):
    with db.write() as con:
        check_admin(request, con)
        one(con, "SELECT id FROM player WHERE id=?", (player_id,))
        if not 1 <= skill <= 5:
            raise UserError("Skill must be from 1 to 5.")
        address = valid_ip(ip) if ip.strip() else None
        other = con.execute("SELECT nickname FROM player WHERE ip=? AND id<>?", (address, player_id)).fetchone()
        if other:
            raise UserError(f"{address} belongs to {other['nickname']}. Clear it there first.")
        save_nickname(con, player_id, nickname)
        con.execute("UPDATE player SET ip=?, skill=?, team_id=? WHERE id=?",
                    (address, skill, check_team(con, team_id), player_id))
    return go("/admin/players", "Player saved.")


@app.post("/admin/players/{player_id}/delete")
def player_delete(request: Request, player_id: int):
    with db.write() as con:
        check_admin(request, con)
        con.execute("DELETE FROM player WHERE id=?", (player_id,))
    return go("/admin/players", "Player removed.")


@app.get("/admin/teams")
def teams_page(request: Request):
    with db.read() as con:
        check_admin(request, con)
        players = con.execute("SELECT * FROM player ORDER BY skill DESC, nick_key").fetchall()
        teams = []
        for t in con.execute("SELECT * FROM team ORDER BY name_key"):
            members = [p for p in players if p["team_id"] == t["id"]]
            total = sum(p["skill"] for p in members)
            teams.append(dict(id=t["id"], name=t["name"], members=members, total=total,
                              average=total / len(members) if members else 0))
        return page(request, con, "admin_teams.html", teams=teams,
                    free=[p for p in players if p["team_id"] is None],
                    scheduled=con.execute("SELECT 1 FROM stage").fetchone() is not None)


@app.post("/admin/teams/add")
def team_add(request: Request, name: str = Form("")):
    with db.write() as con:
        check_admin(request, con)
        if con.execute("SELECT 1 FROM stage").fetchone():
            raise UserError("Delete the schedule before you add a team.")
        name = clean_name(name, "Team name", 24)
        try:
            con.execute("INSERT INTO team(name,name_key) VALUES (?,?)", (name, name.casefold()))
        except sqlite3.IntegrityError:
            raise UserError(f"A team named “{name}” already exists.")
    return go("/admin/teams", "Team added.")


@app.post("/admin/teams/assign")
def team_assign(request: Request, player_id: int = Form(), team_id: int = Form(0)):
    with db.write() as con:
        check_admin(request, con)
        con.execute("UPDATE player SET team_id=? WHERE id=?", (check_team(con, team_id), player_id))
    return go("/admin/teams")


@app.post("/admin/teams/{team_id}/{action}")
def team_change(request: Request, team_id: int, action: str, name: str = Form("")):
    with db.write() as con:
        check_admin(request, con)
        if action == "rename":
            name = clean_name(name, "Team name", 24)
            try:
                con.execute("UPDATE team SET name=?, name_key=? WHERE id=?", (name, name.casefold(), team_id))
            except sqlite3.IntegrityError:
                raise UserError(f"A team named “{name}” already exists.")
        elif action == "delete":
            if con.execute("SELECT 1 FROM stage").fetchone():
                raise UserError("Delete the schedule before you delete a team.")
            con.execute("DELETE FROM team WHERE id=?", (team_id,))
        else:
            raise UserError("Unknown action.")
    return go("/admin/teams", "Team saved." if action == "rename" else "Team deleted.")


# ---------- admin: schedule ----------

@app.get("/admin/schedule")
def schedule_page(request: Request):
    with db.read() as con:
        check_admin(request, con)
        teams = con.execute("SELECT * FROM team ORDER BY name_key").fetchall()
        n = len(teams)
        size = dict(stages=n - 1 + n % 2, matches=n * (n - 1) // 2, servers=n // 2,
                    minutes=dict(sd=int(db.get(con, "stage_minutes")), ctf=int(db.get(con, "stage_minutes_ctf"))))
        return page(request, con, "admin_schedule.html", stages=load_stages(con), teams=teams, size=size,
                    leg_names=LEG_NAMES,
                    maps=con.execute("SELECT * FROM maps ORDER BY position").fetchall(), started=has_started(con))


@app.post("/admin/schedule/generate")
def schedule_generate(request: Request, ctf_legs: int = Form(0), sd_legs: int = Form(0)):
    with db.write() as con:
        check_admin(request, con)
        if has_started(con):
            raise UserError("The tournament has started, so the schedule cannot be generated again.")
        legs = dict(ctf=ctf_legs, sd=sd_legs)
        if not all(0 <= n < len(LEG_NAMES) for n in legs.values()) or not any(legs.values()):
            raise UserError("Choose at least one round robin.")
        teams = [r["id"] for r in con.execute("SELECT id FROM team ORDER BY id")]
        if len(teams) < 2:
            raise UserError("Create at least two teams first.")
        con.execute("DELETE FROM stage")
        number = 0
        for g in GAMETYPES:
            if not legs[g]:
                continue
            maps = [r["id"] for r in con.execute(f"SELECT id FROM maps WHERE {g}=1 ORDER BY position")]
            if not maps:
                raise UserError(f"No map is switched on for {GAMETYPES[g]}. Choose the maps in Settings.")
            plan = tournament.round_robin(teams, legs[g])
            for (leg, pairs), map_id in zip(plan, tournament.pick_maps(plan, maps)):
                number += 1
                stage_id = con.execute("INSERT INTO stage(number,leg,gametype,map_id) VALUES (?,?,?,?)",
                                       (number, leg, g, map_id)).lastrowid
                con.executemany("INSERT INTO matches(stage_id,team_a,team_b) VALUES (?,?,?)",
                                [(stage_id, a, b) for a, b in pairs])
    return go("/admin/schedule", f"Schedule created with {number} stages.")


@app.post("/admin/schedule/delete")
def schedule_delete(request: Request):
    with db.write() as con:
        check_admin(request, con)
        if has_started(con):
            raise UserError("The tournament has started. Use “Start over” in Settings to delete it.")
        con.execute("DELETE FROM stage")
    return go("/admin/schedule", "Schedule deleted.")


@app.post("/admin/schedule/{stage_id}/save")
def stage_save(request: Request, stage_id: int, map_id: int = Form(), match_id: list[int] = Form(),
               team_a: list[int] = Form(), team_b: list[int] = Form()):
    with db.write() as con:
        check_admin(request, con)
        stage = one(con, "SELECT * FROM stage WHERE id=?", (stage_id,))
        if stage["state"] != "planned":
            raise UserError("That stage has already started.")
        known = {r["id"] for r in con.execute("SELECT id FROM matches WHERE stage_id=?", (stage_id,))}
        if set(match_id) != known or not len(match_id) == len(team_a) == len(team_b):
            raise UserError("The schedule has changed. Reload the page.")
        if len(set(team_a + team_b)) != 2 * len(match_id):
            raise UserError(f"Stage {stage['number']}: each team can play only one match.")
        one(con, "SELECT id FROM maps WHERE id=?", (map_id,), "Choose a map.")
        for t in team_a + team_b:
            check_team(con, t)
        con.execute("UPDATE stage SET map_id=? WHERE id=?", (map_id, stage_id))
        for i, a, b in zip(match_id, team_a, team_b):
            con.execute("UPDATE matches SET team_a=?, team_b=? WHERE id=?", (a, b, i))
    return go("/admin/schedule", f"Stage {stage['number']} saved.")


# ---------- admin: servers and settings ----------

@app.get("/admin/servers")
def servers_page(request: Request):
    with db.read() as con:
        check_admin(request, con)
        return page(request, con, "admin_servers.html", host=host_ip(con), log_status=tracker.log_status,
                    servers=con.execute("SELECT * FROM server ORDER BY id").fetchall())


@app.post("/admin/servers/{server_id}/save")
def server_save(request: Request, server_id: int, name: str = Form(""), address: str = Form(""),
                port: int = Form(), enabled: str = Form(""), log_path: str = Form(""), rcon_password: str = Form("")):
    with db.write() as con:
        check_admin(request, con)
        name = clean_name(name, "Server name")
        address = valid_ip(address) if address.strip() else ""
        if not 1024 <= port <= 65535:
            raise UserError("The port must be from 1024 to 65535.")
        if con.execute("SELECT 1 FROM server WHERE port=? AND address=? AND id<>?",
                       (port, address, server_id)).fetchone():
            raise UserError(f"Another server already uses port {port}.")
        log_path = log_path.strip().strip('"')  # Windows "Copy as path" adds quotes
        if log_path and not re.search(r"\.log$", log_path, re.I):
            raise UserError("The log file path must end in .log, for example D:\\CoD2\\main\\games_mp_1.log")
        if log_path and con.execute("SELECT 1 FROM server WHERE lower(log_path)=lower(?) AND id<>?",
                                    (log_path, server_id)).fetchone():
            raise UserError("Another server already uses that log file. Each server needs its own.")
        if rcon_password and not tracker.safe_password(rcon_password):
            raise UserError("Use an RCON password with only letters and digits.")
        if server_id:
            old = one(con, "SELECT * FROM server WHERE id=?", (server_id,))
            if log_path != old["log_path"]:
                con.execute("UPDATE server SET log_path=?, log_offset=?, log_tail=? WHERE id=?",
                            (log_path, *tracker.start_position(log_path), server_id))
                tracker.log_status.pop(server_id, None)
            if rcon_password:
                con.execute("UPDATE server SET rcon_password=? WHERE id=?", (rcon_password, server_id))
            con.execute("UPDATE server SET name=?,address=?,port=?,enabled=? WHERE id=?",
                        (name, address, port, bool(enabled), server_id))
        else:
            con.execute("INSERT INTO server(name,address,port,log_path,rcon_password,log_offset,log_tail) "
                        "VALUES (?,?,?,?,?,?,?)", (name, address, port, log_path, rcon_password,
                                                   *tracker.start_position(log_path)))
    return go("/admin/servers", f"{name} saved.")


@app.post("/admin/servers/{server_id}/test")
def server_test(request: Request, server_id: int):
    with db.read() as con:
        check_admin(request, con)
        s = one(con, "SELECT * FROM server WHERE id=?", (server_id,))
        address = s["address"] or host_ip(con)
    good, parts = True, []
    try:
        game_map, players = rcon.status(address, s["port"], s["rcon_password"])
        parts.append(f"RCON works: map {game_map}, {len(players)} connected.")
    except rcon.RconError as error:
        good = False
        parts.append(f"RCON: {error}.")
    if not s["log_path"]:
        good = False
        parts.append("No log file is set.")
    elif not Path(s["log_path"]).is_file():
        good = False
        parts.append("The log file was not found.")
    else:
        parts.append(f"Log file found, last written at {time.strftime('%H:%M:%S', time.localtime(Path(s['log_path']).stat().st_mtime))}.")
    return go("/admin/servers", f"{s['name']}: " + " ".join(parts), error=not good)


@app.get("/admin/settings")
def settings_page(request: Request):
    with db.read() as con:
        check_admin(request, con)
        return page(request, con, "admin_settings.html", detected=detect_host_ip(),
                    settings={r["name"]: r["value"] for r in con.execute("SELECT * FROM setting")},
                    maps=con.execute("SELECT * FROM maps ORDER BY position").fetchall())


@app.post("/admin/settings/save")
def settings_save(request: Request, event_name: str = Form(""), host_ip: str = Form(""),
                  points_win: int = Form(), points_draw: int = Form(), stage_minutes: int = Form(),
                  stage_minutes_ctf: int = Form(35), mode_ctf: str = Form(""), mode_sd: str = Form(""),
                  kick_others: str = Form("1"),
                  weight_kills: int = Form(), weight_kd: int = Form(), weight_kpr: int = Form(),
                  weight_plants: int = Form(), weight_defuses: int = Form(), min_rounds: int = Form()):
    with db.write() as con:
        check_admin(request, con)
        if not (0 <= points_draw <= points_win <= 99):
            raise UserError("A draw cannot give more points than a win.")
        for mode in (mode_ctf, mode_sd):
            if not re.fullmatch(r"[A-Za-z0-9_]{0,40}", mode.strip()):
                raise UserError("A zPAM mode has only letters, digits and _. Example: comp_mr10")
        if not (5 <= stage_minutes <= 240 and 5 <= stage_minutes_ctf <= 240):
            raise UserError("Minutes per stage must be from 5 to 240.")
        weights = dict(weight_kills=weight_kills, weight_kd=weight_kd, weight_kpr=weight_kpr,
                       weight_plants=weight_plants, weight_defuses=weight_defuses)
        if min(weights.values()) < 0 or sum(weights.values()) != 100:
            raise UserError(f"The score weights must add up to 100. They add up to {sum(weights.values())}.")
        if not 0 <= min_rounds <= 100:
            raise UserError("Minimum rounds must be from 0 to 100 percent.")
        for name, value in dict(**weights, min_rounds=min_rounds, stage_minutes_ctf=stage_minutes_ctf,
                                mode_ctf=mode_ctf.strip(), mode_sd=mode_sd.strip(),
                                kick_others="1" if kick_others == "1" else "0", event_name=clean_name(event_name, "Event name", 30),
                                host_ip=valid_ip(host_ip) if host_ip.strip() else "",
                                points_win=points_win, points_draw=points_draw,
                                stage_minutes=stage_minutes).items():
            db.put(con, name, value)
    return go("/admin/settings", "Settings saved.")


@app.post("/admin/settings/maps/{map_id}/{action}")
def map_change(request: Request, map_id: int, action: str, name: str = Form(""), game_name: str = Form(""),
               position: int = Form(99), ctf: str = Form(""), sd: str = Form("")):
    with db.write() as con:
        check_admin(request, con)
        if action == "delete":
            if con.execute("SELECT 1 FROM stage WHERE map_id=?", (map_id,)).fetchone():
                raise UserError("That map is in the schedule. Choose another map there first.")
            con.execute("DELETE FROM maps WHERE id=?", (map_id,))
            return_message = "Map removed."
        elif action == "save":
            name = clean_name(name, "Map name", 30)
            if not re.fullmatch(r"[A-Za-z0-9_\-]{2,60}", game_name.strip()):
                raise UserError("The game name can contain only letters, digits, _ and -. Example: mp_toujane")
            if map_id:
                con.execute("UPDATE maps SET name=?,game_name=?,position=?,ctf=?,sd=? WHERE id=?",
                            (name, game_name.strip(), position, bool(ctf), bool(sd), map_id))
            else:
                con.execute("INSERT INTO maps(name,game_name,position,ctf,sd) VALUES (?,?,?,?,?)",
                            (name, game_name.strip(), position, bool(ctf), bool(sd)))
            return_message = "Map saved."
        else:
            raise UserError("Unknown action.")
    return go("/admin/settings", return_message)


@app.post("/admin/settings/password")
def password_change(request: Request, password: str = Form("")):
    with db.write() as con:
        check_admin(request, con)
        if len(password) < 6:
            raise UserError("The admin password must have at least 6 characters.")
        db.put(con, "admin_hash", hash_password(password))
        con.execute("DELETE FROM admin_session")
        return start_session(con)


@app.post("/admin/settings/start-over")
def start_over(request: Request, what: str = Form(""), confirm: str = Form("")):
    with db.read() as con:
        check_admin(request, con)
    if confirm.strip().upper() != "DELETE" or what not in ("schedule", "everything"):
        raise UserError("Nothing was deleted. Type DELETE to confirm.")
    db.backup("before_start_over")
    with db.write() as con:
        con.execute("DELETE FROM stage")
        db.put(con, "ended", "0")
        if what == "everything":
            con.execute("DELETE FROM device")
            con.execute("DELETE FROM player")
            con.execute("DELETE FROM team")
    return go("/admin", "Deleted. A backup was saved first.")
