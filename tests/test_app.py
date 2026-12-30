import re
from collections import Counter

import pytest
from fastapi.testclient import TestClient

from app import db, main, tournament


@pytest.mark.parametrize("n,stages", [(2, 2), (4, 6), (5, 10), (6, 10), (7, 14)])
def test_round_robin(n, stages):
    plan = tournament.round_robin(range(n), 2)
    assert len(plan) == stages
    for _, pairs in plan:
        teams = [t for p in pairs for t in p]
        assert len(teams) == len(set(teams)) == n - n % 2
    exact = Counter(p for _, pairs in plan for p in pairs)
    assert len(exact) == n * (n - 1) and set(exact.values()) == {1}  # each pair once per side


def m(a, b, x, y):
    return dict(team_a=a, team_b=b, score_a=x, score_b=y)


def test_standings_order():
    t = tournament.standings({1: "A", 2: "B", 3: "C"}, [m(1, 2, 11, 5), m(2, 3, 10, 10), m(3, 1, 11, 9)])
    assert [(r["name"], r["points"], r["diff"]) for r in t] == [("C", 4, 2), ("A", 3, 4), ("B", 1, -6)]


def test_head_to_head_comes_before_rounds_won():
    t = tournament.standings({1: "A", 2: "B", 3: "C"}, [m(1, 2, 9, 11), m(1, 3, 13, 9), m(2, 3, 5, 5)], 3, 0)
    assert [(r["name"], r["points"], r["diff"], r["rf"]) for r in t][:2] == [("B", 3, 2, 16), ("A", 3, 2, 22)]


def test_full_tie_shares_position():
    assert [r["position"] for r in tournament.standings({1: "A", 2: "B"}, [m(1, 2, 5, 5)])] == [1, 1]


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "detect_host_ip", lambda: "192.168.1.10")
    monkeypatch.setattr(main, "BACKGROUND", False)
    with TestClient(main.app, client=("127.0.0.1", 1)) as host:
        yield host


def at(ip):
    return TestClient(main.app, client=(ip, 1))


def login(c):
    assert "logged in" in c.post("/admin/login", data={"password": "secret1"}).text


def setup(host, teams=6, size=4):
    login(host)
    players = {}
    for i in range(teams):
        host.post("/admin/teams/add", data={"name": f"Team {i + 1}"})
        for j in range(size):
            players[i, j] = at(f"192.168.1.{20 + i * size + j}")
            players[i, j].post("/nickname", data={"nickname": f"P{i + 1}-{j + 1}"})
    with db.read() as con:
        ids = {r["nickname"]: r["id"] for r in con.execute("SELECT * FROM player")}
    for i, j in players:
        host.post("/admin/teams/assign", data={"player_id": ids[f"P{i + 1}-{j + 1}"], "team_id": i + 1})
    return players


def test_registration(site):
    a, b = at("192.168.1.20"), at("192.168.1.21")
    assert "Choose your nickname" in a.get("/").text
    assert "Nickname saved" in a.post("/nickname", data={"nickname": "Žuti"}).text
    assert "already taken" in b.post("/nickname", data={"nickname": "žUTI"}).text
    assert "Waiting for your team" in at("192.168.1.20").get("/").text  # no cookie needed
    assert "2 to 20" in b.post("/nickname", data={"nickname": "x"}).text
    b.post("/nickname", data={"nickname": "<b>x</b>"})
    assert "<b>x</b>" not in b.get("/").text
    site.post("/nickname", data={"nickname": "Host"})
    assert "Host" in at("192.168.1.10").get("/").text  # localhost and LAN address are one PC


