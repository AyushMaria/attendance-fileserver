"""Payroll: part months, absence, professional tax, deposit, advances, loans, the floor, paid months
and the final settlement for leavers."""

from datetime import datetime

import payroll
import salary


def setup(make, conn, now, month="2026-11", absent=(), salaries=None, days=30, open_by=None):
    """Store open every day of the month (person 900 punches); 101 present except `absent` days."""
    make.store("mall", start="10:00", grace=10, close="21:00")
    make.emp("mall", 900, "Opener")
    for uid, name in ((101, "Aditi"), (102, "Rahul")):
        make.emp("mall", uid, name)
    y, m = int(month[:4]), int(month[5:])
    for d in range(1, days + 1):
        make.punch("mall", 900, f"{month}-{d:02d} 10:00:00")
        if d not in absent:
            make.punch("mall", 101, f"{month}-{d:02d} 10:00:00")
            make.punch("mall", 101, f"{month}-{d:02d} 20:00:00")
        make.punch("mall", 102, f"{month}-{d:02d} 10:00:00")
        make.punch("mall", 102, f"{month}-{d:02d} 20:00:00")
    for uid, amt in (salaries or {"101": 15000, "102": 12000}).items():
        salary.set_salary(conn, "mall", uid, month, amt, 1)
    conn.commit()
    now.set(open_by or datetime(y + (m == 12), m % 12 + 1, 5, 12, 0))


def staff_pay(conn, uid, **kw):
    cols = ", ".join(["store", "user_id"] + list(kw))
    conn.execute(f"INSERT INTO staff_pay ({cols}) VALUES ({','.join('?' * (len(kw) + 2))})", ["mall", uid] + list(kw.values()))


def item(conn, uid, kind, amount, month="2026-11", reason=""):
    conn.execute("INSERT INTO pay_items (store, user_id, month, kind, amount, reason) VALUES ('mall',?,?,?,?,?)",
                 (uid, month, kind, amount, reason))


def test_absence_and_professional_tax(app, make, conn, now):
    setup(make, conn, now, absent=(3, 4))
    r = payroll.compute(conn, "mall", "2026-11")["rows"]["101"]
    # 15,000 / 30 = 500 a day; two absent days
    assert (r["base"], r["absence"], r["pt"], r["net"]) == (15000, 1000, 200, 13800)
    assert "900" not in payroll.compute(conn, "mall", "2026-11")["rows"]   # no salary set: left out


def test_february_professional_tax_and_override(app, make, conn, now):
    setup(make, conn, now, month="2027-02", days=28)
    rows = payroll.compute(conn, "mall", "2027-02")["rows"]
    assert rows["101"]["pt"] == 300
    staff_pay(conn, "102", pt_override=0)
    assert payroll.compute(conn, "mall", "2027-02")["rows"]["102"]["pt"] == 0


def test_part_month_for_a_joiner(app, make, conn, now):
    setup(make, conn, now)
    staff_pay(conn, "101", joined_on="2026-11-16")
    r = payroll.compute(conn, "mall", "2026-11")["rows"]["101"]
    assert (r["employed"], r["base"]) == (15, 7500)                                 # 16-30 Nov


def test_deposit_stops_at_the_target_and_counts_paid_months_only(app, make, conn, now):
    setup(make, conn, now, salaries={"101": 15000, "102": 12000})
    staff_pay(conn, "101", deposit_monthly=1000, deposit_from="2026-11", deposit_target=2500)
    assert payroll.compute(conn, "mall", "2026-11")["rows"]["101"]["deposit"] == 1000
    payroll.mark_paid(conn, "mall", "2026-11", {}, 1)
    salary.set_salary(conn, "mall", "101", "2026-12", 18000, 1)                      # a raise: target stays 2,500
    for m in ("2026-12", "2027-01"):
        r = payroll.compute(conn, "mall", m)["rows"]["101"]
        payroll.mark_paid(conn, "mall", m, {}, 1)
        assert r["deposit"] == (1000 if m == "2026-12" else 500)                   # 500 tops it up
    assert payroll.compute(conn, "mall", "2027-02")["rows"]["101"]["deposit"] == 0
    assert payroll.deposit_status(conn, "mall", "101") == {"held": 2500, "target": 2500, "left": 0, "carry": 0}


