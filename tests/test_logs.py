import re
import socket
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from app import db, gamelog, main, rcon, tracker
from test_app import at, login, setup, site  # noqa: F401

DATA = Path(__file__).parent / "data"
LOG = (DATA / "games_mp.log").read_bytes()
VIZ, DADO = "11111111111111111111111111111111", "22222222222222222222222222222222"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(rcon, "GAP", 0)  # only FakeServer(limit=...) needs the real pauses
    for d in (tracker.connected, tracker.log_status, tracker.rcon_status, tracker.setup, tracker.running, tracker._cache, tracker._next_status):
        d.clear()


def test_real_log():
    first, second = gamelog.analyse(LOG.decode("cp1252").splitlines())
    assert first.complete and not second.complete
    assert gamelog.score(first, {VIZ: 1, DADO: 2}, 1, 2) == gamelog.Result(11, 2, [])
    assert gamelog.score(first, {VIZ: 1, DADO: 2}, 2, 1) == gamelog.Result(2, 11, [])
    stats = gamelog.player_stats(first)
    assert stats[VIZ] == dict(kills=10, deaths=1, headshots=3, grenades=2, melee=1, plants=3, defuses=0, damage=1082,
                              rounds=13, first_kills=10, longest=1961, clutches=0, captures=0, returns=0)
    assert gamelog.differences(first) == []  # same as zPAM's own totals


def test_real_log_with_player_on_the_wrong_side():
    """Dec 29, second test: both players on Axis in round 6, no line-up in round 5, suicides, a team kill
    and a death by the bomb."""
    attempt = gamelog.chosen(gamelog.analyse((DATA / "games_mp_teamkill.log").read_text("cp1252").splitlines()))
    assert attempt.map == "mp_toujane_fix" and attempt.complete and not attempt.rounds[5].sides
    assert gamelog.score(attempt, {VIZ: 1, DADO: 2}, 1, 2) == gamelog.Result(11, 2, [])
    assert gamelog.score(attempt, {VIZ: 1, DADO: 2}, 2, 1) == gamelog.Result(2, 11, [])
    stats = gamelog.player_stats(attempt)
    assert (stats[VIZ]["kills"], stats[VIZ]["deaths"]) == (8, 2)  # zPAM: 3 deaths, with the bomb
    assert (stats[DADO]["kills"], stats[DADO]["deaths"]) == (0, 9)  # the team kill is a death, not a kill
    assert gamelog.differences(attempt) == []


def test_real_status():
    game_map, players = rcon.parse_status((DATA / "rcon_status.txt").read_text())
    assert game_map == "mp_burgundy"
    assert players == [dict(slot=0, score=0, guid="1000000001", name="CERJENEBOJSEVIZ", ip="192.168.88.98"),
                       dict(slot=1, score=0, guid="-200000002", name="dado", ip="192.168.88.133")]


class Sim:
    """Writes a log like zPAM for any number of players. Players are (hwid, team letter)."""

    def __init__(self, a, b):
        self.teams, self.lines, self.n = {"a": a, "b": b}, [], 0
        self.add("LogInfo;2;zpam413;sd;mp_toujane;comp_mr10;;1")

    def add(self, text):
        self.lines.append(f" 10:00 {text}")

    def who(self, p):
        return next(t for t, ps in self.teams.items() if p in ps)

    def side(self, p):
        return "allies" if (self.who(p) == "a") == (self.n <= 10) else "axis"

    def start(self):
        self.n += 1
        self.add(f"RoundStartInfo;{self.n};{1 if self.n <= 10 else 2};0;allies;axis;0;0;x;y;1")
        self.add(f"RoundLive;{self.n};120;1")
        for p in self.teams["a"] + self.teams["b"]:
            self.add(f"RoundPlayer;{self.n};0;1;^1{p};{self.side(p)};;{p};1;m1garand_mp;webley_mp")

    def kill(self, victim, attacker, means="MOD_RIFLE_BULLET", weapon="m1garand_mp"):
        a = f"0;1;{attacker};{self.side(attacker)}" if attacker else "0;-1;;"
        self.add(f"Kill;0;1;{victim};{self.side(victim)};{a};{weapon};100;{means};head;100;;{victim};;{attacker};500;1")

    def win(self, team):
        p = self.teams[team][0]
        self.add(f"RoundResult;{self.n};{self.side(p)};eliminated;0;0;1;1")

    def end(self):
        self.add("MatchEnd;")
        return self.lines


