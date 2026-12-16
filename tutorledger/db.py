"""SQLite: schema and connections.

WAL + synchronous=FULL, no ORM, writes only when something actually changed. The server ran from a USB flash
drive until 2026-12-06 (synchronous=NORMAL then, to save fsyncs); on the SSD a FULL commit costs ~1.5 ms, and a
commit that returned is on disk even if the power goes.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .config import KYIV

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY,
    email           TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL DEFAULT '',
    role            TEXT NOT NULL DEFAULT 'tutor',      -- tutor | admin
    refresh_token   TEXT,                                -- зашифрований
    calendar_id     TEXT,
    calendar_name   TEXT,
    sheet_id        TEXT,
    rate_ind        REAL NOT NULL DEFAULT 250,
    rate_grp        REAL NOT NULL DEFAULT 150,
    last_cal_sync   TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS allowlist (
    email     TEXT PRIMARY KEY,
    role      TEXT NOT NULL DEFAULT 'tutor',
    added_by  TEXT,
    added_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Події з Google Календаря (кеш). Час у UTC, ISO-рядок.
CREATE TABLE IF NOT EXISTS events (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event_id   TEXT NOT NULL,
    title      TEXT NOT NULL,
    start_utc  TEXT NOT NULL,
    end_utc    TEXT NOT NULL,
    removed    INTEGER NOT NULL DEFAULT 0,   -- 1: gone from the calendar or deleted; 2: handed over (lessons.py)
    PRIMARY KEY (user_id, event_id)
);
CREATE INDEX IF NOT EXISTS events_by_time ON events(user_id, start_utc);

-- Позначки журналу: живуть окремо від подій і не зникають при синхронізації.
-- A child handed over to another teacher (lessons.transfer_child): from `since` on, that child's own lessons in
-- from_user's calendar go to to_user's journal, also the ones the calendar adds later. History stays where it was.
CREATE TABLE IF NOT EXISTS transfers (
    id          INTEGER PRIMARY KEY,
    from_user   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    child_id    INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    to_user     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    since       TEXT NOT NULL,                  -- YYYY-MM-DD, Kyiv
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS marks (
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event_id      TEXT NOT NULL,
    status        TEXT,                -- NULL (не позначено) | done | cancelled
    cancelled_by  TEXT,                -- student | parents | tutor
    late          INTEGER NOT NULL DEFAULT 0,
    trial         INTEGER NOT NULL DEFAULT 0,
    topic         TEXT NOT NULL DEFAULT '',
    note          TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, event_id)
);

CREATE TABLE IF NOT EXISTS absences (
    user_id   INTEGER NOT NULL,
    event_id  TEXT NOT NULL,
    child_id  INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, event_id, child_id)
);

-- School subjects (the admin edits the list) and who teaches what. The first subject of a teacher (position 0)
-- is their main one: lessons count as it unless the title or the lesson says otherwise.
CREATE TABLE IF NOT EXISTS subjects (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS teacher_subjects (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject_id  INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, subject_id)
);

-- The school's students: one record per child for the whole school (school.py). A teacher's `children` row links to
-- it with children.student_id; the shared profile lives here and is copied into the linked children.
CREATE TABLE IF NOT EXISTS students (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL DEFAULT '',     -- short name, as first written in a calendar
    full_name     TEXT NOT NULL DEFAULT '',
    grade         TEXT NOT NULL DEFAULT '',
    school        TEXT NOT NULL DEFAULT '',
    parent_name   TEXT NOT NULL DEFAULT '',
    parent_phone  TEXT NOT NULL DEFAULT '',
    created_by    INTEGER,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    merged_into   INTEGER REFERENCES students(id)   -- the admin merged this duplicate into another student
);

-- Per-child report in a group lesson: what this child did and how it went.
CREATE TABLE IF NOT EXISTS child_reports (
    user_id   INTEGER NOT NULL,
    event_id  TEXT NOT NULL,
    child_id  INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    report    TEXT NOT NULL,
    PRIMARY KEY (user_id, event_id, child_id)
);

-- Дитина: те, що потрапляє в рядок Google Таблиці.
CREATE TABLE IF NOT EXISTS children (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,            -- коротке ім'я з календаря
    full_name  TEXT NOT NULL DEFAULT '', -- ПІБ для таблиці
    grade      TEXT NOT NULL DEFAULT ''  -- клас
);

-- Назва події = учень або група. alias_of — об'єднання двох назв.
CREATE TABLE IF NOT EXISTS titles (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title_key  TEXT NOT NULL,
    title      TEXT NOT NULL,
    alias_of   INTEGER REFERENCES titles(id) ON DELETE SET NULL,
    color      TEXT NOT NULL DEFAULT '',
    hidden     INTEGER NOT NULL DEFAULT 0,
    price      REAL,                       -- своя ціна за годину з дитини
    UNIQUE (user_id, title_key)
);

CREATE TABLE IF NOT EXISTS title_members (
    title_id  INTEGER NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
    child_id  INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    hours     REAL,                        -- «Ірина (1,5 год)»
    position  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (title_id, child_id)
);

-- Що застосунок востаннє записав у клітинку таблиці. Якщо в клітинці вже інше
-- значення — його вписала людина, і ми його не чіпаємо.
CREATE TABLE IF NOT EXISTS sheet_cells (
    user_id   INTEGER NOT NULL,
    sheet_id  TEXT NOT NULL,
    tab_id    INTEGER NOT NULL,
    row_key   TEXT NOT NULL,     -- нормалізоване ПІБ або __trial__
    col_key   TEXT NOT NULL,     -- d15i, d15g, plan_i, plan_g
    value     REAL,
    PRIMARY KEY (user_id, sheet_id, tab_id, row_key, col_key)
);

-- ПІБ з прив'язаної Google Таблиці (для зіставлення дітей з рядками таблиці).
CREATE TABLE IF NOT EXISTS sheet_roster (
    user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    pib      TEXT NOT NULL,
    grade    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS sheet_roster_user ON sheet_roster(user_id);

-- Виплати вчителям (вносить адмін).
CREATE TABLE IF NOT EXISTS payouts (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL,
    amount      REAL NOT NULL,
    paid_on     TEXT NOT NULL,           -- YYYY-MM-DD
    method      TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS payouts_by_month ON payouts(user_id, year, month);

-- What the parents paid (payments.py, admin only). No month: a payment covers the oldest unpaid month first.
-- No ON DELETE CASCADE: a child with payments is never deleted with them (merge_children moves them, is_orphan keeps).
CREATE TABLE IF NOT EXISTS parent_payments (
    id          INTEGER PRIMARY KEY,
    child_id    INTEGER NOT NULL REFERENCES children(id),
    amount      REAL NOT NULL,
    paid_on     TEXT NOT NULL,           -- YYYY-MM-DD
    method      TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS parent_payments_by_child ON parent_payments(child_id);

-- Settings of the whole school, changed on the admin pages.
CREATE TABLE IF NOT EXISTS app_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Сеанси входу (пристрої). У куці — випадковий токен, тут лише його SHA-256.
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY,
    token_hash  TEXT NOT NULL UNIQUE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    user_agent  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions(user_id);

-- Журнал змін позначок: хто, коли і що змінив (для адміністратора й прозорості для вчителів).
CREATE TABLE IF NOT EXISTS mark_log (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,   -- чий журнал
    event_id      TEXT NOT NULL,
    status        TEXT,
    cancelled_by  TEXT,
    late          INTEGER NOT NULL DEFAULT 0,
    what          TEXT NOT NULL DEFAULT '',      -- «статус, тема, ДЗ…»
    changed_by    TEXT,
    changed_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS mark_log_by_time ON mark_log(changed_at);

-- Teacher rates by month: a change applies from the 1st of the month it was made in (rates.py).
-- month = 'YYYY-MM'; '' = the rates before the first change.
CREATE TABLE IF NOT EXISTS rates (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    month       TEXT NOT NULL,
    rate_ind    REAL NOT NULL,
    rate_grp    REAL NOT NULL,
    share_pct   REAL NOT NULL,
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, month)
);

CREATE TABLE IF NOT EXISTS sync_log (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,     -- sheet | calendar
    trigger     TEXT NOT NULL,     -- auto | manual
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    ok          INTEGER NOT NULL,
    summary     TEXT NOT NULL      -- JSON
);
"""


