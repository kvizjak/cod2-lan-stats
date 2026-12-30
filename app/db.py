"""SQLite storage: schema, connections, settings and backups."""
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DATA_DIR = Path(os.environ.get("CERJE_DATA", Path(__file__).resolve().parent.parent / "data"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS setting (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS admin_session (token TEXT PRIMARY KEY, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS team (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS player (
    id INTEGER PRIMARY KEY, nickname TEXT NOT NULL, nick_key TEXT NOT NULL UNIQUE,
    ip TEXT UNIQUE, hwid TEXT UNIQUE,
    skill INTEGER NOT NULL DEFAULT 3 CHECK (skill BETWEEN 1 AND 5),
    team_id INTEGER REFERENCES team(id) ON DELETE SET NULL);
CREATE TABLE IF NOT EXISTS server (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, address TEXT NOT NULL DEFAULT '',
    port INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS maps (
    id INTEGER PRIMARY KEY, position INTEGER NOT NULL, name TEXT NOT NULL, game_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stage (
    id INTEGER PRIMARY KEY, number INTEGER NOT NULL UNIQUE, leg INTEGER NOT NULL,
    map_id INTEGER REFERENCES maps(id) ON DELETE SET NULL,
    state TEXT NOT NULL DEFAULT 'planned' CHECK (state IN ('planned','open','finished')),
    opened REAL, finished REAL);
-- team_a starts as Allies, team_b as Axis
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY,
    stage_id INTEGER NOT NULL REFERENCES stage(id) ON DELETE CASCADE,
    team_a INTEGER NOT NULL REFERENCES team(id), team_b INTEGER NOT NULL REFERENCES team(id),
    server_id INTEGER REFERENCES server(id), password TEXT,
    state TEXT NOT NULL DEFAULT 'planned'
        CHECK (state IN ('planned','preparing','ready','live','finished','problem','void')),
    score_a INTEGER, score_b INTEGER, result_source TEXT, CHECK (team_a <> team_b));
CREATE TABLE IF NOT EXISTS substitute (
    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES team(id), PRIMARY KEY (match_id, player_id));
-- A game installation seen in a log. hwid holds the identity from gamelog.identity().
CREATE TABLE IF NOT EXISTS device (
    hwid TEXT PRIMARY KEY, name TEXT NOT NULL, ip TEXT, seen REAL NOT NULL,
    player_id INTEGER REFERENCES player(id) ON DELETE SET NULL);
-- Original log lines of each match. All statistics are calculated from these.
CREATE TABLE IF NOT EXISTS raw_line (
    id INTEGER PRIMARY KEY, server_id INTEGER, read_at REAL NOT NULL, text TEXT NOT NULL,
    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS raw_line_match ON raw_line(match_id, id);
"""
# Added in version 2; also applied to a version 1 database.
COLUMNS = [
    ("server", "log_path", "TEXT NOT NULL DEFAULT ''"), ("server", "rcon_password", "TEXT NOT NULL DEFAULT ''"),
    ("server", "log_offset", "INTEGER NOT NULL DEFAULT 0"), ("server", "log_tail", "TEXT NOT NULL DEFAULT ''"),
    ("matches", "note", "TEXT NOT NULL DEFAULT ''"),
    ("stage", "gametype", "TEXT NOT NULL DEFAULT 'sd'"),
    ("maps", "ctf", "INTEGER NOT NULL DEFAULT 1"), ("maps", "sd", "INTEGER NOT NULL DEFAULT 1"),
]

DEFAULTS = {
    "event_name": "Cerje LAN", "host_ip": "", "points_win": "3", "points_draw": "1",
    "stage_minutes": "35", "ended": "0",
    "weight_kills": "30", "weight_kd": "20", "weight_kpr": "20", "weight_plants": "15", "weight_defuses": "15",
    "min_rounds": "50",
    "stage_minutes_ctf": "35", "mode_ctf": "comp_15min", "kick_others": "1", "mode_sd": "comp_mr10",
}
MAPS = [
    ("Toujane", "mp_toujane"), ("Burgundy", "mp_burgundy"), ("Dawnville", "mp_dawnville"),
    ("Carentan", "mp_carentan"), ("Matmata", "mp_matmata"), ("Caen", "mp_trainstation"),
    ("Moscow", "mp_downtown"), ("Villers-Bocage", "mp_breakout"),
    ("Leningrad", "mp_leningrad"), ("Wallendar", "mp_rhine"),
]


def connect():
    con = sqlite3.connect(DATA_DIR / "cerje.db", timeout=10, isolation_level=None,
                          check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


@contextmanager
def read():
    con = connect()
    try:
        yield con
    finally:
        con.close()


@contextmanager
def write():
    """One all-or-nothing change; writers wait for each other."""
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def init():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = connect()
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SCHEMA)
    for table, column, kind in COLUMNS:
        if column not in [r["name"] for r in con.execute(f"PRAGMA table_info({table})")]:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    con.close()
    with write() as con:
        for item in DEFAULTS.items():
            con.execute("INSERT OR IGNORE INTO setting VALUES (?,?)", item)
        if get(con, "seeded") is None:
            for i, (name, game) in enumerate(MAPS, 1):
                con.execute("INSERT INTO maps(position,name,game_name) VALUES (?,?,?)", (i, name, game))
            for i, name in enumerate(("Cerje 1", "Cerje 2", "Cerje 3", "Spare")):
                con.execute("INSERT INTO server(name,port) VALUES (?,?)", (name, 28961 + i))
            put(con, "seeded", "1")


def get(con, name, default=None):
    row = con.execute("SELECT value FROM setting WHERE name=?", (name,)).fetchone()
    return row["value"] if row else default


def put(con, name, value):
    con.execute("INSERT INTO setting VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                (name, str(value)))


def backup(label):
    """Save a consistent copy of the database in data/backups."""
    folder = DATA_DIR / "backups"
    folder.mkdir(exist_ok=True)
    path = folder / f"{time.strftime('%Y-%m-%d_%H-%M-%S')}_{label}.db"
    target = sqlite3.connect(path)
    try:
        with read() as con:
            con.backup(target)
    finally:
        target.close()
    return path
