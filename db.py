"""
The database: one SQLite file on the Railway volume.

gunicorn runs two server processes that share this file, so every
connection uses WAL mode (readers never block the writer) and a busy
timeout (wait for the other process instead of failing).

The file lives in a hidden folder (/data/.internal/) so it never mixes with
the old Excel reports in /data/mall and /data/nirala.
"""

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, g

USERS_DDL = """CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY,
    username            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name        TEXT NOT NULL,
    password_hash       TEXT NOT NULL,
    role                TEXT NOT NULL CHECK (role IN ('owner','admin','manager','cro')),
    emp_store           TEXT,
    emp_user_id         TEXT,
    active              INTEGER NOT NULL DEFAULT 1,
    session_version     INTEGER NOT NULL DEFAULT 1,
    failed_logins       INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    created_at          TEXT NOT NULL,
    last_login_at       TEXT,
    last_login_ip       TEXT,
    password_changed_at TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    -- users v3: Owner and Admin logins are never anyone on a device, a CRO
    -- always is, and a Manager may be either (an external area manager isn't)
    CHECK ((role IN ('owner','admin') AND emp_user_id IS NULL)
           OR role = 'manager'
           OR (role = 'cro' AND emp_user_id IS NOT NULL)),
    UNIQUE (emp_store, emp_user_id)
);"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    store          TEXT PRIMARY KEY,
    display_name   TEXT NOT NULL,
    start_time     TEXT NOT NULL DEFAULT '09:00',
    grace_minutes  INTEGER NOT NULL DEFAULT 10,
    close_time     TEXT NOT NULL DEFAULT '21:00',
    sync_key_hash  TEXT,
    last_sync_at   TEXT,
    last_sync_note TEXT NOT NULL DEFAULT '',
    clock_warning  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS employees (
    store        TEXT NOT NULL REFERENCES stores(store),
    user_id      TEXT NOT NULL,
    name         TEXT NOT NULL DEFAULT '',
    on_device    INTEGER NOT NULL DEFAULT 1,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    PRIMARY KEY (store, user_id)
);

CREATE TABLE IF NOT EXISTS punches (
    store       TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    day         TEXT NOT NULL,
    ts          TEXT NOT NULL,
    punch_code  INTEGER,
    received_at TEXT NOT NULL,
    UNIQUE (store, user_id, ts)
);

CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY,
    username            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name        TEXT NOT NULL,
    password_hash       TEXT NOT NULL,
    role                TEXT NOT NULL CHECK (role IN ('owner','admin','manager','cro')),
    emp_store           TEXT,
    emp_user_id         TEXT,
    active              INTEGER NOT NULL DEFAULT 1,
    session_version     INTEGER NOT NULL DEFAULT 1,
    failed_logins       INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    created_at          TEXT NOT NULL,
    last_login_at       TEXT,
    last_login_ip       TEXT,
    password_changed_at TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    -- users v3: Owner and Admin logins are never anyone on a device, a CRO
    -- always is, and a Manager may be either (an external area manager isn't)
    CHECK ((role IN ('owner','admin') AND emp_user_id IS NULL)
           OR role = 'manager'
           OR (role = 'cro' AND emp_user_id IS NOT NULL)),
    UNIQUE (emp_store, emp_user_id)
);

CREATE TABLE IF NOT EXISTS user_stores (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    store   TEXT NOT NULL REFERENCES stores(store),
    PRIMARY KEY (user_id, store)
);

CREATE TABLE IF NOT EXISTS holidays (
    id         INTEGER PRIMARY KEY,
    store      TEXT NOT NULL REFERENCES stores(store),
    name       TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date   TEXT NOT NULL,
    set_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    set_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weekly_offs (
    id             INTEGER PRIMARY KEY,
    store          TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    weekdays       TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    set_by         INTEGER NOT NULL REFERENCES users(id),
    set_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leaves (
    id              INTEGER PRIMARY KEY,
    store           TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    start_date      TEXT NOT NULL,
    end_date        TEXT NOT NULL,
    staff_comment   TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','cancelled')),
    manager_comment TEXT NOT NULL DEFAULT '',
    created_by      INTEGER NOT NULL REFERENCES users(id),
    created_at      TEXT NOT NULL,
    decided_by      INTEGER REFERENCES users(id),
    decided_at      TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id       INTEGER PRIMARY KEY,
    at       TEXT NOT NULL,
    actor    INTEGER REFERENCES users(id),
    action   TEXT NOT NULL,
    target   TEXT NOT NULL DEFAULT '',
    details  TEXT NOT NULL DEFAULT '',
    ip       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comp_adjustments (
    id       INTEGER PRIMARY KEY,
    store    TEXT NOT NULL,
    user_id  TEXT NOT NULL,
    day      TEXT NOT NULL,
    kind     TEXT NOT NULL CHECK (kind IN ('cancel','grant')),
    note     TEXT NOT NULL,
    set_by   INTEGER NOT NULL REFERENCES users(id),
    set_at   TEXT NOT NULL,
    UNIQUE (store, user_id, day, kind)
);

-- a store's shifts; each day a person counts as on the shift whose start
-- is closest to their first punch
CREATE TABLE IF NOT EXISTS shifts (
    id            INTEGER PRIMARY KEY,
    store         TEXT NOT NULL REFERENCES stores(store),
    name          TEXT NOT NULL,
    start_time    TEXT NOT NULL,
    end_time      TEXT NOT NULL,
    grace_minutes INTEGER NOT NULL DEFAULT 10
);

-- a day's status set by hand (forgot to punch, punched for someone else,
-- ...); wins over what the punches say
CREATE TABLE IF NOT EXISTS day_overrides (
    -- overrides v2: a half day (HD) can be marked by hand too
    id       INTEGER PRIMARY KEY,
    store    TEXT NOT NULL,
    user_id  TEXT NOT NULL,
    day      TEXT NOT NULL,
    code     TEXT NOT NULL CHECK (code IN ('P','LT','A','WO','HD')),
    note     TEXT NOT NULL,
    set_by   INTEGER REFERENCES users(id),
    set_at   TEXT NOT NULL,
    UNIQUE (store, user_id, day)
);

-- leaves already taken in a leave year before the website tracked them
-- (the hand tally), per person
CREATE TABLE IF NOT EXISTS leave_tally (
    store      TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    year_start TEXT NOT NULL,          -- first day of the leave year, e.g. 2026-06-01
    used       INTEGER NOT NULL,
    set_by     INTEGER REFERENCES users(id),
    set_at     TEXT NOT NULL,
    PRIMARY KEY (store, user_id, year_start)
);

-- Titan stock health: the latest report of each kind for each Titan store
-- (store = nirala / mall / fastrack, kind = stock / buffer / sales), as JSON
CREATE TABLE IF NOT EXISTS stock_reports (
    store TEXT NOT NULL,
    kind  TEXT NOT NULL,
    doc   TEXT NOT NULL,
    PRIMARY KEY (store, kind)
);

-- Titan stock health: incentive schemes, the email-import log and key
CREATE TABLE IF NOT EXISTS stock_kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Watch orders: a Titan proposal with the manager's picks, the app's own pick, the owner's
-- decision and what has arrived since (all in doc, as JSON). status = pending / returned /
-- approved / in_transit / received / closed / cancelled
CREATE TABLE IF NOT EXISTS stock_orders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    store      TEXT NOT NULL,
    status     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by INTEGER,
    doc        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stock_orders ON stock_orders(store, status);
-- monthly salary per person, from a month on (salary.py); seen by the Owner and admins only
CREATE TABLE IF NOT EXISTS staff_salaries (
    store      TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    from_month TEXT NOT NULL,
    amount     REAL NOT NULL,
    set_by     INTEGER,
    set_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    PRIMARY KEY (store, user_id, from_month)
);
-- payroll (payroll.py): each person's pay settings, one-off items, loans, and frozen paid months
CREATE TABLE IF NOT EXISTS staff_pay (
    store           TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    joined_on       TEXT,
    pt_override     REAL,
    deposit_monthly REAL NOT NULL DEFAULT 0,
    deposit_from    TEXT,
    deposit_target  REAL NOT NULL DEFAULT 0,
    deposit_opening REAL NOT NULL DEFAULT 0,
    pay_mode        TEXT NOT NULL DEFAULT 'cash',
    bank_name       TEXT NOT NULL DEFAULT '',
    bank_holder     TEXT NOT NULL DEFAULT '',
    bank_account    TEXT NOT NULL DEFAULT '',
    bank_ifsc       TEXT NOT NULL DEFAULT '',
    notice_given_on TEXT,
    notice_served   INTEGER,
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    PRIMARY KEY (store, user_id)
);
CREATE TABLE IF NOT EXISTS pay_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    store      TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    month      TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('advance', 'addition', 'deduction')),
    amount     REAL NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    created_by INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_pay_items ON pay_items(store, month);
CREATE TABLE IF NOT EXISTS pay_loans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    store       TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    amount      REAL NOT NULL,
    instalment  REAL NOT NULL,
    start_month TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    created_by  INTEGER,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE TABLE IF NOT EXISTS payroll_months (
    store   TEXT NOT NULL,
    month   TEXT NOT NULL,
    doc     TEXT NOT NULL,
    paid_by INTEGER,
    paid_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    PRIMARY KEY (store, month)
);
-- which person a CRO name in the sales report is, for incentives in payroll
CREATE TABLE IF NOT EXISTS cro_links (
    store    TEXT NOT NULL,
    cro_name TEXT NOT NULL,
    user_id  TEXT NOT NULL,
    PRIMARY KEY (store, cro_name)
);
-- a picture of each watch design, taken by staff (files in watch_photos/, stock/transfers.py)
CREATE TABLE IF NOT EXISTS stock_photos (
    key     TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    by_user INTEGER,
    at      TEXT NOT NULL,
    source  TEXT                         -- 'staff' or 'titan'
);

-- what each store held on each closing stock report date: {design key: pieces} (stock/history.py)
CREATE TABLE IF NOT EXISTS stock_snapshots (
    store TEXT NOT NULL,
    day   TEXT NOT NULL,
    doc   TEXT NOT NULL,
    PRIMARY KEY (store, day)
);

CREATE INDEX IF NOT EXISTS idx_punches_day ON punches(store, day, user_id);
CREATE INDEX IF NOT EXISTS idx_leaves_emp  ON leaves(store, user_id, start_date);
CREATE INDEX IF NOT EXISTS idx_leaves_stat ON leaves(status);
CREATE INDEX IF NOT EXISTS idx_wo_emp      ON weekly_offs(store, user_id, effective_from);
CREATE INDEX IF NOT EXISTS idx_audit_at    ON audit_log(at);
"""

