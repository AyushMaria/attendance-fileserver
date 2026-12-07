"""Half days (too few hours worked) and half-day leave (first or second half)."""

from datetime import date, datetime

import pytest

from attendance import StoreData, allocate_comp_offs, summarize


@pytest.fixture
def world(make, conn):
    make.store("mall")
    make.store("school")
    conn.execute("UPDATE stores SET half_day_hours=4.5, half_day_from='2026-10-01' WHERE store='mall'")
    conn.commit()
    for uid in (101, 102, 103, 104):
        make.weekly_off("mall", uid, "6") if False else None
    w = {"owner": make.user("owner", "owner"),
         "mgr": make.user("imran", "manager", "mall", 3, covers=("mall",)),
         "cro": make.user("saif", "cro", "mall", 101),
         "teacher": make.user("tina", "cro", "school", 7)}
    make.weekly_off("mall", 101, "6")          # Sunday off
    return w


def cell(conn, now, day, uid="101", store="mall"):
    d = date.fromisoformat(day)
    return StoreData(conn, store, d, d, now.value).cell(uid, d)


def punch_day(make, day, *times, uid=101, store="mall"):
    make.punch(store, 999, f"{day} 09:00:00")      # someone else, so the store counts as open
    for t in times:
        make.punch(store, uid, f"{day} {t}:00")


def test_too_few_hours_is_a_half_day(world, make, conn, now):
    punch_day(make, "2026-10-05", "09:00", "12:30")        # 3.5 h
    punch_day(make, "2026-10-06", "09:00", "18:00")        # a full day
    punch_day(make, "2026-10-02", "09:00", "09:02")        # double tap only: one check-in, no hours known
    c = cell(conn, now, "2026-10-05")
    assert c.code == "HD" and "3.5 h, under 4.5 h" in c.note
    assert cell(conn, now, "2026-10-06").code == "P"
    assert cell(conn, now, "2026-10-02").code == "P"     # a missed check-out isn't guessed at


def test_half_days_count_from_the_date_set_and_not_on_weekly_offs(world, make, conn, now):
    punch_day(make, "2026-09-29", "09:00", "11:00")        # before half days were switched on
    punch_day(make, "2026-10-04", "09:00", "11:00")        # Sunday, the weekly off
    assert cell(conn, now, "2026-09-29").code == "P"
    assert cell(conn, now, "2026-10-04").code == "P"


def test_today_waits_for_closing(world, make, conn, now):
    punch_day(make, "2026-10-07", "09:00", "11:00")
    now.set(datetime(2026, 10, 7, 12, 0))
    assert cell(conn, now, "2026-10-07").code in ("P", "LT")
    now.set(datetime(2026, 10, 7, 22, 30))
    assert cell(conn, now, "2026-10-07").code == "HD"


def test_school_has_no_half_days(world, make, conn, now):
    punch_day(make, "2026-10-05", "09:00", "10:00", uid=7, store="school")
    assert cell(conn, now, "2026-10-05", uid="7", store="school").code == "P"


def test_half_day_leave(world, make, conn, now):
    make.leave("mall", 101, "2026-10-05", "2026-10-05", half="second", comment="doctor")
    make.leave("mall", 101, "2026-10-06", "2026-10-06", half="first")
    punch_day(make, "2026-10-05", "09:00", "13:00")        # worked the first half
    punch_day(make, "2026-10-06")                          # didn't come at all
    hl, hla = cell(conn, now, "2026-10-05"), cell(conn, now, "2026-10-06")
    assert hl.code == "HL" and hl.note == "second half off: doctor"
    assert hla.code == "HLA" and hla.note == "first half off"
    t = summarize([hl, hla])
    assert t["present"] == 0.5 and t["L"] == 1 and t["unapproved"] == 0.5


def test_totals(world, make, conn, now):
    punch_day(make, "2026-10-05", "09:00", "11:00")
    punch_day(make, "2026-10-06", "09:00", "18:00")
    d1, d2 = date(2026, 10, 5), date(2026, 10, 6)
    row = StoreData(conn, "mall", d1, d2, now.value).row("101")
    t = summarize(row)
    assert t["present"] == 1.5 and t["unapproved"] == 0.5 and t["HD"] == 1