A, B = ["a1", "a2", "a3", "a4"], ["b1", "b2", "b3", "b4"]
TEAMS = dict.fromkeys(A, 1) | dict.fromkeys(B, 2)


def test_counting_rules():
    s = Sim(A, B)
    s.start()
    s.kill("a1", "a1")                                             # suicide: a death only
    s.kill("a2", "a3")                                             # team kill: a death only
    s.kill("a3", "b1")                                             # first kill
    s.kill("a4", "b1", "MOD_EXPLOSIVE", "planted_bomb_mp")         # bomb: nothing
    s.kill("b4", "", "MOD_FALLING")                                # world: a death only
    s.win("b")
    s.kill("b2", "a1")                                             # after the round: nothing
    stats = gamelog.player_stats(gamelog.analyse(s.end())[0])
    assert {k: (v["kills"], v["deaths"]) for k, v in stats.items() if v["kills"] or v["deaths"]} == {
        "a1": (0, 1), "a2": (0, 1), "a3": (0, 1), "b1": (1, 0), "b4": (0, 1)}
    assert stats["b1"]["first_kills"] == 1 and stats["b1"]["damage"] == 100


def test_clutch_and_side_swap():
    s = Sim(A, B)
    for n in range(1, 13):
        s.start()
        if n == 1:
            for victim in ("a2", "a3", "a4"):
                s.kill(victim, "b1")
            for victim in B:
                s.kill(victim, "a1")
        s.win("a" if n in (1, 2, 11, 12) else "b")  # rounds 11 and 12 are after the side swap
    attempt = gamelog.analyse(s.end())[0]
    assert gamelog.score(attempt, TEAMS, 1, 2) == gamelog.Result(4, 8, [])
    assert [k for k, v in gamelog.player_stats(attempt).items() if v["clutches"]] == ["a1"]


def test_repeated_round_counts_once():
    s = Sim(A, B)
    s.start()
    s.kill("a1", "b1")
    s.n = 0  # timeout: the same round starts again
    s.start()
    s.kill("a2", "b1")
    s.win("b")
    stats = gamelog.player_stats(gamelog.analyse(s.end())[0])
    assert stats["b1"]["kills"] == 1 and stats["b1"]["rounds"] == 1