# Settings that apply to every store, with their defaults.
SETTING_DEFAULTS = {
    "comp_min_hours": "4",
    "comp_window_days": "30",
    "comp_from": "",          # empty = comp-offs are not earned yet
}


def connect(path):
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        migrate(conn)
        conn.commit()
        try:
            rebuild_users_for_admin(conn)
        except Exception as e:  # noqa: BLE001 - rolled back; never stop the site starting
            print(f"Could not add the Admin role to the accounts table (nothing changed): {e}")
        try:
            rebuild_overrides_for_half_days(conn)
        except Exception as e:  # noqa: BLE001 - rolled back; never stop the site starting
            print(f"Could not allow half days in hand corrections (nothing changed): {e}")
    finally:
        conn.close()


def rebuild_users_for_admin(conn):
    """The users table of the first release only allowed owner/manager/cro.
    SQLite can't change a CHECK in place, so the table is rebuilt once with
    the Admin role allowed - same rows, same ids, so every reference to an
    account (leaves, approvals, activity) stays as it was. Foreign keys are
    switched off for the swap so nothing cascades, and the write lock keeps
    the other server process out until it's done."""
    def current_sql():
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
        return row["sql"] if row else ""
    if "users v3" in current_sql():
        return False
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        if "users v3" in current_sql():         # the other process just did it
            conn.rollback()
            return False
        ddl = USERS_DDL.replace("IF NOT EXISTS users", "users_new")
        conn.execute(ddl)
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)")]
        new_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users_new)")}
        keep = ", ".join(c for c in cols if c in new_cols)
        conn.execute(f"INSERT INTO users_new ({keep}) SELECT {keep} FROM users")
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE users_new RENAME TO users")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"foreign key problems after rebuilding users: {bad[:5]}")
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def rebuild_overrides_for_half_days(conn):
    """Hand corrections first allowed only P/LT/A/WO. SQLite can't change a
    CHECK in place, so the table is rebuilt once to allow HD (half day) -
    same rows, same ids - under the write lock, like the users table."""
    def current_sql():
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='day_overrides'").fetchone()
        return row["sql"] if row else ""
    if "overrides v2" in current_sql():
        return False
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        if "overrides v2" in current_sql():      # the other process just did it
            conn.rollback()
            return False
        start = SCHEMA.index("CREATE TABLE IF NOT EXISTS day_overrides")
        ddl = SCHEMA[start:SCHEMA.index(");", start) + 2].replace("IF NOT EXISTS day_overrides", "day_overrides_new")
        conn.execute(ddl)
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(day_overrides)")]
        new_cols = {r["name"] for r in conn.execute("PRAGMA table_info(day_overrides_new)")}
        keep = ", ".join(c for c in cols if c in new_cols)
        conn.execute(f"INSERT INTO day_overrides_new ({keep}) SELECT {keep} FROM day_overrides")
        conn.execute("DROP TABLE day_overrides")
        conn.execute("ALTER TABLE day_overrides_new RENAME TO day_overrides")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"foreign key problems after rebuilding day_overrides: {bad[:5]}")
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


