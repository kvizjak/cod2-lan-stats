# Cerje LAN: CoD2 tournament and stats app specification

Version 2 · Dec 29, 2026 · @Karlo · Party: Jan 2, 2027

This version replaces version 1. Points marked † come from general knowledge of the game engine and must be tested on the real server.

## 1. Summary

A web app on the host PC runs the Cerje LAN tournament. Players register a nickname in the browser, see their team and matches, and copy the command that connects them to their server. The app reads the game servers' log files and updates the scoreboards. An admin page controls players, teams, the schedule and servers.

Everything runs on one Windows PC in the local network, including the game servers. One player also plays on that PC.

### Terms

| Term | Meaning |
| --- | --- |
| Round | One Search and Destroy round inside the game |
| Match | Two teams playing one map |
| Stage | A set of matches played at the same time |
| Leg | One full round robin; a double round robin has two legs |
| Side | Allies or Axis; teams swap sides at half-time |

### Decisions

| Topic | Decision |
| --- | --- |
| Event | One event, Cerje LAN; no support for multiple events |
| Players | 20-30, mostly 4v4 |
| Format | Double round robin, changeable; no final |
| Time for matches | 6-7 hours |
| Map pool | 10 maps |
| Builder | Claude, once this specification is approved |
| Match | One map, draws allowed; zPAM `comp_lan` rules or 20 rounds, first to 11 (to be decided) |
| Schedule | Fully visible from the start; the admin opens each stage |
| Teams | Made by hand, using a skill rating |
| Servers | The app sets map and password over RCON; it does not start or stop servers |
| Results | Saved automatically at map end; the admin can correct them |
| Language | English |
| Scoreboards | Update after each match, provisional until the stage is finished |

## 2. Tournament format

### Size and duration

Total time is the number of stages multiplied by the time per stage, including warm-up and changeover.

| Teams | Matches per team | Total matches | Stages | Servers | At 35 min per stage | Fits 6-7 h |
| --- | --- | --- | --- | --- | --- | --- |
| 5 | 8 | 20 | 10, one team rests in each | 2 | 5 h 50 min | Yes |
| 6 | 10 | 30 | 10 | 3 | 5 h 50 min | Yes |
| 7 | 12 | 42 | 14, one team rests in each | 3 | 8 h 10 min | No |

**Plan for at most 6 teams.** Use 6 teams for 24-30 players, with 4-5 players each and the fifth player rotating in. With 20-23 players, use 5 teams. Seven teams would need stages of 25-30 minutes.

**Time target:** 35 minutes per stage, made up of about 30 minutes of play and 5 minutes of changeover. This leaves 10-70 minutes for breaks and delays. Time one full `comp_lan` match in the first test. If it takes more than 30 minutes, reduce the rounds per half before the party.

**Leg 1 is a complete tournament by itself.** After leg 1, start leg 2 only if the remaining time covers all five of its stages. Otherwise stop there; the standings are still fair. The admin page shows the average stage time and the expected finish time to support this decision.

**Match rules are not fixed in the app.** It reads the score and the end of the match from the log, so the rules can change on the server without changing the app. The option under consideration is 20 rounds, first to 11, with a draw at 10-10. Such a match lasts 11-20 rounds. At an assumed 2 minutes per round that is 22-40 minutes, and a stage lasts as long as its slowest match. Decide after the timed test match.

### Schedule rules

- The app generates the schedule from the team list. Every pair meets once in each leg, with starting sides swapped in leg 2.
- With an odd number of teams, one team rests in each stage. My team shows "You rest this stage".
- All matches in a stage use the same map.
- The app suggests a map order and the admin can change it. With 5 or 6 teams there are 10 stages and 10 maps, so each map is played once and no pair meets twice on the same map.
- The admin can edit any match that has not started. Generating the schedule again is allowed only before the first stage opens.

### Map pool

| Map | Game name† |
| --- | --- |
| Toujane | `mp_toujane` |
| Burgundy | `mp_burgundy` |
| Dawnville | `mp_dawnville` |
| Carentan | `mp_carentan` |
| Matmata | `mp_matmata` |
| Caen | `mp_trainstation` |
| Moscow | `mp_downtown` |
| Villers-Bocage | `mp_breakout` |
| Leningrad | `mp_leningrad` |
| Wallendar | `mp_rhine` |

The zPAM map pack may contain corrected versions under slightly different names. Check the names and load every map once in the rehearsal. The game name is an editable field on the admin page.

If the tournament might stop after leg 1, put the five favourite maps in stages 1-5.

### Team standings

