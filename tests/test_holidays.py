"""Holidays: whole-store days off that never count as absence, leave or a pay cut."""

from datetime import date, timedelta

import payroll
from attendance import summarize
from tests.test_school import code, data, present_except, school, tally  # noqa: F401  (school is a fixture)

GONE = {f"2026-10-0{n}" for n in (1, 2, 3, 5, 6)}


def add(c, name="Navratri break", frm="2026-10-01", to="2026-10-06"):
    return c.post("/stores/school/holidays", data={"name": name, "from": frm, "to": to})


def test_holiday_is_not_absence_leave_or_a_cut(school, make, conn, now, as_user):
    present_except(make, 1, GONE)
    tally(conn, 1, 5)
    conn.execute("INSERT INTO staff_salaries (store, user_id, amount, from_month, set_by, set_at) "
                 "VALUES ('school','1',31000,'2026-09',1,'x')")
    conn.commit()
    before = data(conn, now)
    assert before.allowance("1").used == 7 and code(before, 1, "2026-10-06") == "A"
    assert payroll.compute(conn, "school", "2026-10")["rows"]["1"]["cut_days"] == 3

    assert add(as_user(1)).status_code == 302
    sd = data(conn, now)
    assert {code(sd, 1, f"2026-10-0{n}") for n in range(1, 7)} == {"H"}     # the Sunday too
    assert sd.allowance("1").used == 5
    assert payroll.compute(conn, "school", "2026-10")["rows"]["1"]["cut_days"] == 0
    assert summarize(sd.row("1"))["unapproved"] == 0


def test_whoever_comes_in_is_present_and_never_late_or_half_day(school, make, conn, now, as_user):
    conn.execute("UPDATE stores SET half_day_hours=5, half_day_from='2026-09-01' WHERE store='school'")
    make.punch("school", 1, "2026-10-02 11:30:00")
    make.punch("school", 1, "2026-10-02 12:30:00")
    add(as_user(1))
    c = data(conn, now).cell("1", date(2026, 10, 2))
    assert c.code == "P" and "Navratri break" in c.note


def test_approved_leave_over_a_holiday_uses_no_leave(school, make, conn, now, as_user):
    present_except(make, 1, GONE)
    make.leave("school", 1, "2026-10-01", "2026-10-06")
    assert data(conn, now).allowance("1").used == 5
    add(as_user(1), to="2026-10-05")
    sd = data(conn, now)
    assert sd.allowance("1").used == 1 and code(sd, 1, "2026-10-06") == "L"
    days, _ = sd.leave_preview("1", date(2026, 10, 1), date(2026, 10, 6))
    assert days == [date(2026, 10, 6)]


def test_correction_by_hand_still_wins(school, make, conn, now, as_user):
    c = as_user(1)
    add(c)
    c.post("/mark", data={"person": "school:1", "day": "2026-10-02", "code": "A", "note": "was on duty"})
    assert code(data(conn, now), 1, "2026-10-02") == "A"


def test_shown_ahead_everywhere_and_removable(school, make, conn, now, as_user):
    c = as_user(1)
    add(c, "Diwali vacation", "2026-11-05", "2026-11-20")
    assert code(data(conn, now, last="2026-11-30"), 1, "2026-11-10") == "H"
    assert "Diwali vacation" in c.get("/calendar/school/2026-11").text
    assert "Diwali vacation" not in c.get("/calendar/school/2026-12").text
    add(c, "Gandhi Jayanti", "2026-10-07", "")
    assert "Holiday today:" in c.get("/").text and "Gandhi Jayanti" in c.get("/day/school/2026-10-07").text
    assert "added the holiday Diwali vacation" in c.get("/audit").text
    hid = conn.execute("SELECT id FROM holidays WHERE name='Diwali vacation'").fetchone()[0]
    assert c.post(f"/holidays/{hid}/remove").status_code == 302
    assert code(data(conn, now, last="2026-11-30"), 1, "2026-11-10") is None


def test_bad_entries_are_refused(school, conn, as_user):
    c = as_user(1)
    add(c)
    for args in (("", "2026-12-01", ""), ("X", "", ""), ("X", "2026-12-05", "2026-12-01"),
                 ("X", "2026-12-01", "2027-12-10"), ("Overlap", "2026-10-06", "2026-10-09")):
        assert add(c, *args).status_code == 400
    assert conn.execute("SELECT COUNT(*) FROM holidays").fetchone()[0] == 1


def test_only_the_owner_and_only_that_store(school, make, conn, now, as_user):
    make.store("mall")
    make.emp("mall", 1)
    mgr = make.user("mgr", "manager", "school", 2, covers=["school"])
    assert add(as_user(mgr)).status_code in (403, 404)
    add(as_user(1))
    from attendance import StoreData
    assert StoreData(conn, "mall", date(2026, 10, 1), date(2026, 10, 7), now.value).holidays == {}


def test_a_paid_month_is_left_alone_and_said_so(school, make, conn, as_user):
    conn.execute("INSERT INTO payroll_months (store, month, doc, paid_at, paid_by) VALUES ('school','2026-10','{}','x',1)")
    conn.commit()
    c = as_user(1)
    add(c)
    assert "October 2026 is already marked paid" in c.get("/stores/school/holidays").text