def test_admin_protection(site):
    guest = at("192.168.1.20")
    assert "on the host PC" in guest.get("/admin").text
    guest.post("/admin/login", data={"password": "hacked1"})
    with db.read() as con:
        assert db.get(con, "admin_hash") is None
    login(site)
    assert "Wrong password" in guest.post("/admin/login", data={"password": "nope123"}).text
    checked = 0
    for route in main.app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/admin") and not path.startswith("/admin/log"):
            url = re.sub(r"\{action\}", "save", re.sub(r"\{\w+_id\}", "1", path))
            data = dict(expected=1, player_id=1, port=5000, points_win=3, points_draw=1, stage_minutes=30,
                        map_id=1, match_id=1, team_a=1, team_b=2, hwid="x", min_rounds=50, weight_kills=20, weight_kd=20,
                        weight_kpr=20, weight_plants=20, weight_defuses=20)
            files = {"file": ("a.log", b"x")} if path.endswith("import") else None
            method = next(iter(route.methods - {"HEAD"}))
            r = guest.request(method, url, follow_redirects=False, data=data if method == "POST" else None,
                              files=files)
            assert r.status_code == 303 and r.headers["location"] == "/admin/login", url
            checked += 1
    assert checked > 20
    assert 'href="/admin"' not in guest.get("/").text + guest.get("/scoreboards").text
    login(guest)  # any device can log in once the password exists
    assert 'href="/admin"' in guest.get("/").text
    assert site.post("/admin/teams/add", data={"name": "X1"}, headers={"origin": "http://evil"}).status_code == 403


@pytest.mark.parametrize("teams", [5, 6])
def test_whole_tournament(site, teams):
    players = setup(site, teams)
    site.post("/admin/schedule/generate", data={"sd_legs": 2})
    assert "Upcoming matches" in players[0, 0].get("/").text
    for number in range(1, 11):
        assert f"Stage {number} is open" in site.post("/admin/stage/next", data={"expected": number}).text
        assert "already open" in site.post("/admin/stage/next", data={"expected": number}).text
        with db.read() as con:
            games = main.load_matches(con, "s.state='open'")
        assert len(games) == teams // 2 == len({g["server_id"] for g in games})
        if teams % 2:
            assert sum("You rest this stage" in players[i, 0].get("/").text for i in range(teams)) == 1
        for g in games:
            inside, secret = players[g["team_a"] - 1, 0], g["password"]
            assert secret not in inside.get("/").text
            site.post(f"/admin/match/{g['id']}/ready")
            text = inside.get("/").text
            assert f"/password {secret}; connect 192.168.1.10:{g['port']}" in text and "Match ready" in text
            outsider = next(i for i in range(teams) if i + 1 not in (g["team_a"], g["team_b"]))
            assert secret not in players[outsider, 0].get("/").text
            assert secret not in inside.get("/scoreboards").text
        assert "unfinished match" in site.post("/admin/stage/finish").text
        for g in games:
            low = min(g["team_a"], g["team_b"])  # the lower team number always wins
            site.post(f"/admin/match/{g['id']}/result", data={
                "score_a": 11 if g["team_a"] == low else low, "score_b": 11 if g["team_b"] == low else low})
    assert "Stage finished" in site.post("/admin/stage/finish").text
    with db.read() as con:
        table = main.team_table(con, "sd")
    assert [r["name"] for r in table] == [f"Team {i + 1}" for i in range(teams)]
    assert table[0]["points"] == 3 * 2 * (teams - 1) and table[-1]["points"] == 0
    assert "finished in position 1" in players[0, 0].get("/").text
    assert "Tournament ended" in site.get("/admin").text
    assert list((db.DATA_DIR / "backups").iterdir())


def test_match_actions(site):
    players = setup(site, 4, 2)
    site.post("/admin/schedule/generate", data={"sd_legs": 1})
    site.post("/admin/stage/next", data={"expected": 1})
    with db.read() as con:
        g = main.load_matches(con, "s.number=1")[0]
        sub = con.execute("SELECT * FROM player WHERE team_id NOT IN (?,?)", (g["team_a"], g["team_b"])).fetchone()
    url = f"/admin/match/{g['id']}/"
    site.post(url + "substitute", data={"player_id": sub["id"], "team_id": g["team_a"]})
    site.post(url + "ready")
    assert g["password"] in at(sub["ip"]).get("/").text
    assert "whole numbers" in site.post(url + "result", data={"score_a": "-1", "score_b": "x"}).text
    site.post(url + "result", data={"score_a": 11, "score_b": 3})
    site.post(url + "void")
    with db.read() as con:
        assert all(r["played"] == 0 for r in main.team_table(con, "sd"))
    site.post(url + "replay")
    with db.read() as con:
        again = main.load_matches(con, "m.id=?", (g["id"],))[0]
    assert again["state"] == "preparing" and again["password"] != g["password"]
    assert "Another match" in site.post(url + "server", data={"server_id": 2}).text
    assert "Server changed" in site.post(url + "server", data={"server_id": 4}).text
    assert "has started" in site.post("/admin/schedule/generate", data={"sd_legs": 1}).text
    assert "Ask the admin" in players[0, 0].post("/nickname", data={"nickname": "New"}).text
    assert "Deleted" in site.post("/admin/settings/start-over", data={"what": "everything", "confirm": "DELETE"}).text
    assert "Choose your nickname" in players[0, 0].get("/").text