# New columns: added to both new and existing databases (ALTER TABLE ADD COLUMN).
COLUMNS = [
    # rates: rate_* — teacher pay per hour per child; share_pct — the school's share of the parent price
    ("users", "share_pct", "REAL NOT NULL DEFAULT 50"),
    ("users", "payout_details", "TEXT"),            # payout details, encrypted JSON (admin only)
    ("users", "calendar_ids", "TEXT"),              # JSON [{id, name}] — chosen calendars (several allowed)
    ("users", "sheet_planned", "INTEGER NOT NULL DEFAULT 1"),   # 0: the sheet gets only marked lessons
    ("events", "meet_url", "TEXT NOT NULL DEFAULT ''"),
    ("events", "board_url", "TEXT NOT NULL DEFAULT ''"),
    ("events", "location", "TEXT NOT NULL DEFAULT ''"),
    ("marks", "homework", "TEXT NOT NULL DEFAULT ''"),
    ("marks", "next_plan", "TEXT NOT NULL DEFAULT ''"),
    ("marks", "format", "TEXT"),                    # NULL (auto) | online | offline
    ("marks", "changed_by", "TEXT"),                # who last changed the mark (email)
    ("absences", "late", "INTEGER NOT NULL DEFAULT 0"),  # cancelled late — paid
    ("children", "status", "TEXT NOT NULL DEFAULT 'regular'"),  # regular | trial | declined
    ("children", "school", "TEXT NOT NULL DEFAULT ''"),
    ("children", "parent_name", "TEXT NOT NULL DEFAULT ''"),
    ("children", "parent_phone", "TEXT NOT NULL DEFAULT ''"),
    ("children", "level", "TEXT NOT NULL DEFAULT ''"),
    ("children", "goals", "TEXT NOT NULL DEFAULT ''"),
    ("children", "pib_auto", "INTEGER NOT NULL DEFAULT 0"),   # full name was matched automatically — worth checking
    ("titles", "meet_url", "TEXT NOT NULL DEFAULT ''"),
    ("titles", "board_url", "TEXT NOT NULL DEFAULT ''"),
    ("titles", "format", "TEXT NOT NULL DEFAULT ''"),     # '' | online | offline
    # 0 until the browser comes back with the cookie; sessions from sign-ins whose answer never reached the browser
    # (slow server, a second tap on «Увійти») stay 0 and are removed. Sessions from before this column count as used.
    ("sessions", "used", "INTEGER NOT NULL DEFAULT 1"),
    ("titles", "subject_id", "INTEGER"),            # NULL — the teacher's main subject
    ("marks", "subject_id", "INTEGER"),             # NULL — the title's subject
    ("children", "student_id", "INTEGER"),          # the school student (school.py); NULL — not identified yet
    # JSON list of how to reach the child and the family (contacts.py); replaces parent_name/parent_phone, which
    # are kept only as the source of the one-time move below
    ("children", "contacts", "TEXT NOT NULL DEFAULT '[]'"),
    ("students", "contacts", "TEXT NOT NULL DEFAULT '[]'"),
    # «Учні» archive, per teacher: the date the child was taken off the list ('' = in the list) and how —
    # deleted (lessons stay in pay and the sheet) or hidden as «не учень» (its calendar names are hidden)
    ("children", "archived", "TEXT NOT NULL DEFAULT ''"),
    ("children", "archived_kind", "TEXT NOT NULL DEFAULT ''"),
    # lessons.py: calendar (Google) | manual (added in the journal) | moved (a copy of another teacher's lesson)
    ("events", "source", "TEXT NOT NULL DEFAULT 'calendar'"),
    ("events", "series", "TEXT"),                   # manual weekly lessons added together share it
    ("events", "origin_user", "INTEGER"),           # moved: whose lesson it was ...
    ("events", "origin_event", "TEXT"),             # ... and its event_id there (hidden there with removed=2)
    ("events", "created_by", "TEXT"),               # manual / moved: who did it (email)
]


