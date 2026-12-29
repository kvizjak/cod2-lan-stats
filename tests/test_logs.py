import shutil
import socket
import sqlite3
import threading
from pathlib import Path

import pytest

from app import db, gamelog, main, rcon, tracker
from test_app import at, login, setup, site  # noqa: F401

DATA = Path(__file__).parent / "data"
LOG = (DATA / "games_mp.log").read_bytes()
VIZ, DADO = "11111111111111111111111111111111", "22222222222222222222222222222222"


@pytest.fixture(autouse=True)
def clean():
    for d in (tracker.connected, tracker.log_status, tracker.rcon_status, tracker.setup, tracker._cache, tracker._next_status):
        d.clear()


def test_real_log():
    first, second = gamelog.analyse(LOG.decode("cp1252").splitlines())
    assert first.complete and not second.complete
    assert gamelog.score(first, {VIZ: 1, DADO: 2}, 1, 2) == gamelog.Result(11, 2, [])
    assert gamelog.score(first, {VIZ: 1, DADO: 2}, 2, 1) == gamelog.Result(2, 11, [])
    stats = gamelog.player_stats(first)
    assert stats[VIZ] == dict(kills=10, deaths=1, headshots=3, grenades=2, melee=1, plants=3, defuses=0, damage=1082,
                              rounds=13, first_kills=10, longest=1961, clutches=0)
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
    assert players == [dict(slot=0, guid="1000000001", name="CERJENEBOJSEVIZ", ip="192.168.88.98"),
                       dict(slot=1, guid="-200000002", name="dado", ip="192.168.88.133")]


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
    site.post("/admin/schedule/generate", data={"legs": 2})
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
    """Answers like a CoD2 server."""

    def __init__(self):
        super().__init__(daemon=True)
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", 0))
        self.port, self.map, self.password, self.commands = self.s.getsockname()[1], "mp_burgundy", "", []
        self.start()

    def run(self):
        while True:
            data, peer = self.s.recvfrom(4096)
            _, password, command = data.removeprefix(rcon.PREFIX).decode().split(" ", 2)
            self.commands.append(command)
            text = ""
            if password != "secret99":
                text = "Bad rcon"
            elif command == "status":
                text = (DATA / "rcon_status.txt").read_text().replace("mp_burgundy", self.map).removeprefix("]status\n")
            elif command.startswith("map "):
                self.map = command[4:]
            elif command.startswith("set g_password "):
                self.password = command.split('"')[1]
            elif command == "g_password":
                text = f'"g_password" is: "{self.password}^7" default: "^7"'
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
    tracker.link_devices(1, [dict(slot=0, guid="1000000001", name="CERJENEBOJSEVIZ", ip="192.168.88.77")])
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