# Columns added after the first release: (table, column, definition).
ADDED_COLUMNS = [
    ("stock_photos", "source", "TEXT"),
    ("users", "must_change_password", "INTEGER NOT NULL DEFAULT 0"),
    # per-store policy (the school works differently from the stores)
    ("stores", "uses_weekly_offs", "INTEGER NOT NULL DEFAULT 1"),
    ("stores", "uses_comp_offs", "INTEGER NOT NULL DEFAULT 1"),
    ("stores", "leave_allowance", "INTEGER"),               # leaves per year; NULL = no allowance
    ("stores", "leave_year_start_month", "INTEGER NOT NULL DEFAULT 6"),
    ("stores", "leave_count_from", "TEXT"),                 # absences count as leave from this day
    ("stores", "tally_as_of", "TEXT"),                      # the hand tally covers up to this day
    # someone on a device who isn't staff (the Owner enrolled as an admin):
    # left out of every calendar, count and account creation
    ("employees", "hidden", "INTEGER NOT NULL DEFAULT 0"),
    # a name typed in on the website (the office device has no names):
    # the device sync never overwrites it
    ("employees", "name_locked", "INTEGER NOT NULL DEFAULT 0"),
    # half days: a day with fewer hours than this counts as a half day, from half_day_from on
    ("stores", "half_day_hours", "REAL"),
    ("stores", "half_day_from", "TEXT"),
    # half-day leave: 'first' or 'second' half of a single day; NULL = whole days
    ("leaves", "half", "TEXT"),
    # the name the device itself last sent, shown beside a name typed on the website
    ("employees", "device_name", "TEXT NOT NULL DEFAULT ''"),
    # last working day: off the calendars from the month after (payroll's leaving form)
    ("employees", "left_on", "TEXT"),
    # which shop they work in, where several share one device (see teams.py)
    ("employees", "team", "TEXT NOT NULL DEFAULT ''"),
]