def test_a_comp_off_covers_two_half_days(world, make, conn, now):
    make.setting("comp_from", "2026-09-01")
    punch_day(make, "2026-10-04", "09:00", "18:00")        # worked the Sunday off: one comp-off
    make.leave("mall", 101, "2026-10-05", "2026-10-05", half="first")
    make.leave("mall", 101, "2026-10-06", "2026-10-06", half="second")
    punch_day(make, "2026-10-05", "13:00", "18:00")
    punch_day(make, "2026-10-06", "09:00", "13:00")
    a, b = cell(conn, now, "2026-10-05"), cell(conn, now, "2026-10-06")
    assert a.code == "HL" and a.half_co and "half covered by the comp-off for" in a.comp_note
    assert b.half_co
    t = summarize([a, b])
    assert t["CO"] == 1 and t["L"] == 0 and t["present"] == 1
    data = StoreData(conn, "mall", date(2026, 10, 1), date(2026, 10, 7), now.value)
    [credit] = data.credits("101")
    assert credit.status == "used" and credit.left == 0


def test_half_a_comp_off_left(world, make, conn, now):
    make.setting("comp_from", "2026-09-01")
    punch_day(make, "2026-10-04", "09:00", "18:00")
    make.leave("mall", 101, "2026-10-05", "2026-10-05", half="first")
    punch_day(make, "2026-10-05", "13:00", "18:00")
    data = StoreData(conn, "mall", date(2026, 10, 1), date(2026, 10, 7), now.value)
    [credit] = data.credits("101")
    assert credit.status == "available" and credit.left == 0.5


def test_allocation_halves():
    d = date.fromisoformat
    # one credit: two halves fit, a whole day after them doesn't
    used = allocate_comp_offs({d("2026-10-04")}, {d("2026-10-05"), d("2026-10-06"), d("2026-10-07")}, 30,
                              {d("2026-10-05"): 0.5, d("2026-10-06"): 0.5})
    assert set(used) == {d("2026-10-05"), d("2026-10-06")}
    # a whole day first leaves nothing for the half
    used = allocate_comp_offs({d("2026-10-04")}, {d("2026-10-05"), d("2026-10-06")}, 30, {d("2026-10-06"): 0.5})
    assert set(used) == {d("2026-10-05")}


# ---- forms -----------------------------------------------------------------------

def test_staff_ask_for_half_day_leave(world, as_user, conn):
    c = as_user(world["cro"])
    page = c.get("/leave").data.decode()
    assert "Half day only" in page
    r = c.post("/leave", data={"from": "2026-10-09", "to": "2026-10-20", "reason": "bank", "half_day": "on",
                               "half": "second"})
    assert r.status_code == 302
    row = conn.execute("SELECT start_date, end_date, half, status FROM leaves").fetchone()
    assert tuple(row) == ("2026-10-09", "2026-10-09", "second", "pending")     # one date, whatever "to" said
    assert "half a day" in c.get("/leave").data.decode()
    assert "Half a day (second half)" in as_user(world["mgr"]).get("/approvals").data.decode()


def test_half_day_leave_needs_a_half_and_the_location(world, as_user, conn):
    c = as_user(world["cro"])
    r = c.post("/leave", data={"from": "2026-10-09", "reason": "x", "half_day": "on", "half": "middle"})
    assert "Choose the first or second half" in r.data.decode()
    t = as_user(world["teacher"])
    assert "Half day only" not in t.get("/leave").data.decode()
    r = t.post("/leave", data={"from": "2026-10-09", "reason": "x", "half_day": "on", "half": "first"})
    assert "used at this location" in r.data.decode()
    assert conn.execute("SELECT COUNT(*) FROM leaves").fetchone()[0] == 0


def test_preview(world, as_user):
    c = as_user(world["cro"])
    assert c.get("/leave/preview?from=2026-10-09&half=first").get_json()["text"] == "Half a day (first half)"
    assert c.get("/leave/preview?from=2026-10-11&half=first").get_json()["text"] == "Not a working day"   # Sunday


def test_manager_records_half_day_leave(world, as_user, conn):
    m = as_user(world["mgr"])
    assert "Half day only" in m.get("/approvals").data.decode()
    m.post("/approvals/record", data={"person": "mall:101", "from": "2026-10-05", "note": "phoned",
                                      "half_day": "on", "half": "first"})
    assert tuple(conn.execute("SELECT start_date, end_date, half, status FROM leaves").fetchone()) \
        == ("2026-10-05", "2026-10-05", "first", "approved")


def test_owner_sets_half_day_hours(world, as_user, conn):
    assert as_user(world["mgr"]).post("/stores/school/half-days", data={"half_day_hours": "4"}).status_code == 404
    o = as_user(world["owner"])
    assert "Half days: under 4.5 hours" in o.get("/stores").data.decode()
    o.post("/stores/school/half-days", data={"half_day_hours": "5", "half_day_from": "2026-11-01"})
    assert tuple(conn.execute("SELECT half_day_hours, half_day_from FROM stores WHERE store='school'").fetchone()) \
        == (5.0, "2026-11-01")
    o.post("/stores/school/half-days", data={"half_day_hours": "99"})
    assert conn.execute("SELECT half_day_hours FROM stores WHERE store='school'").fetchone()[0] == 5.0
    o.post("/stores/school/half-days", data={"half_day_hours": ""})                 # off
    assert tuple(conn.execute("SELECT half_day_hours, half_day_from FROM stores WHERE store='school'").fetchone()) \
        == (None, None)