A win gives 3 points, a draw 1 and a loss 0. Ties are resolved in this order:

1. Round difference
2. Points in matches between the tied teams
3. Rounds won
4. Admin decision

## 3. Players and identity

### Registration

1. A player opens `http://<host-ip>:8080` on their gaming PC.
2. The app reads the PC's IPv4 address and asks for a nickname.
3. The nickname is saved and linked to that IP. It must be unique, ignoring upper and lower case.
4. The page warns: "Register on the PC you will play on, not on your phone."
5. On later visits the app recognises the PC and opens My team.

Players can change their nickname until the first stage opens. After that only the admin can. Scoreboards always show the app nickname, not the in-game name.

### Linking a player to game events

Log lines contain no IP address, so the app joins three sources:

1. The log shows that a player with a certain `hwid` joined in a certain slot.
2. RCON `status` shows which IP is in that slot.
3. The IP identifies the registered player, and the app stores the `hwid` for that player.

From then on `hwid` is the main identifier and IP the fallback. `guid` may be 0 for everyone on a LAN†, so the app never relies on it.

| Situation | What the app does |
| --- | --- |
| IP changed, known `hwid` | Recognises the player in the game and updates the IP |
| IP changed, browser visit before any game | Shows registration; the admin can reassign the device |
| Unknown device in a match | Adds it to the "Unassigned" list; its events are kept and credited once assigned |
| `hwid` and IP point to different players | Uses `hwid` and warns the admin |
| Player on the host PC | Treats `127.0.0.1`, `::1` and the host's LAN IP as the same device |

### Teams, skill and substitutes

- The admin gives each player a skill rating from 1 to 5, visible only to the admin.
- The admin assigns players by hand. The page shows each team's total and average rating while they do.
- The admin can add a player to another team for a single match. The player's statistics stay their own; the match result counts for the team they played for.

## 4. Pages

### My team (home page)

**Top: connection panel.** It appears when the admin opens a stage and the server is ready.

- Opponent, map, server name and starting side
- Connect command with a copy button
- Match status

```
/password k7m2x9; connect 192.168.1.10:28961
```

Test whether the game console accepts both commands on one line†. If not, show two lines with two copy buttons. The standard browser clipboard function is blocked on plain `http://` addresses, so the button needs the older copy method, with the text selectable as a fallback.

**Below:** team members, upcoming matches with stage, opponent and map, and finished matches with scores.

| State | What the player sees |
| --- | --- |
| Not registered | Nickname form |
| No team yet | "Waiting for the admin to assign your team" |
| Team set, no stage open | Upcoming matches, "Waiting for the next stage" |
| Stage open | Connection panel |
| Own match finished | Result, "Waiting for other matches" |
| Resting | "You rest this stage" |
| Tournament finished | Final position and link to Scoreboards |

Connect commands are sent only to the two teams in that match and to the admin.

### Scoreboards

Visible to everyone, in this order:

1. **Team standings:** position, played, won, drawn, lost, rounds won and lost, difference, points
2. **Top 10 players:** score, kills, deaths, K/D, kills per round, plants, defuses, rounds played
3. **Top 5 categories:** see section 5
4. **Match results** by stage

A "Provisional" label appears while a stage is open.

### Admin

Protected by one shared password and usable from any device, including a phone. The admin is likely to be playing too, so common actions should take one or two taps.

| Section | Actions |
| --- | --- |
| Players | Rename, rate, reassign device, remove, resolve unassigned devices |
| Teams | Create, rename, assign players, see rating totals |
| Schedule | Generate, edit, choose maps, open stage, finish stage, see expected finish time |
| Live | Match status, who is connected or missing, wrong-server and wrong-side warnings |
| Match | Correct score, enter result by hand, void, replay, add substitute |
| Servers | Name, address, port, log file, RCON password, test connection |
| Settings | Score weights, minimum rounds, points per win and draw |

## 5. Statistics

Everything is calculated from stored events, so a corrected rule also applies to earlier matches. Warm-up, practice, void matches and rounds without a `RoundResult` do not count.

### Counting rules

| Item | Rule |
| --- | --- |
| Kill | Enemy killed, excluding bomb explosion |
| Death | Any death, including suicide and team kill, excluding bomb explosion |
| K/D | kills ÷ max(deaths, 1) |
| Rounds played | Rounds in which the player is in the line-up |
| Kills per round | kills ÷ rounds played |

Leaving bomb explosions out changes version 1. App totals can therefore differ from the in-game scoreboard; the cross-check with zPAM totals must allow for this.

### Top 10 player score

The five values have different scales, so each is divided by the best value among eligible players. The weighted sum gives a score from 0 to 100.