def test_advance_loan_and_the_floor(app, make, conn, now):
    setup(make, conn, now, absent=range(1, 26))                                      # 25 days absent
    staff_pay(conn, "101", deposit_monthly=1000, deposit_from="2026-11", deposit_target=15000)
    item(conn, "101", "advance", 3000)
    item(conn, "101", "deduction", 500, reason="Cash shortage")
    conn.execute("INSERT INTO pay_loans (store, user_id, amount, instalment, start_month) VALUES ('mall','101',5000,2000,'2026-11')")
    r = payroll.compute(conn, "mall", "2026-11")["rows"]["101"]
    # earned 15,000 - 12,500 = 2,500: tax 200, deposit 1,000, loan 1,300 of 2,000, nothing left for the rest
    assert (r["pt"], r["deposit"], r["loan"], r["advance"], r["deducted"], r["net"]) == (200, 1000, 1300, 0, 0, 0)
    assert r["carry_out"] == 3500                                                   # advance + deduction carry
    payroll.mark_paid(conn, "mall", "2026-11", {}, 1)
    r2 = payroll.compute(conn, "mall", "2026-12")["rows"]["101"]
    assert r2["carry_in"] == 3500 and r2["advance"] == 3500 and r2["loan"] == 2000
    assert payroll.loan_status(conn, "mall", "101")[0][2] == 3700                   # 5,000 - 1,300 repaid


def test_paid_month_is_frozen_and_reopens_in_order(app, make, conn, now):
    setup(make, conn, now, absent=(3,))
    payroll.mark_paid(conn, "mall", "2026-11", {"101": {"mode": "bank", "date": "2026-12-03", "ref": "UTR1"}}, 1)
    conn.execute("DELETE FROM punches WHERE user_id='101'")                         # attendance changes later
    doc = payroll.month_payroll(conn, "mall", "2026-11")
    assert doc["frozen"] and doc["rows"]["101"]["absence"] == 500 and doc["rows"]["101"]["paid_mode"] == "bank"
    salary.set_salary(conn, "mall", "101", "2026-12", 15000, 1)
    payroll.mark_paid(conn, "mall", "2026-12", {}, 1)
    assert payroll.reopen(conn, "mall", "2026-11").startswith("2026-12 is marked paid")
    assert payroll.reopen(conn, "mall", "2026-12") is None


def test_leaving_with_and_without_notice(app, make, conn, now):
    setup(make, conn, now, absent=(20,))
    staff_pay(conn, "101", deposit_monthly=1000, deposit_from="2026-10", deposit_target=15000, deposit_opening=4000,
              notice_given_on="2026-10-21", notice_served=1)
    conn.execute("UPDATE employees SET left_on='2026-11-20' WHERE user_id='101'")
    item(conn, "101", "advance", 1500)
    r = payroll.compute(conn, "mall", "2026-11")["rows"]["101"]
    # 1-20 Nov: 10,000 base, one absent day (500), tax 200, deposit 4,000 back, advance 1,500 owed
    assert r["final"] and (r["base"], r["absence"], r["deposit_refund"], r["owed"], r["net"]) == (10000, 500, 4000, 1500, 11800)
    conn.execute("UPDATE staff_pay SET notice_served=0 WHERE user_id='101'")
    r = payroll.compute(conn, "mall", "2026-11")["rows"]["101"]
    assert r["net"] == 0 and r["forfeited_deposit"] == 4000 and r["owed"] == 1500
    assert payroll.notice_ends("2026-10-21").isoformat() == "2026-11-20"
    salary.set_salary(conn, "mall", "101", "2026-12", 15000, 1)
    assert "101" not in payroll.compute(conn, "mall", "2026-12")["rows"]      # gone after leaving


def test_leavers_drop_off_later_calendars(app, make, as_user, conn, now):
    setup(make, conn, now)
    owner = make.user("boss", "owner")
    conn.execute("UPDATE employees SET left_on='2026-11-20' WHERE user_id='101'")
    conn.commit()
    assert "Aditi" in as_user(owner).get("/calendar/mall/2026-11").data.decode()
    assert "Aditi" not in as_user(owner).get("/calendar/mall/2026-12").data.decode()