def migrate(conn):
    """Add any newer columns to an existing database. Both server processes
    run this at startup, so losing the race to the other one is fine."""
    for table, column, definition in ADDED_COLUMNS:
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column in have:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e):
                raise
            continue
        if (table, column) == ("employees", "name_locked"):
            # "NN-12" is the reader's placeholder for "no name on the device"
            conn.execute("UPDATE employees SET name='' WHERE name GLOB 'NN-[0-9]*'")
        if (table, column) == ("employees", "hidden"):
            # One time, when hiding arrives: the Owner is enrolled on every
            # device as its admin under the name Ayush, and asked for those
            # entries to be left out of the calendars.
            n = conn.execute("UPDATE employees SET hidden=1 "
                             "WHERE lower(trim(name))='ayush'").rowcount
            if n:
                audit(conn, None, "person.hide", "Ayush (every store)",
                      {"count": n, "why": "the Owner's admin enrolment on the devices"})


def get_db():
    """One connection per request, closed when the request ends."""
    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit(conn, actor, action, target="", details=None, ip=""):
    conn.execute(
        "INSERT INTO audit_log (at, actor, action, target, details, ip) VALUES (?,?,?,?,?,?)",
        (utc_now_iso(), actor, action, target,
         json.dumps(details, ensure_ascii=False) if details else "", ip or ""))


def get_setting(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else SETTING_DEFAULTS[key]


def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def default_db_path():
    return os.environ.get("DB_PATH") or str(Path(__file__).parent / "instance" / "attendance.db")