def test_damaged_lines_do_not_stop_the_reader():
    lines = LOG.decode("cp1252").splitlines()
    broken = [x for line in lines for x in (line, line[:len(line) // 2], "garbage", " 1:11 Kill;;;", "")]
    assert gamelog.score(gamelog.chosen(gamelog.analyse(broken)), {VIZ: 1, DADO: 2}, 1, 2).score_a == 11


def test_leaderboard_example_from_specification():
    def p(name, **k):
        return dict(name=name, **(dict(kills=0, deaths=1, plants=0, defuses=0, rounds=120) | k))
    weights = dict(kills=30, kd=20, kpr=20, plants=15, defuses=15)
    rows = gamelog.leaderboard([p("me", kills=90, deaths=60, plants=6, defuses=2),
                                p("best", kills=120, deaths=60, plants=10, defuses=5),
                                p("short", kills=50, rounds=59)], weights)
    assert [(r["name"], round(r["score"], 1)) for r in rows] == [("best", 100), ("me", 67.5)]


def open_match(site, tmp_path, **server):
    """Two players from the real log, one open match, server 1 with a log file."""
    login(site)
    for i, (name, ip) in enumerate((("viz", "192.168.88.98"), ("dado", "192.168.88.133")), 1):
        site.post("/admin/teams/add", data={"name": f"Team {name}"})
        at(ip).post("/nickname", data={"nickname": name})
        site.post("/admin/teams/assign", data={"player_id": i, "team_id": i})
    path = tmp_path / "games_mp_1.log"
    r = site.post("/admin/servers/1/save", data=dict(name="Cerje 1", port=28961, enabled=1, log_path=f'"{path}"') | server)
    assert "saved" in r.text
    site.post("/admin/schedule/generate", data={"sd_legs": 2})
    site.post("/admin/stage/next", data={"expected": 1})
    return path


def row(sql):
    with db.read() as con:
        return con.execute(sql).fetchone()


def test_log_is_followed_live(site, tmp_path):  # noqa: F811
    path = open_match(site, tmp_path)
    tracker.log_tick()
    assert "does not exist yet" in tracker.log_status[1]
    path.write_bytes(LOG[:3000])
    tracker.log_tick()
    assert row("SELECT count(*) FROM raw_line")[0] == 0  # the match is not ready yet
    site.post("/admin/match/1/ready")
    states = []
    for i in range(3000, len(LOG), 777):  # pieces that end in the middle of lines
        with open(path, "ab") as f:
            f.write(LOG[i:i + 777])
        tracker.log_tick()
        states.append(row("SELECT state FROM matches WHERE id=1")[0])
        if len(states) == 12:
            assert "Unknown player" in site.get("/admin").text
    assert list(dict.fromkeys(states)) == ["live", "problem"]
    assert "Link them on the Players page" in site.get("/admin").text
    # linking only one of the two players is enough to know the sides
    assert "linked" in site.post("/admin/devices/link", data={"hwid": VIZ, "player_id": 1}).text
    m = row("SELECT * FROM matches WHERE id=1")
    viz_is_a = m["team_a"] == 1
    assert (m["state"], m["result_source"]) == ("finished", "log")
    assert (m["score_a"], m["score_b"]) == ((11, 2) if viz_is_a else (2, 11))
    site.post("/admin/devices/link", data={"hwid": DADO, "player_id": 2})
    page = at("192.168.88.98").get("/scoreboards").text
    assert "Top 10 players" in page and "10.00" in page and "50 m" in page and "85.0" in page
    # lines after the match (a new map in the real log) were not added
    assert "MatchEnd" in row("SELECT text FROM raw_line ORDER BY id DESC")[0]
    # nothing is counted twice, also after a restart of the app
    tracker._cache.clear()
    tracker.log_tick()
    with db.read() as con:
        assert [p["kills"] for p in main.player_table(con)] == [10, 1]
    # a corrected score keeps the statistics; a replay removes them
    site.post("/admin/match/1/result", data={"score_a": 9, "score_b": 9})
    with db.read() as con:
        assert main.player_table(con)[0]["kills"] == 10
    site.post("/admin/match/1/replay")
    with db.read() as con:
        assert main.player_table(con)[0]["kills"] == 0


def test_old_log_is_skipped_and_new_file_is_read_from_the_start(site, tmp_path):  # noqa: F811
    (tmp_path / "games_mp_1.log").write_bytes(LOG)
    path = open_match(site, tmp_path)
    site.post("/admin/match/1/ready")
    tracker.log_tick()
    assert row("SELECT count(*) FROM raw_line")[0] == 0
    path.write_bytes(LOG[-2000:] + LOG)  # replaced by another, longer file
    tracker.log_tick()
    assert row("SELECT state FROM matches WHERE id=1")[0] == "problem"  # read; players not linked yet


def test_import(site, tmp_path):  # noqa: F811
    open_match(site, tmp_path)
    assert "no completed" in site.post("/admin/match/1/import", files={"file": ("x.log", b"hello")}).text
    assert "needs your attention" in site.post("/admin/match/1/import", files={"file": ("x.log", LOG)}).text
    site.post("/admin/devices/link", data={"hwid": VIZ, "player_id": 1})
    assert row("SELECT state FROM matches WHERE id=1")[0] == "finished"


class FakeServer(threading.Thread):
    """Answers like a CoD2 server with zPAM."""

    MODES = {"sd": ("comp", "comp_mr10"), "ctf": ("comp", "comp_15min")}

    def __init__(self, limit=0.0):
        super().__init__(daemon=True)
        self.limit, self.last, self.ignored = limit, 0.0, 0
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", 0))
        self.port, self.map, self.password, self.commands = self.s.getsockname()[1], "mp_burgundy", "", []
        self.gametype = self.next_gametype = "sd"
        self.mode, self.scores = "comp_mr10", [0, 0]
        self.start()

    def answer(self, command):
        if command == "status":
            text = (DATA / "rcon_status.txt").read_text().replace("mp_burgundy", self.map).removeprefix("]status\n")
            for slot, score in enumerate(self.scores):
                text = text.replace(f"\n  {slot}     0 ", f"\n  {slot} {score:5} ")
            return text
        if command.startswith("map "):
            self.map, self.gametype = command[4:], self.next_gametype
            if self.mode not in self.MODES[self.gametype]:
                self.mode = "comp"
        elif command.startswith("set "):
            name, value = command[4:].split(" ", 1)
            value = value.strip('"')
            if name == "g_password":
                self.password = value
            elif name == "g_gametype":
                self.next_gametype = value
            elif name == "pam_mode" and value in self.MODES[self.gametype]:  # otherwise zPAM restores the old one
                self.mode = value
        elif command == "g_password":
            return f'"g_password" is: "{self.password}^7" default: "^7"'
        elif command == "pam_mode":
            return f'"pam_mode" is: "{self.mode}^7" default: "comp_mr10^7"'
        return ""

    def run(self):
        while True:
            data, peer = self.s.recvfrom(4096)
            if time.monotonic() < self.last + self.limit:  # like the game: no answer at all
                self.ignored += 1
                continue
            self.last = time.monotonic()
            _, password, command = data.removeprefix(rcon.PREFIX).decode().split(" ", 2)
            self.commands.append(command)
            text = self.answer(command) if password == "secret99" else "Bad rcon"
            for i in range(0, max(len(text), 1), 200):  # several packets
                self.s.sendto(rcon.PREFIX + b"print\n" + text[i:i + 200].encode(), peer)


def test_automatic_setup_and_linking(site, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tracker.time, "sleep", lambda _: None)
    fake = FakeServer()
    path = open_match(site, tmp_path, port=fake.port, address="127.0.0.1", rcon_password="secret99")
    tracker.rcon_tick(main.host_ip)
    m = row("SELECT * FROM matches WHERE id=1")
    assert m["state"] == "ready" and fake.map == "mp_toujane" and fake.password == m["password"]
    path.write_bytes(LOG[:9000])
    tracker.log_tick()
    tracker.rcon_tick(main.host_ip)
    assert dict(tuple(r) for r in [row(f"SELECT hwid,player_id FROM device WHERE hwid='{h}'") for h in (VIZ, DADO)]) == {VIZ: 1, DADO: 2}
    count = len(fake.commands)
    tracker._next_status.clear()
    tracker.rcon_tick(main.host_ip)
    assert len(fake.commands) == count  # everyone is linked, so no more questions
    path.write_bytes(LOG)
    tracker.log_tick()
    m = row("SELECT * FROM matches WHERE id=1")
    assert m["state"] == "finished" and sorted((m["score_a"], m["score_b"])) == [2, 11]
    assert "RCON works: map mp_toujane, 2 connected" in site.post("/admin/servers/1/test").text
    assert "secret99" not in site.get("/admin/servers").text


def test_setup_failures_are_shown(site, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tracker.time, "sleep", lambda _: None)
    fake = FakeServer()
    open_match(site, tmp_path, port=fake.port, address="127.0.0.1", rcon_password="wrong")
    tracker.rcon_tick(main.host_ip)
    assert "Automatic setup failed" in site.get("/admin").text
    assert row("SELECT state FROM matches WHERE id=1")[0] == "preparing"
    assert "Players can now" in site.post("/admin/match/1/ready").text  # by hand still works


def test_known_pc_with_new_address(site, tmp_path):  # noqa: F811
    open_match(site, tmp_path)
    with db.write() as con:
        tracker.remember_devices(con, LOG.decode("cp1252").splitlines()[:40], 1)
        con.execute("UPDATE device SET player_id=1 WHERE hwid=?", (VIZ,))
    tracker.link_devices(1, [dict(slot=0, score=0, guid="1000000001", name="CERJENEBOJSEVIZ", ip="192.168.88.77")])
    assert "Team viz" in at("192.168.88.77").get("/").text


def test_weights_must_add_up(site):  # noqa: F811
    login(site)
    data = dict(event_name="Cerje LAN", points_win=3, points_draw=1, stage_minutes=35, weight_kills=30, weight_kd=20,
                weight_kpr=20, weight_plants=15, weight_defuses=15, min_rounds=50)
    assert "Settings saved" in site.post("/admin/settings/save", data=data).text
    assert "add up to 100" in site.post("/admin/settings/save", data=data | {"weight_kills": 50}).text


def test_version_1_database_is_upgraded(tmp_path, monkeypatch):
    con = sqlite3.connect(tmp_path / "cerje.db")
    con.executescript("""CREATE TABLE server (id INTEGER PRIMARY KEY, name TEXT NOT NULL, address TEXT NOT NULL DEFAULT '',
        port INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1);
        INSERT INTO server(name,port) VALUES ('Old',28961);""")
    con.close()
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    db.init()
    db.init()
    with db.read() as con:
        s = con.execute("SELECT * FROM server ORDER BY id").fetchone()
        assert (s["name"], s["log_path"], s["log_offset"]) == ("Old", "", 0)


# ---------- Capture the Flag ----------

CTF = (DATA / "games_mp_ctf.log").read_text("cp1252").splitlines()


def test_real_ctf_log():
    attempts = gamelog.analyse(CTF)
    attempt = gamelog.chosen(attempts)
    assert (attempt.gametype, attempt.map, attempt.mode, attempt.complete) == ("ctf", "mp_cerje", "comp_10min", True)
    assert gamelog.score(attempt, {VIZ: 1, DADO: 2}, 1, 2) == gamelog.Result(2, 1, [])
    assert gamelog.score(attempt, {VIZ: 1, DADO: 2}, 2, 1) == gamelog.Result(1, 2, [])
    stats = gamelog.player_stats(attempt)
    assert (stats[VIZ]["kills"], stats[VIZ]["deaths"], stats[DADO]["kills"], stats[DADO]["deaths"]) == (4, 3, 3, 4)
    # zPAM's own numbers agree; only the flags are not in the log
    assert gamelog.differences(attempt) == [("All players", "flags captured", 0, 3)]


def with_scores(lines, events, every=1):
    """Play a log and add the scores that `status` would show. events: {line number: [(who, points)]}."""
    out, score = [], {VIZ: 0, DADO: 0}
    for n, line in enumerate(lines):
        f = gamelog.fields(line)
        if f[:1] == ["LogInfo"]:
            score = dict.fromkeys(score, 0)
        if f[:1] == ["Kill"]:
            score[f[17]] += 1
        for who, points in events.get(n, ()):
            score[who] += points
        out.append(line)
        if f[:1] != ["MatchEnd"] and n % every == 0:
            out += [gamelog.score_line(score)] * 2
    return out


def number_of(text, nth=0):
    return [n for n, line in enumerate(CTF) if text in line][nth]


def test_flags_from_player_scores():
    half = number_of("HalfTime")
    events = {half - 9: [(VIZ, 10)], half - 5: [(VIZ, 10), (DADO, 2)], half + 18: [(DADO, 12)], half + 22: [(VIZ, 2)]}
    for every in (1, 3):
        attempt = gamelog.chosen(gamelog.analyse(with_scores(CTF, events, every)))
        stats = gamelog.player_stats(attempt)
        assert (stats[VIZ]["captures"], stats[VIZ]["returns"]) == (2, 1)
        assert (stats[DADO]["captures"], stats[DADO]["returns"]) == (1, 2)
        assert gamelog.differences(attempt) == []


def test_live_ctf_score():
    half = number_of("HalfTime")
    lines = with_scores(CTF, {half - 9: [(VIZ, 10)], half + 25: [(DADO, 10)]})
    at_half = next(n for n, line in enumerate(lines) if "HalfTime" in line)
    team = {VIZ: 1, DADO: 2}
    live = gamelog.chosen(gamelog.analyse(lines[:at_half])[-1:])
    assert gamelog.score(live, team, 1, 2) == gamelog.Result(1, 0, [])
    without = gamelog.analyse(CTF[:half])[-1]
    assert "RCON" in gamelog.score(without, team, 1, 2).problems[0]


def test_score_details():
    kill = " 1:00 Kill;0;0;{v};{vs};0;1;{a};{as_};mp40_mp;100;{m};head;100;;{v};;{a};50;1"
    start = [" 0:00 LogInfo;2;zpam413;ctf;mp_x;comp_15min;;1"]

    def returns_and_captures(*parts):
        stats = gamelog.player_stats(gamelog.analyse(start + list(parts))[-1])
        return {k: (v["captures"], v["returns"]) for k, v in stats.items() if v["captures"] or v["returns"]}

    def s(**scores):
        return gamelog.score_line(scores)
    enemy = kill.format(v="b1", vs="axis", a="a1", as_="allies", m="MOD_RIFLE_BULLET")
    team_kill = kill.format(v="a2", vs="allies", a="a1", as_="allies", m="MOD_RIFLE_BULLET")
    suicide = kill.format(v="a1", vs="allies", a="a1", as_="allies", m="MOD_GRENADE_SPLASH")
    world = " 1:00 Kill;0;0;a1;allies;;-1;;world;none;100;MOD_FALLING;none;100;;a1;;;0;1"
    # none of these is a flag
    assert returns_and_captures(enemy, enemy, s(a1=2), s(a1=2), team_kill, s(a1=1), s(a1=1),
                                suicide, s(a1=1), s(a1=1), world, s(a1=0), s(a1=0)) == {}
    # two kills reach the score before the log: it must not look like a returned flag
    assert returns_and_captures(s(a1=0), s(a1=0), s(a1=2), enemy, enemy, s(a1=2), s(a1=2)) == {}
    # the same together with a real capture
    assert returns_and_captures(s(a1=0), s(a1=0), s(a1=11), enemy, s(a1=11), s(a1=11)) == {"a1": (1, 0)}
    # a kill that is missing from the log is not a flag and does not hide later flags
    assert returns_and_captures(s(a1=1), s(a1=1), s(a1=11), s(a1=11)) == {"a1": (1, 0)}
    # reconnecting resets the score to 0; flags before and after both count
    assert returns_and_captures(enemy, s(a1=11), s(a1=11), s(a1=0), s(a1=0), s(a1=2), s(a1=2)) == {"a1": (1, 1)}


def test_ctf_match_in_the_app(site, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tracker.time, "sleep", lambda _: None)
    fake = FakeServer()
    path = open_match(site, tmp_path, port=fake.port, address="127.0.0.1", rcon_password="secret99")
    site.post("/admin/settings/start-over", data={"what": "schedule", "confirm": "DELETE"})
    data = dict(event_name="Cerje LAN", points_win=3, points_draw=1, stage_minutes=35, weight_kills=30, weight_kd=20, weight_kpr=20,
                weight_plants=15, weight_defuses=15, min_rounds=50, mode_ctf="comp_15min", mode_sd="comp_mr10")
    assert "Settings saved" in site.post("/admin/settings/save", data=data).text
    site.post("/admin/schedule/generate", data={"ctf_legs": 1, "sd_legs": 1})
    site.post("/admin/stage/next", data={"expected": 1})
    tracker.rcon_tick(main.host_ip)
    assert (fake.gametype, fake.mode, fake.map) == ("ctf", "comp_15min", "mp_toujane")
    m = row("SELECT * FROM matches")
    assert m["state"] == "ready"
    # an SD log on a CTF match must not be accepted
    with db.write() as con:
        for i, h in enumerate((VIZ, DADO), 1):
            con.execute("INSERT INTO device VALUES (?,?,'x',1,?)", (h, h, i))
    assert "server played SD" in site.post(f"/admin/match/{m['id']}/import", files={"file": ("x.log", LOG)}).text
    site.post(f"/admin/match/{m['id']}/replay")
    # as in reality, the lines that name the game type are printed before the match is ready
    start = number_of("LogInfo;2;zpam413;ctf;mp_cerje;comp_10min") + 1
    path.write_bytes("\r\n".join(CTF[:start]).encode("cp1252") + b"\r\n")
    tracker.log_tick()
    site.post(f"/admin/match/{m['id']}/ready")
    lines = CTF[start:]
    half = next(n for n, line in enumerate(lines) if "HalfTime" in line)
    flags = {half - 9: (VIZ, 10), half - 6: (VIZ, 10), half - 3: (DADO, 10), half + 26: (DADO, 2)}
    slot = {VIZ: 0, DADO: 1}
    viz_page = at("192.168.88.98")
    live = []
    for n, line in enumerate(lines):
        with open(path, "a", newline="") as f:
            f.write(line + "\r\n")
        fields = gamelog.fields(line)
        if fields[:1] == ["Kill"]:
            fake.scores[slot[fields[17]]] += 1
        if n in flags:
            fake.scores[slot[flags[n][0]]] += flags[n][1]
        tracker.score_tick(main.host_ip)
        if n in flags:
            tracker.score_tick(main.host_ip)
            text = viz_page.get("/").text
            live.append(re.search(r'class="result">([^<]+)<', text)[1])
            assert 'class="result"' in site.get("/admin").text
    assert live == ["1 : 0", "2 : 0", "2 : 1", "2 : 1"]
    done = row("SELECT * FROM matches WHERE state='finished'")
    assert sorted((done["score_a"], done["score_b"])) == [1, 2] and done["result_source"] == "log"
    with db.read() as con:
        table = {p["name"]: (p["captures"], p["returns"]) for p in main.player_table(con, "ctf")}
        assert table == {"viz": (2, 0), "dado": (1, 1)}
        assert con.execute("SELECT count(*) FROM raw_line WHERE text LIKE '%AppScore%'").fetchone()[0] < 60
    ctf = site.get("/scoreboards/ctf").text
    assert "Flags captured" in ctf and "Bombs planted" not in ctf
    total = site.get("/scoreboards").text
    for title in main.TITLES.values():  # the whole party shows the lists of both games
        assert f'alt="{title}"' in total
    assert "CTF score" in total and "SD score" not in total  # SD has not been played yet
    assert "Some numbers differ" not in site.get("/admin").text
    # the change to SD needs the other mode again
    site.post("/admin/stage/next", data={"expected": 2})
    tracker.rcon_tick(main.host_ip)
    assert (fake.gametype, fake.mode) == ("sd", "comp_mr10")


def test_everyone_is_removed_before_the_next_match(site, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tracker.time, "sleep", lambda _: None)
    fake = FakeServer()
    open_match(site, tmp_path, port=fake.port, address="127.0.0.1", rcon_password="secret99")
    tracker.rcon_tick(main.host_ip)
    order = [next(i for i, c in enumerate(fake.commands) if c.startswith(start)) for start in (
        "set g_password", "set sv_kickBanTime 0", "clientkick 0", "clientkick 1", "map ")]
    assert order == sorted(order)
    assert row("SELECT state FROM matches WHERE id=1")[0] == "ready"
    # switched off in Settings
    with db.write() as con:
        db.put(con, "kick_others", "0")
    fake.commands.clear()
    site.post("/admin/match/1/void")
    site.post("/admin/match/1/replay")
    tracker.rcon_tick(main.host_ip)
    assert row("SELECT state FROM matches WHERE id=1")[0] == "ready"
    assert not [c for c in fake.commands if "kick" in c]


def recorded():
    """Everything the app stored during a real CTF match on Dec 30: log lines and player scores.

    The LogInfo line is not among them, because it was printed before the match was ready.
    """
    return (DATA / "match_ctf_recorded.txt").read_text("utf-8").splitlines()


def test_recorded_ctf_match():
    attempt = gamelog.chosen(gamelog.analyse(recorded(), "ctf"))
    assert attempt.complete and attempt.gametype == "ctf" and attempt.map == "mp_burgundy_fix"
    assert gamelog.score(attempt, {VIZ: 1, DADO: 2}, 1, 2) == gamelog.Result(3, 4, [])
    stats = gamelog.player_stats(attempt)
    assert (stats[VIZ]["captures"], stats[VIZ]["returns"]) == (3, 2)
    assert (stats[DADO]["captures"], stats[DADO]["returns"]) == (4, 3)
    assert gamelog.differences(attempt) == []  # also equal to zPAM's own totals


def test_recorded_ctf_match_live():
    seen = []
    for n in range(1, len(recorded())):
        attempt = gamelog.chosen(gamelog.analyse(recorded()[:n], "ctf"))
        if attempt:
            result = gamelog.score(attempt, {VIZ: 1, DADO: 2}, 1, 2)
            if not result.problems and (result.score_a, result.score_b) not in seen[-1:]:
                seen.append((result.score_a, result.score_b))
    assert seen == [(0, 0), (1, 0), (1, 1), (2, 1), (2, 2), (2, 3), (2, 4), (3, 4)]


def test_stuck_match_finishes_after_an_update(site, tmp_path):  # noqa: F811
    open_match(site, tmp_path)
    with db.write() as con:
        con.execute("UPDATE stage SET gametype='ctf' WHERE number=1")
        con.execute("UPDATE matches SET state='live' WHERE id=1")
        tracker.store_lines(con, 1, 1, recorded())
        for i, h in enumerate((VIZ, DADO), 1):
            con.execute("INSERT INTO device VALUES (?,?,'x',1,?)", (h, h, i))
    tracker.log_tick()
    m = row("SELECT * FROM matches WHERE id=1")
    assert m["state"] == "finished" and sorted((m["score_a"], m["score_b"])) == [3, 4]


def test_sd_match_without_its_first_line():
    lines = LOG.decode("cp1252").splitlines()
    first = next(i for i, x in enumerate(lines) if "comp_mr10" in x)
    attempt = gamelog.chosen(gamelog.analyse(lines[first + 1:], "sd"))
    assert gamelog.score(attempt, {VIZ: 1, DADO: 2}, 1, 2).score_a == 11 and attempt.map == "mp_toujane_fix"
    # an SD game on a server that should play CTF is still recognised as SD
    assert gamelog.chosen(gamelog.analyse(lines[first + 1:], "ctf")).gametype == "sd"


def test_commands_are_not_sent_too_quickly(site, tmp_path, monkeypatch):  # noqa: F811
    """The game ignores commands within half a second. Dec 30: setup failed when the mode was already right."""
    monkeypatch.setattr(tracker.time, "sleep", lambda _: None)
    monkeypatch.setattr(rcon, "GAP", 0.7)
    fake = FakeServer(limit=0.5)
    open_match(site, tmp_path, port=fake.port, address="127.0.0.1", rcon_password="secret99")
    others = [threading.Thread(target=rcon.status, args=("127.0.0.1", fake.port, "secret99")) for _ in range(3)]
    for t in others:  # other parts of the app use the same server at the same time
        t.start()
    tracker.rcon_tick(main.host_ip)
    assert tracker.setup == {} and row("SELECT state FROM matches WHERE id=1")[0] == "ready"
    assert fake.ignored == 0 and "set pam_mode" not in " ".join(fake.commands)


def test_a_lost_command_is_sent_again(monkeypatch):
    fake = FakeServer(limit=0.4)
    monkeypatch.setattr(rcon, "GAP", 0)
    assert "map:" in rcon.send("127.0.0.1", fake.port, "secret99", "status")
    assert "comp_mr10" in rcon.send("127.0.0.1", fake.port, "secret99", "pam_mode", timeout=0.3)
    assert fake.ignored


def test_default_is_not_the_current_value(monkeypatch):
    """Dec 30: SD ran as MR12, because the reply to `pam_mode` also contains the default from server.cfg."""
    monkeypatch.setattr(rcon, "send", lambda *_: '"pam_mode" is: "comp^7" default: "comp_mr10^7"')
    assert not rcon.has_value("", 1, "", "pam_mode", "comp_mr10")
    assert rcon.has_value("", 1, "", "pam_mode", "comp")
    monkeypatch.setattr(rcon, "send", lambda *_: '"pam_mode" is:"comp_mr10^7" default:"comp^7"')
    assert rcon.has_value("", 1, "", "pam_mode", "comp_mr10")
    assert not rcon.has_value("", 1, "", "pam_mode", "comp")


def test_wrong_mode_is_shown_to_the_admin(site, tmp_path):  # noqa: F811
    path = open_match(site, tmp_path)
    text = " 0:47 LogInfo;2;zpam413;sd;mp_toujane;{};;1\n"
    path.write_text(text.format("comp"))
    tracker.log_tick()
    site.post("/admin/match/1/ready")
    assert "The server runs in mode comp, but Settings say comp_mr10" in site.get("/admin").text
    with open(path, "a") as f:
        f.write(text.format("comp_mr10"))
    tracker.log_tick()
    assert "The server runs in mode" not in site.get("/admin").text