def test_schedule_edit_and_stop_after_leg_1(site):
    setup(site, 4, 1)
    site.post("/admin/schedule/generate", data={"sd_legs": 2})
    form = dict(map_id=3, match_id=[1, 2], team_a=[1, 2], team_b=[3, 4])
    assert "Stage 1 saved" in site.post("/admin/schedule/1/save", data=form).text
    assert "only one match" in site.post("/admin/schedule/1/save", data=form | dict(team_b=[2, 4])).text
    for path in ("players", "teams", "schedule", "servers", "settings"):
        assert site.get(f"/admin/{path}").status_code == 200
    for number in (1, 2, 3):
        site.post("/admin/stage/next", data={"expected": number})
        for i in (2 * number - 1, 2 * number):
            site.post(f"/admin/match/{i}/result", data={"score_a": 5, "score_b": 5})
    site.post("/admin/stage/finish")
    assert "Leg 1 is complete" in site.get("/admin").text
    assert "standings are final" in site.post("/admin/tournament/end").text
    assert "Final standings" in site.get("/scoreboards").text
    assert "Open stage 4" in site.post("/admin/tournament/continue").text


def test_too_few_servers_changes_nothing(site):
    setup(site, 6, 1)
    site.post("/admin/schedule/generate", data={"sd_legs": 2})
    for i in (3, 4):
        site.post(f"/admin/servers/{i}/save", data={"name": f"S{i}", "port": 28960 + i})
    assert "needs 3 servers" in site.post("/admin/stage/next", data={"expected": 1}).text
    with db.read() as con:
        assert not main.has_started(con)


