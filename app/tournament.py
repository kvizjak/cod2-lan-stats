"""Tournament rules without web or database code: schedule and team standings."""
from itertools import groupby


def round_robin(team_ids, legs=2):
    """Return stages as (leg, [(allies_team, axis_team), ...]). Sides swap in leg 2."""
    teams = list(team_ids)
    if len(teams) < 2:
        raise ValueError("At least two teams are needed")
    if len(teams) % 2:
        teams.append(None)  # whoever meets None rests
    half = len(teams) // 2
    first = []
    for number in range(len(teams) - 1):
        pairs = []
        for i in range(half):
            a, b = teams[i], teams[-1 - i]
            if a is None or b is None:
                continue
            pairs.append((b, a) if (number if i == 0 else i) % 2 else (a, b))
        first.append(pairs)
        teams = [teams[0], teams[-1], *teams[1:-1]]
    return [(leg, [(b, a) for a, b in pairs] if leg % 2 == 0 else pairs)
            for leg in range(1, legs + 1) for pairs in first]


def standings(teams, matches, win=3, draw=1):
    """teams: {id: name}; matches: finished ones as dicts with team_a/b and score_a/b.

    Order: points, round difference, points between tied teams, rounds won.
    Teams equal on all four share a position.
    """
    rows = {i: dict(id=i, name=n, played=0, won=0, drawn=0, lost=0, rf=0, ra=0, points=0)
            for i, n in teams.items()}

    def points(mine, theirs):
        return win if mine > theirs else draw if mine == theirs else 0

    sides = []
    for m in matches:
        sides.append((m["team_a"], m["team_b"], m["score_a"], m["score_b"]))
        sides.append((m["team_b"], m["team_a"], m["score_b"], m["score_a"]))
    for team, _, mine, theirs in sides:
        r = rows[team]
        r["played"] += 1
        r["won" if mine > theirs else "drawn" if mine == theirs else "lost"] += 1
        r["rf"] += mine
        r["ra"] += theirs
        r["points"] += points(mine, theirs)
    for r in rows.values():
        r["diff"] = r["rf"] - r["ra"]

    def main_key(r):
        return (-r["points"], -r["diff"])

    table = []
    for _, group in groupby(sorted(rows.values(), key=main_key), key=main_key):
        group = list(group)
        ids = {r["id"] for r in group}
        for r in group:
            r["h2h"] = sum(points(mine, theirs) for team, other, mine, theirs in sides
                           if team == r["id"] and other in ids)
        table += sorted(group, key=lambda r: (-r["h2h"], -r["rf"], r["name"].casefold()))
    previous = None
    for index, r in enumerate(table, 1):
        key = (*main_key(r), r["h2h"], r["rf"])
        r["position"] = table[index - 2]["position"] if key == previous else index
        previous = key
    return table
