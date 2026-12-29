"""Understands zPAM log lines (log version 2). No database or web code.

Field order was checked against a real zPAM 4.13 log. New zPAM versions only add fields at the end.
A match is played in "attempts": every LogInfo line starts one, and MatchEnd completes it.
"""
import re
from dataclasses import dataclass, field

LINE = re.compile(r"\s*\d+:\d\d (.*)")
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
    live: bool = False
    winner: str = ""
    reason: str = ""


@dataclass
class Attempt:
    first_line: int
    last_line: int = 0
    map: str = ""
    mode: str = ""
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


def analyse(lines):
    """Turn log lines into a list of attempts that contain at least one round."""
    attempts, a, header = [], Attempt(0), []

    def close(index):
        a.last_line = index
        if a.rounds or a.current:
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
                a = Attempt(index, map=f[4], mode=f[5])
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
                a = Attempt(index + 1)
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


def score(attempt, team_of, a, b):
    """Count rounds for teams a and b. team_of: identity -> team id, None if unknown.

    The side of each team is worked out again in every round. If a round alone does not show it, for
    example because a player was on the wrong side or the round ended before it was live, the other
    rounds of the same half decide: teams only swap sides between halves.
    """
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
          "first_kills", "longest", "clutches")


def player_stats(attempt):
    """identity -> counts for one attempt. Bomb explosions count as neither kill nor death."""
    stats = {}

    def row(who):
        return stats.setdefault(who, dict.fromkeys(COUNTS, 0))

    for r in attempt.rounds.values():
        for who in r.sides:
            row(who)["rounds"] += 1
        first = True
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
        for who, _ in r.clutches:
            row(who)["clutches"] += 1
    return stats


CHECKED = dict(kills="kills", deaths="deaths", headshots="headshots", grenades="grenades",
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