def _move_parent_fields(conn: sqlite3.Connection, table: str) -> None:
    """Once: the old «ПІБ батьків» / «Телефон батьків» become the first contact."""
    from .contacts import dumps
    for r in conn.execute(f"SELECT id, parent_name, parent_phone FROM {table} "
                          "WHERE parent_name<>'' OR parent_phone<>''").fetchall():
        c = {"who": "Батьки", "name": r["parent_name"].strip(), "phone": r["parent_phone"].strip()}
        conn.execute(f"UPDATE {table} SET contacts=? WHERE id=?", (dumps([c]), r["id"]))


def migrate(conn: sqlite3.Connection) -> None:
    # the parents' payments are counted from the month this feature first ran (payments.py), not from the first lesson
    conn.execute("INSERT OR IGNORE INTO app_settings(key, value) VALUES ('parents_since', ?)",
                 (datetime.now(KYIV).strftime("%Y-%m"),))
    added = set()
    for table, column, decl in COLUMNS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
                added.add((table, column))
            except sqlite3.OperationalError as e:
                # the web server and the scheduler start together — the other process may have just added the column
                if "duplicate column" not in str(e):
                    raise
    for table in ("children", "students"):
        if (table, "contacts") in added:
            conn.execute("BEGIN")
            try:
                _move_parent_fields(conn, table)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
    if ("children", "student_id") in added:
        # once, in the process that added the column: children that already have a full name become school
        # students; the same full name at different teachers becomes one student
        from . import school
        conn.execute("BEGIN")
        try:
            for r in conn.execute("SELECT id FROM children WHERE full_name<>'' ORDER BY id").fetchall():
                school.link(conn, r["id"])
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")


BUSY_TIMEOUT = 30   # seconds to wait for another writer to release the database


def connect(path: Path) -> sqlite3.Connection:
    # A long busy timeout: better to wait for another writer (the scheduler's sync) than to show an error.
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def keep_wal(path: Path) -> sqlite3.Connection:
    """A connection held open for the whole life of the process and never used.

    When the last connection to a WAL database closes, SQLite checkpoints it (with fsync) and deletes the -wal and
    -shm files. With a connection per request that happened after every request — on the old flash drive seconds
    each, up to a minute when the disk was busy (a Google sign-in took 25–65 s). While this one is open, the WAL
    stays and is checkpointed only every ~1000 pages; still worth it on the SSD (no fsync + unlink per request)."""
    return connect(path)


def init_db(path: Path) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        migrate(conn)
    finally:
        conn.close()


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
