"""Understands zPAM log lines (log version 2). No database or web code.

Field order was checked against a real zPAM 4.13 log. New zPAM versions only add fields at the end.
A match is played in "attempts": every LogInfo line starts one, and MatchEnd completes it.

Capture the Flag has no rounds: there a "round" is one half, and the final score comes from StatsStart.
zPAM does not log flags. The app therefore asks the server for the players' scores during the match and
stores them between the log lines as AppScore lines. In zPAM's ctf.gsc a score changes only like this:
enemy kill +1, team kill -1, killed by the world -1, flag captured +10, flag returned +2.
Kills are in the log, so the rest of the score shows the flags.
"""
import re
from dataclasses import dataclass, field

LINE = re.compile(r"\s*\d+:\d\d (.*)")
SETTING = re.compile(r"\\(g_gametype|mapname)\\([^\\]*)")
OTHER = {"allies": "axis", "axis": "allies"}


def fields(line):
    match = LINE.match(line)
    return match.group(1).rstrip("\r\n").split(";") if match else []


def clean_name(name):
    return re.sub(r"\^\d", "", name).strip()


def identity(hwid, guid, name):
    """hwid is best; guid can be 0 and names can change, so they are only fallbacks."""
    if hwid:
        return hwid
    return f"guid:{guid}" if guid not in ("", "0") else f"name:{clean_name(name).casefold()}"


def person(f):
    """(identity, guid, slot, name) from the lines that announce a player, otherwise None."""
    if f[0] in ("Connected", "Disconnected") and len(f) >= 6:
        guid, slot, name, hwid = f[1], f[2], f[3], f[5]
    elif f[0] == "RoundPlayer" and len(f) >= 8:
        guid, slot, name, hwid = f[2], f[3], f[4], f[7]
    else:
        return None
    return identity(hwid, guid, name), guid, int(slot), clean_name(name)


@dataclass
class Kill:
    victim: str
    victim_side: str
    attacker: str
    attacker_side: str
    weapon: str
    means: str
    distance: int
    damage: int

    @property
    def by_bomb(self):
        return self.means == "MOD_EXPLOSIVE" or "bomb" in self.weapon.lower()

    @property
    def by_enemy(self):
        return (self.attacker != self.victim and self.attacker_side in OTHER
                and self.attacker_side != self.victim_side)


@dataclass
class Round:
    number: int
    half: int = 1
    sides: dict = field(default_factory=dict)   # identity -> side
    kills: list = field(default_factory=list)
    damage: list = field(default_factory=list)  # (attacker, real damage to enemies)
    plants: list = field(default_factory=list)
    defuses: list = field(default_factory=list)
    clutches: list = field(default_factory=list)  # (identity, enemies alive), filled for the winner
    captures: list = field(default_factory=list)
    returns: list = field(default_factory=list)
    live: bool = False
    winner: str = ""
    reason: str = ""


@dataclass
class Attempt:
    first_line: int
    last_line: int = 0
    map: str = ""
    mode: str = ""
    gametype: str = "sd"
    kill_score: dict = field(default_factory=dict)  # CTF: identity -> score from kills in the log
    flag_score: dict = field(default_factory=dict)  # CTF: identity -> score from flags found so far
    last_rest: dict = field(default_factory=dict)
    scores_seen: bool = False
    rounds: dict = field(default_factory=dict)   # finished rounds
    current: Round | None = None
    names: dict = field(default_factory=dict)
    totals: dict = field(default_factory=dict)   # identity -> zPAM's own end-of-map numbers
    final_score: tuple | None = None
    complete: bool = False


def _number(text):
    try:
        return int(float(text))
    except ValueError:
        return 0


def _hit(f):
    victim, attacker = identity(f[15], f[1], f[3]), identity(f[17], f[5], f[7])
    if not f[17] and f[5] in ("", "0", "-1") and not clean_name(f[7]):
        attacker = ""  # the world: falling and similar
    return Kill(victim, f[4], attacker, f[8], f[9], f[11], _number(f[18]), _number(f[13]))


def _clutches(r):
    """Last player alive against two or more enemies, whose side then wins the round."""
    alive = {side: {p for p, s in r.sides.items() if s == side} for side in OTHER}
    found = {}
    for kill in r.kills:
        for players in alive.values():
            players.discard(kill.victim)
        for side, enemy in OTHER.items():
            if side not in found and len(alive[side]) == 1 and len(alive[enemy]) >= 2:
                found[side] = (next(iter(alive[side])), len(alive[enemy]))
    return [found[r.winner]] if r.winner in found else []