| Component | Weight |
| --- | --- |
| Total kills | 30% |
| K/D | 20% |
| Kills per round | 20% |
| Bombs planted | 15% |
| Bombs defused | 15% |

```
score = 100 × (0.30 × kills / best_kills
             + 0.20 × kd / best_kd
             + 0.20 × kpr / best_kpr
             + 0.15 × plants / best_plants
             + 0.15 × defuses / best_defuses)
```

**Example:** a player has 90 kills, K/D 1.5, 0.75 kills per round, 6 plants and 2 defuses. The best values are 120, 2.0, 1.0, 10 and 5. The score is 22.5 + 15 + 15 + 9 + 6 = **67.5**.

- **Eligibility:** at least half as many rounds as the player with the most rounds. This stops one lucky match from topping the list.
- If the best value in a component is 0, that component is 0 for everyone.
- Ties are resolved by total kills, then fewer deaths.
- Scores are relative, so a player's score can fall when someone else improves. The page should say so.
- Weights can be changed on the admin page. Do not change them after the first match.

### Top 5 categories

| Category | Rule | Version |
| --- | --- | --- |
| Grenade kills | `MOD_GRENADE_SPLASH` | First |
| Headshots | `MOD_HEAD_SHOT` | First |
| Bombs planted | `Bomb` with `bomb_plant` | First |
| Bombs defused | `Bomb` with `bomb_defuse` | First |
| Melee kills | `MOD_MELEE` | First |
| First kills | First enemy kill after `RoundLive` | If time allows |
| Longest kill | Largest `distance`; about 0.0254 m per game unit† | If time allows |
| Clutches | Last player alive against two or more enemies wins the round | If time allows |

Shots fired, accuracy, movement and smoke usage are not in the log.

## 6. Game servers

### Search and Destroy

Attackers plant a bomb at site A or B. Defenders stop the plant or defuse the bomb. There are no respawns.

| Round ends when | Winner |
| --- | --- |
| All defenders die before a plant | Attackers |
| All attackers die before a plant | Defenders |
| Time runs out without a plant | Defenders |
| Bomb explodes | Attackers |
| Bomb is defused | Defenders |

### Setup