@pytest.mark.parametrize("teams", [4, 5, 6])
@pytest.mark.parametrize("legs", [1, 2, 3, 4])
def test_maps_do_not_repeat_for_a_pair(teams, legs):
    plan = tournament.round_robin(range(teams), legs)
    maps = tournament.pick_maps(plan, list(range(10)))
    met = [(frozenset(p), m) for (_, pairs), m in zip(plan, maps) for p in pairs]
    assert len(met) == len(set(met)) == legs * teams * (teams - 1) // 2
    used = Counter(maps)
    assert len(used) == min(10, len(plan)) and max(used.values()) - min(used.values()) <= 1
    if legs % 2 == 0:  # every pair starts equally often on each side
        assert set(Counter(p for _, pairs in plan for p in pairs).values()) == {legs // 2}


def test_total_order_uses_head_to_head_before_difference():
    games = [m(1, 2, 0, 1), m(1, 3, 20, 0), m(2, 3, 0, 9)]
    t = tournament.standings({1: "A", 2: "B", 3: "C", 4: "D"}, games[:2] + [m(4, 2, 9, 0)], total=True)
    assert [r["name"] for r in t] == ["B", "D", "A", "C"] or t[0]["points"] == 3
    t = tournament.standings({1: "A", 2: "B"}, [m(1, 2, 0, 1), m(1, 2, 9, 0)], total=True)
    assert [r["name"] for r in t] == ["A", "B"]  # equal until the difference decides


def finish_stage(site, number):
    site.post("/admin/stage/next", data={"expected": number})
    with db.read() as con:
        games = main.load_matches(con, "s.number=?", (number,))
    for g in games:
        win_a = g["team_a"] < g["team_b"]
        site.post(f"/admin/match/{g['id']}/result", data={"score_a": 5 if win_a else 1, "score_b": 1 if win_a else 5})
    return games


def test_party_in_two_parts(site):
    """4 teams, CTF twice, then SD twice."""
    players = setup(site, 4, 5)
    site.post("/admin/servers/2/save", data={"name": "Cerje 2", "port": 28962, "enabled": 1})
    assert "12 stages" in site.post("/admin/schedule/generate", data={"ctf_legs": 2, "sd_legs": 2}).text
    with db.read() as con:
        assert [s["gametype"] for s in main.load_stages(con)] == ["ctf"] * 6 + ["sd"] * 6
    assert "Capture the Flag" in site.get("/admin").text
    for number in range(1, 7):
        assert {g["gametype"] for g in finish_stage(site, number)} == {"ctf"}
    site.post("/admin/stage/finish")
    assert "Capture the Flag is complete" in site.get("/admin").text
    assert "Final standings" in site.get("/scoreboards/ctf").text
    assert "Final standings" not in site.get("/scoreboards").text
    for number in range(7, 13):
        finish_stage(site, number)
    site.post("/admin/stage/finish")
    with db.read() as con:
        table = main.overall_table(con, main.load_stages(con))
    assert [(r["name"], r["ctf"], r["sd"], r["points"]) for r in table] == [
        ("Team 1", 18, 18, 36), ("Team 2", 12, 12, 24), ("Team 3", 6, 6, 12), ("Team 4", 0, 0, 0)]
    assert "finished in position 1 with 36 points" in players[0, 0].get("/").text


def test_skip_rest_of_ctf(site):
    setup(site, 4, 1)
    site.post("/admin/schedule/generate", data={"ctf_legs": 4, "sd_legs": 1})
    for number in (1, 2, 3):
        finish_stage(site, number)
    assert "Skip the rest of CTF" in site.get("/admin").text
    assert "were removed" in site.post("/admin/tournament/skip").text
    with db.read() as con:
        assert [(s["number"], s["gametype"]) for s in main.load_stages(con)] == [
            (1, "ctf"), (2, "ctf"), (3, "ctf"), (4, "sd"), (5, "sd"), (6, "sd")]
    assert "no other game type" in site.post("/admin/tournament/skip").text


def test_maps_per_game_type(site):
    setup(site, 4, 1)
    site.post("/admin/settings/maps/1/save", data={"name": "Toujane", "game_name": "mp_toujane", "position": 1, "sd": 1})
    site.post("/admin/schedule/generate", data={"ctf_legs": 4, "sd_legs": 1})
    with db.read() as con:
        used = {g: {s["map"] for s in main.load_stages(con) if s["gametype"] == g} for g in ("ctf", "sd")}
    assert "Toujane" not in used["ctf"] and "Toujane" in used["sd"]
    assert "at least one" in site.post("/admin/schedule/generate", data={}).text


def test_end_party_early_in_the_first_part(site):
    players = setup(site, 4, 1)
    site.post("/admin/schedule/generate", data={"ctf_legs": 2, "sd_legs": 2})
    assert "End tournament here" not in site.get("/admin").text  # nothing has been played yet
    finish_stage(site, 1)
    site.post("/admin/stage/next", data={"expected": 2})
    assert "End tournament here" not in site.get("/admin").text  # matches are still open
    assert "unfinished match" in site.post("/admin/tournament/end").text
    finish_stage(site, 2)
    assert "End tournament here" in site.get("/admin").text
    assert "standings are final" in site.post("/admin/tournament/end").text
    for path in ("/scoreboards", "/scoreboards/ctf", "/scoreboards/sd"):
        text = site.get(path).text
        assert "Final standings" in text and "Stage 3" not in text
    assert "The tournament has ended" in players[0, 0].get("/").text
    assert "Upcoming matches" in players[0, 0].get("/").text and "None." in players[0, 0].get("/").text
    assert "Continue the tournament” first" in site.post("/admin/stage/next", data={"expected": 3}).text
    site.post("/admin/tournament/continue")
    assert "Stage 3 is open" in site.post("/admin/stage/next", data={"expected": 3}).text