def score_line(scores):
    """The app's own line with the scores of all players on the server: {identity: score}."""
    return " 0:00 AppScore;" + ";".join(f"{who};{score}" for who, score in sorted(scores.items()))


def _read_scores(f, a, r):
    """Find new captures and returns in an AppScore line."""
    a.scores_seen = True
    for who, score in zip(f[1::2], f[2::2]):
        rest = int(score) - a.kill_score.get(who, 0)
        known = a.flag_score.get(who, 0)
        if a.last_rest.get(who) != rest:
            a.last_rest[who] = rest  # wait for the next reading: a kill may be logged a moment later
        elif rest > known:  # an odd point is a kill missing from the log, not a flag
            captures, returns = divmod(rest - known, 10)
            r.captures += [who] * captures
            r.returns += [who] * (returns // 2)
            a.flag_score[who] = rest
        elif rest < known:
            a.flag_score[who] = rest  # the player reconnected and starts from 0 again


def analyse(lines, gametype="sd"):
    """Turn log lines into a list of attempts that contain at least one round.

    gametype: what the match should be. It is needed because the lines of a match usually start after its
    LogInfo line: the app prepares the server first and then marks the match as ready.
    """
    def attempt(index, game_map="", mode="", game=gametype):
        new = Attempt(index, map=game_map, mode=mode, gametype=game)
        if game == "ctf":
            new.current = new.rounds[1] = Round(1, live=True)
        return new

    attempts, header = [], []
    a = attempt(0)

    def close(index):
        a.last_line = index
        played = any(r.sides or r.kills for r in a.rounds.values()) if a.gametype == "ctf" else a.rounds or a.current
        if played or a.scores_seen or a.complete:
            attempts.append(a)

    for index, line in enumerate(lines):
        f = fields(line)
        if not f:
            continue
        kind, r = f[0], a.current
        active = r is not None and r.live and not r.winner
        try:
            if kind == "LogInfo":
                close(index - 1)
                a = attempt(index, f[4], f[5], f[3])
            elif kind.startswith("InitGame:"):  # printed at every start and restart, also without LogInfo
                info = dict(SETTING.findall(line))
                if info.get("g_gametype", a.gametype) != a.gametype:
                    close(index - 1)
                    a = attempt(index, game=info["g_gametype"])
                a.map = a.map or info.get("mapname", "")
            elif a.gametype == "ctf" and kind == "HalfTime" and r:
                sides = {who: OTHER[side] for who, side in r.sides.items()}
                a.current = a.rounds[r.number + 1] = Round(r.number + 1, r.half + 1, sides, live=True)
            elif a.gametype == "ctf" and kind == "Team" and r and len(f) >= 7:
                who = identity(f[6], f[1], f[3])
                a.names[who] = clean_name(f[3])
                if f[4] in OTHER:
                    r.sides[who] = f[4]
                else:
                    r.sides.pop(who, None)
            elif kind == "AppScore":
                if a.gametype == "ctf" and r:
                    _read_scores(f, a, r)
            elif kind == "RoundStartInfo":
                # Printed again when a round is repeated: the unfinished round is dropped.
                a.current = Round(int(f[1]), int(f[2]))
            elif kind == "RoundLive":
                if r is None or r.winner:
                    a.current = r = Round(int(f[1]))
                r.live = True
            elif kind == "RoundPlayer":
                who = person(f)
                a.names[who[0]] = who[3]
                if r and f[5] in OTHER:
                    r.sides[who[0]] = f[5]
            elif kind == "Kill" and active:
                r.kills.append(_hit(f))
                if r.kills[-1].by_enemy and not r.kills[-1].by_bomb:
                    r.damage.append((r.kills[-1].attacker, r.kills[-1].damage))
                if a.gametype == "ctf":
                    k = r.kills[-1]
                    if k.by_enemy:
                        a.kill_score[k.attacker] = a.kill_score.get(k.attacker, 0) + 1
                    elif f[8] == "world":
                        a.kill_score[k.victim] = a.kill_score.get(k.victim, 0) - 1
                    elif k.attacker != k.victim:
                        a.kill_score[k.attacker] = a.kill_score.get(k.attacker, 0) - 1
                    # players can join late, so every kill also shows who is on which side.
                    for who, side, name in ((r.kills[-1].victim, f[4], f[3]), (r.kills[-1].attacker, f[8], f[7])):
                        if who and side in OTHER:
                            r.sides[who] = side
                            a.names[who] = clean_name(name)
            elif kind == "Damage" and active:
                hit = _hit(f)
                if hit.by_enemy and not hit.by_bomb:
                    r.damage.append((hit.attacker, hit.damage))
            elif kind == "Bomb" and active:
                who = identity(f[7], f[1], f[4])
                if f[5] == "bomb_plant":
                    r.plants.append(who)
                elif f[5] == "bomb_defuse":
                    r.defuses.append(who)
            elif kind == "RoundResult" and r is not None:
                r.winner, r.reason = f[2], f[3]
                r.clutches = _clutches(r)
                a.rounds[r.number] = r
            elif kind == "StatsStart":
                a.final_score = (int(f[4]), int(f[5]))
            elif kind == "StatsHeader":
                header = f[1:]
            elif kind == "PlayerStats" and header:
                row = dict(zip(header, f[1:]))
                a.totals[identity(row.get("hwid", ""), row.get("guid", ""), row["name"])] = row
            elif kind == "MatchEnd" and a.rounds:
                a.complete = True
                close(index)
                a = attempt(index + 1, game=a.gametype)
        except (IndexError, ValueError, KeyError, TypeError):
            continue  # a damaged or unknown line never stops the reader
    close(len(lines) - 1)
    return attempts


def chosen(attempts):
    """The attempt that counts: the first completed one, otherwise the newest."""
    return next((a for a in attempts if a.complete), attempts[-1] if attempts else None)


@dataclass
class Result:
    score_a: int = 0
    score_b: int = 0
    problems: list = field(default_factory=list)


def _flag_score(attempt, team_of, a, b):
    """CTF: at the end the game reports the score per side; the last half shows which team is on which side."""
    result, unknown = Result(), set()
    last = next((r for r in reversed(attempt.rounds.values()) if r.sides), None)
    if not attempt.complete:
        if not attempt.scores_seen:
            result.problems.append("The live score needs a working RCON connection.")
        for r in attempt.rounds.values():
            for who in r.captures:
                result.score_a += team_of.get(who) == a
                result.score_b += team_of.get(who) == b
        return result
    votes = {"allies": 0, "axis": 0}
    for who, side in (last.sides if last else {}).items():
        team = team_of.get(who)
        if side in OTHER and team in (a, b):
            votes[side if team == a else OTHER[side]] += 1
        elif team is None:
            unknown.add(who)
    if not attempt.final_score:
        result.problems.append("The log does not contain the final score.")
    elif votes["allies"] == votes["axis"]:
        result.problems.append("It is not clear which team played on which side.")
        if unknown:
            people = ", ".join(sorted(attempt.names.get(p, "?") for p in unknown))
            result.problems.append(f"Unknown players: {people}. Link them on the Players page.")
    else:
        allies, axis = attempt.final_score
        result.score_a, result.score_b = (allies, axis) if votes["allies"] > votes["axis"] else (axis, allies)
    return result


def score(attempt, team_of, a, b):
    """Count rounds for teams a and b. team_of: identity -> team id, None if unknown.

    The side of each team is worked out again in every round. If a round alone does not show it, for
    example because a player was on the wrong side or the round ended before it was live, the other
    rounds of the same half decide: teams only swap sides between halves.
    """
    if attempt.gametype == "ctf":
        return _flag_score(attempt, team_of, a, b)
    result = Result()
    unclear, strangers, unknown = [], set(), set()

    def side_of_a(rounds):
        votes = {"allies": 0, "axis": 0}  # for "team a plays on this side"
        foreign = 0
        for who, side in ((w, s) for r in rounds for w, s in r.sides.items()):
            team = team_of.get(who)
            if team == a:
                votes[side] += 1
            elif team == b:
                votes[OTHER[side]] += 1
            elif team is not None:
                foreign += 1
        if votes["allies"] == votes["axis"] or foreign >= votes["allies"] + votes["axis"]:
            return None
        return max(votes, key=votes.get)

    halves = {}
    for r in attempt.rounds.values():
        halves.setdefault(r.half, []).append(r)
    half_side = {half: side_of_a(rounds) for half, rounds in halves.items()}
    for r in attempt.rounds.values():
        for who in r.sides:
            team = team_of.get(who)
            if team is None:
                unknown.add(who)
            elif team not in (a, b):
                strangers.add(who)
        side = side_of_a([r]) or half_side[r.half]
        if side is None:
            unclear.append(r.number)
        elif r.winner in OTHER:
            if r.winner == side:
                result.score_a += 1
            else:
                result.score_b += 1

    def names(people):
        return ", ".join(sorted(attempt.names.get(p, "?") for p in people))

    if unclear:
        result.problems.append(f"The teams are not clear in {len(unclear)} round{'s' if len(unclear) > 1 else ''}.")
        if unknown:
            result.problems.append(f"Unknown players: {names(unknown)}. Link them on the Players page.")
        if strangers:
            result.problems.append(f"Players from other teams: {names(strangers)}.")
    elif attempt.final_score and sorted(attempt.final_score) != sorted((result.score_a, result.score_b)):
        x, y = attempt.final_score
        result.problems.append(f"The app counted {result.score_a} : {result.score_b}, but the game reports {x} : {y}.")
    return result


COUNTS = ("kills", "deaths", "headshots", "grenades", "melee", "plants", "defuses", "damage", "rounds",
          "first_kills", "longest", "clutches", "captures", "returns")


def player_stats(attempt):
    """identity -> counts for one attempt. Bomb explosions count as neither kill nor death.

    For CTF "rounds" is the number of matches, because there are no rounds.
    """
    ctf = attempt.gametype == "ctf"
    stats = {}

    def row(who):
        return stats.setdefault(who, dict.fromkeys(COUNTS, 0))

    for r in attempt.rounds.values():
        for who in r.sides:
            row(who)["rounds"] = 1 if ctf else row(who)["rounds"] + 1
        first = not ctf
        for k in r.kills:
            if k.by_bomb:
                continue
            row(k.victim)["deaths"] += 1
            if not k.by_enemy:
                continue
            s = row(k.attacker)
            s["kills"] += 1
            s["headshots"] += k.means == "MOD_HEAD_SHOT"
            s["grenades"] += k.means.startswith("MOD_GRENADE")
            s["melee"] += k.means == "MOD_MELEE"
            s["longest"] = max(s["longest"], k.distance)
            s["first_kills"] += first
            first = False
        for who, damage in r.damage:
            row(who)["damage"] += damage
        for who in r.plants:
            row(who)["plants"] += 1
        for who in r.defuses:
            row(who)["defuses"] += 1
        for who in r.captures:
            row(who)["captures"] += 1
        for who in r.returns:
            row(who)["returns"] += 1
        for who, _ in r.clutches:
            row(who)["clutches"] += 1
    return stats


CHECKED = dict(kills="kills", deaths="deaths", headshots="headshots", grenades="kills_grenade",  # the column "grenades" stays 0 in CTF
              
               plants="plants", defuses="defuses", melee="kills_knife", damage="damage_dealt")


def differences(attempt):
    """Compare with zPAM's own totals: [(name, statistic, app value, game value)].

    zPAM counts bomb explosions as deaths and kills and the app does not, so they are added here first.
    """
    ours, found = player_stats(attempt), []
    for k in (k for r in attempt.rounds.values() for k in r.kills if k.by_bomb):
        for who, stat in ((k.victim, "deaths"), (k.attacker if k.by_enemy else None, "kills")):
            if who in ours:
                ours[who][stat] += 1
    for who, theirs in attempt.totals.items():
        mine = ours.get(who, dict.fromkeys(COUNTS, 0))
        for stat, column in CHECKED.items():
            if column in theirs and mine[stat] != _number(theirs[column]):
                found.append((clean_name(theirs["name"]), stat, mine[stat], _number(theirs[column])))
    if attempt.gametype == "ctf" and attempt.final_score:
        captures = sum(s["captures"] for s in ours.values())
        if captures != sum(attempt.final_score):
            found.append(("All players", "flags captured", captures, sum(attempt.final_score)))
    return found


def leaderboard(players, weights, minimum=0.5):
    """players: [{name, team, **counts}]. Adds kd, kpr and score (0-100); returns eligible ones, best first."""
    most = max((p["rounds"] for p in players), default=0)
    rows = [dict(p, kd=p["kills"] / max(p["deaths"], 1), kpr=p["kills"] / p["rounds"])
            for p in players if p["rounds"] and p["rounds"] >= most * minimum]
    best = {k: max((r[k] for r in rows), default=0) for k in weights}
    for r in rows:
        r["score"] = sum(w * r[k] / best[k] for k, w in weights.items() if best[k])
    return sorted(rows, key=lambda r: (-round(r["score"], 6), -r["kills"], r["deaths"], r["name"].casefold()))