Use game version 1.3, [CoD2x](https://github.com/callofduty2x/CoD2x) 1.4.6.8 and [zPAM 4.12](https://github.com/eyza-cod2/zpam3) on the servers, with a compatible CoD2x on every player PC. Run one server process per simultaneous match, plus one configured spare.

| Server | Port | Log file |
| --- | --- | --- |
| Cerje 1 | 28961 | `games_mp_1.log` |
| Cerje 2 | 28962 | `games_mp_2.log` |
| Cerje 3 | 28963 | `games_mp_3.log` |
| Spare | 28964 | `games_mp_4.log` |

Port 28960 stays free because the game client on the host PC normally uses it†.

Shared `server.cfg`:

```
set g_gametype "sd"
set g_logSync "1"
set logfile "0"
set rcon_password "<long random letters and digits>"
set pam_mode "comp_lan"
```

Example start command, one per server:

```
CoD2MP_s.exe +set dedicated 1 +set net_port 28961 +set g_log games_mp_1.log +set sv_hostname "Cerje 1" +exec server.cfg +map mp_toujane
```

- `dedicated 1` is the LAN setting; `2` announces the server on the internet†.
- `logfile` is off because several servers would share one console log file. Turn it on only when testing a single server.
- Put `zpam412.iwd`, `zpam_maps_v7.iwd` and `server.cfg` in `main`, and leave `fs_game` empty.

### Host PC, which is also a gaming PC

- Reserve a fixed IP for it and connect it by cable.
- Allow the app port and server ports through Windows Firewall.
- Turn off sleep and automatic restarts for updates.
- Start servers and app before the game. Provide one start script for all of them.
- Do not run the app in Docker: every visitor could appear to have the same IP.
- In the rehearsal, check that the host player's game stays smooth with all servers full.

### Opening a stage

When the admin opens a stage, the app does this for each match:

1. Assigns a free server and creates a random password.
2. Sets the password over RCON (`g_password`)†.
3. Removes players left from the previous match, because a new password does not disconnect them†.
4. Loads the match map.
5. Checks that the server answers with the right map, then shows the connect command.

If RCON fails, the admin page shows the exact commands to enter by hand and a "Server is ready" button.

**Never change the map before `MatchEnd` has been read.** zPAM does not print final totals when a map is changed by RCON.

## 7. Match tracking

| Match state | Meaning | Next |
| --- | --- | --- |
| Planned | In the schedule | Preparing |
| Preparing | App is setting up the server | Ready, or Problem |
| Ready | Connect command is visible | Live |
| Live | First round has started with both expected teams | Finished, or Problem |
| Finished | Result saved | Void |
| Problem | Server down, wrong players or unclear result | Preparing, or Finished by hand |
| Void | Does not count | Preparing for a replay |

- A match is linked to one server from the moment it is prepared until it finishes. Other events on that server are ignored for statistics.
- A team's side is worked out in every round from its members in `RoundPlayer`. It is never assumed from the previous round, so side swaps are safe.
- If the majority on a side does not match an expected team, the admin gets a warning.
- If a match restarts, the app keeps both attempts and counts only the completed one. The log test must show how a restart differs from half-time.
- After a crash, the admin chooses between a replay and entering the score by hand. A score entered by hand affects team standings but adds no player statistics.
- A stage can be finished when all its matches are finished. Opening the next stage is always an admin action.

## 8. Log and RCON reference

Log format: [zPAM documentation](https://github.com/eyza-cod2/zpam3/blob/master/README.md#server-log-games_mplog-for-stats-applications).

| Line | Used for |
| --- | --- |
| `LogInfo` | Log version, map and mode |
| `Connected`, `Disconnected`, `Team` | Slot, name, `hwid`, team changes |
| `RoundStartInfo` | Round, half, attackers, defenders, score |
| `RoundLive`, `RoundPlayer` | Round start and line-up |
| `Damage`, `Kill` | Weapon, damage, death type, hit location, distance |
| `Bomb`, `BombExploded` | Plant, defuse, player, site |
| `RoundResult` | Winner, reason, score, duration |
| `StatsHeader`, `PlayerStats` | Final totals for cross-checking |
| `MatchEnd` | Match is over |

- Fields are separated by `;`. Parse by position, ignore unknown lines and accept extra fields at the end.
- A killing hit appears only as `Kill`, not also as `Damage`.
- One grenade can produce several `Kill` lines with the same time.
- `RoundStartInfo` can appear twice after a timeout.
- zPAM does not report shotgun or knife kills as headshots.
- Read names with a tolerant single-byte encoding and remove colour codes such as `^1`.

RCON uses UDP on the server's game port: four `0xFF` bytes, then `rcon <password> <command>`†. Replies can span several packets. Ask for `status` when a player joins and at round start, not continuously, and send commands to a server one at a time.

## 9. App design

**Stack:** one Python program with FastAPI, SQLite and simple server-rendered pages that refresh every 5 seconds. No internet is needed while it runs, so all scripts and styles are stored locally.

| Part | Job |
| --- | --- |
| Web app | Player, scoreboard and admin pages |
| Log reader, one per server | Reads new lines, handles partial lines, remembers its position |
| RCON client | Server setup and slot-to-IP mapping |
| Match tracker | Links events to matches and moves match states |
| Statistics | Calculates standings and player tables from events |

### Data model

| Table | Key fields |
| --- | --- |
| `player` | id, nickname, ip, hwid, skill, team |
| `team` | id, name |
| `server` | id, name, address, port, log path, RCON password |
| `map` | id, display name, game name |
| `stage` | id, number, leg, map, state, opened, finished |
| `match` | id, stage, team A, team B, server, password, state, score A, score B, result source |
| `match_player` | match, player, team; includes substitutes |
| `attempt` | id, match, start, end, counts |
| `round` | attempt, number, half, attacking team, winner, reason, duration |
| `round_player` | round, player, team, side |
| `kill_event` | round, attacker, victim, weapon, death type, hit location, distance, time |
| `damage_event` | round, attacker, victim, weapon, damage, time |
| `bomb_event` | round, player, action, site, time |
| `raw_line` | server, file position, time read, text |
| `setting` | name, value |

Raw lines are always saved first, so statistics can be rebuilt if the parser is fixed during the party. Copy the database to a second disk or PC after every stage.

### Security

This is a private party, so protection is light. The RCON password never leaves the host PC, admin pages need the admin password, and player input is escaped before display. Someone who changes their IP could impersonate another player; that is an accepted risk.

## 10. Build plan

There are four days left, so the app must be useful even if log reading is not finished. The tournament part with results entered by hand comes first.

| Day | Goal | Done when |
| --- | --- | --- |
| Tue Dec 29 | Record a real test match with 2-3 PCs | A log contains headshot, grenade, melee, plant, defuse, explosion, half-time and match end |
| Wed Dec 30 | Registration, teams, schedule, connect commands, manual results, team standings | A tournament can be run without log reading |
| Thu Dec 31 | Log reader, player linking, match tracking, statistics | The recorded log gives the correct score and kill totals |
| Fri Jan 1 | RCON setup, full rehearsal on the host PC, fixes | Two servers run at once and results appear by themselves |
| Sat Jan 2 | Party | No new features; only fixes |

**Cut in this order if time is short:** clutches, longest kill, first kills, automatic RCON setup, side warnings.

**After the party:** big screen page, kill feed, Croatian text, other tournament formats.

### Tests on the real server

- [ ] `hwid` appears in the log and stays the same after reconnecting
- [ ] RCON `status` shows the LAN IP of every player, including the one on the host PC
- [ ] Three servers run from one installation with separate logs
- [ ] The one-line connect command works
- [ ] zPAM keeps the password set over RCON after a map change
- [ ] The log shows how a bomb explosion kill, half-time, a restart and a draw look
- [ ] Duration of one full `comp_lan` match; the target is 30 minutes or less
- [ ] All 10 maps load on the server and on a player PC
- [ ] Everything works with the internet disconnected

### Before the party

- [ ] Every PC has CoD2 1.3, CoD2x, zPAM files and the map pack
- [ ] Every player has their own legitimate copy and CD key
- [ ] IP addresses are reserved in the router
- [ ] CoD2x and zPAM versions are frozen
- [ ] Enough network ports, cables and power for 30 PCs

## 11. Risks

| Risk | Response |
| --- | --- |
| Only four days to build | Manual results first; fixed cut order |
| Double round robin takes too long | At most 6 teams; time a match early; decide after leg 1 whether to continue |
| Host PC fails | Database copies; app and servers installed on a second PC |
| Host player's game stutters | Move servers to a spare PC if one is available |
| Log differs from the documentation | Test on day one; keep raw lines |
| Players register on phones | Warning on the page; admin reassigns the device |
| Players join the wrong server | Separate passwords; warning on the admin page |

## 12. Status

Version 2 of the app is built. The sample log and RCON reply from Dec 29 (zPAM 4.13, `comp_mr10`) confirmed these points:

- `comp_mr10` is the 20-round mode in which 11 rounds win. The 13-round 1v1 test took about 12 minutes including half-time.
- `hwid` and a non-zero `guid` are present, and `status` shows the LAN address of every player, including the one on the host PC.
- `LogInfo` starts a new match. Half-time prints `HalfTime` without a new `LogInfo`.
- The app's totals are equal to zPAM's own totals for both players.

Changes from the plan above:

- The app does not remove old players from a server, because a kick may also block them from joining their next match†.
- Rounds, kills and bomb events are not stored in their own tables. Each match keeps its original log lines, and all statistics are calculated from them.
- A player can have several linked games, for example after changing PC.
- A result can also be imported from a log file.

The second test on Dec 29 added:

- Linking players by PC address over RCON works.
- Bomb deaths are logged as `MOD_EXPLOSIVE`, and a side change before a round as `MOD_SUICIDE`. Suicides and team kills are recognised.
- If a round does not show which side a team is on, the other rounds of the same half decide.

Still to check on the real server: a draw, two or more servers at once, and a full 4v4 match.

## 13. Change on Dec 30: two games

This section replaces earlier statements about a single game type.

- The party has two parts with the same players and teams: Capture the Flag (CTF), then Search and Destroy (SD).
- Each part has its own round robin, from single to quadruple. Expected: 18-20 players in 4 teams of 4-5, which gives 3 stages and 6 matches per round robin, on 2 servers.
- Player score in CTF: the same weights as in SD, with captures instead of plants, returns instead of defuses, and kills per match instead of kills per round.
- Party standings: points of both parts together, then points between tied teams, matches won, and difference.
- Player total: the average of the scores of the games played so far. A game with too few rounds or matches counts as 0.
- A CTF result comes from the final score line (`StatsStart`) and the sides in the last half.

**Checked with a real CTF log and the zPAM 4.13 scripts:**

- zPAM logs no flag captures or returns. The team score is only logged at the end.
- In CTF a player's score changes by +1 for an enemy kill, -1 for a team kill, -1 when killed by the world, +10 for a capture and +2 for a return. The app reads the scores with RCON `status`, subtracts the kills in the log and gets the flags. This also gives the live score.
- zPAM refuses a `pam_mode` that does not fit the running game type. The app therefore loads the map with the new game type first and sets the mode afterwards; zPAM then loads the map again.
- When a server is prepared, the app sets `sv_kickBanTime` to 0 and removes everyone with `clientkick`. All players join their next match with the new connect command.