def test_pages_show_half_days(world, make, as_user):
    punch_day(make, "2026-10-05", "09:00", "11:00")
    make.leave("mall", 101, "2026-10-06", "2026-10-06", half="first")
    o = as_user(world["owner"])
    month = o.get("/calendar/mall/2026-10").data.decode()
    assert "k-HD" in month and "k-HLA" in month and "half day (too few hours)" in month
    assert "k-HD" in o.get("/day/mall/2026-10-05").data.decode()
    person = o.get("/person/mall/101/2026-10").data.decode()
    assert "k-HD" in person and "first half" in person
    assert "half day (too few hours)" not in o.get("/calendar/school/2026-10").data.decode()


# ---- marking a half day by hand -------------------------------------------------------

def test_owner_marks_a_half_day(world, make, conn, now, as_user):
    punch_day(make, "2026-10-05", "09:00", "18:00")
    o = as_user(world["owner"])
    assert '<option value="HD">Half day</option>' in o.get("/calendar/mall/2026-10").data.decode()
    day = o.get("/day/mall/2026-10-05").data.decode()
    assert "Correct</summary>" in day                       # on people who punched, too
    r = o.post("/mark", data={"person": "mall:101", "day": "2026-10-05", "code": "HD", "note": "left at 1 for a wedding"})
    assert r.status_code == 302
    c = cell(conn, now, "2026-10-05")
    assert c.code == "HD" and c.manual and "wedding" in c.note
    assert summarize([c])["present"] == 0.5 and summarize([c])["unapproved"] == 0.5
    # works where half days are off too, e.g. the school
    o.post("/mark", data={"person": "school:7", "day": "2026-10-05", "code": "HD", "note": "x"})
    assert cell(conn, now, "2026-10-05", uid="7", store="school").code == "HD"


def test_managers_still_cant_correct(world, make, as_user, conn):
    punch_day(make, "2026-10-05", "09:00", "18:00")
    m = as_user(world["mgr"])
    assert "Correct</summary>" not in m.get("/day/mall/2026-10-05").data.decode()
    assert m.post("/mark", data={"person": "mall:101", "day": "2026-10-05", "code": "HD", "note": "x"}).status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM day_overrides").fetchone()[0] == 0


OLD_OVERRIDES = """
CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, display_name TEXT, password_hash TEXT, role TEXT,
    emp_store TEXT, emp_user_id TEXT, active INTEGER DEFAULT 1, session_version INTEGER DEFAULT 1,
    failed_logins INTEGER DEFAULT 0, locked_until TEXT, created_at TEXT, last_login_at TEXT, last_login_ip TEXT,
    password_changed_at TEXT);
INSERT INTO users (id, username, display_name, password_hash, role, created_at, password_changed_at)
    VALUES (1, 'ayush', 'Ayush', 'h', 'owner', 'x', 'x');
CREATE TABLE day_overrides (
    id       INTEGER PRIMARY KEY,
    store    TEXT NOT NULL,
    user_id  TEXT NOT NULL,
    day      TEXT NOT NULL,
    code     TEXT NOT NULL CHECK (code IN ('P','LT','A','WO')),
    note     TEXT NOT NULL,
    set_by   INTEGER REFERENCES users(id),
    set_at   TEXT NOT NULL,
    UNIQUE (store, user_id, day)
);
INSERT INTO day_overrides VALUES (5, 'mall', '101', '2026-10-05', 'P', 'forgot to punch', 1, 'x');
"""


def test_old_corrections_table_upgraded_keeping_rows(tmp_path):
    import sqlite3
    import db
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript(OLD_OVERRIDES)
    c.commit()
    c.close()
    db.init_db(str(path))
    db.init_db(str(path))                               # a second start does nothing
    conn = db.connect(str(path))
    assert [tuple(r) for r in conn.execute("SELECT id, store, user_id, day, code, note, set_by FROM day_overrides")] \
        == [(5, "mall", "101", "2026-10-05", "P", "forgot to punch", 1)]
    conn.execute("INSERT INTO day_overrides (store, user_id, day, code, note, set_by, set_at) "
                 "VALUES ('mall','101','2026-10-06','HD','x',1,'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO day_overrides (store, user_id, day, code, note, set_by, set_at) "
                     "VALUES ('mall','101','2026-10-07','ZZ','x',1,'x')")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
