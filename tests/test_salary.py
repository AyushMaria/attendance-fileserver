"""Salaries on the month view: a day's pay cut for each A, half for HD/HLA; Owner and admins only."""

from datetime import date, datetime

import salary


def test_pay_cuts_absences_not_approved_leave():
    first = date(2026, 11, 1)                       # 30 days: a day is 500 on a 15,000 salary
    t = {"A": 2, "HD": 1, "HLA": 1, "L": 3, "A*": 1, "HL": 1, "LT": 4}
    p = salary.pay(15000, first, t)
    assert p["cut_days"] == 3 and p["per_day"] == 500 and p["cut"] == 1500 and p["pay"] == 13500
    assert salary.pay(None, first, t) is None


def test_salary_from_a_month_on(app, conn):
    salary.set_salary(conn, "mall", "101", "2026-10", 12000, 1)
    salary.set_salary(conn, "mall", "101", "2026-12", 14000, 1)
    assert salary.salaries_for(conn, "mall", date(2026, 9, 1)) == {}
    assert salary.salaries_for(conn, "mall", date(2026, 11, 1)) == {"101": 12000}
    assert salary.salaries_for(conn, "mall", date(2027, 1, 1)) == {"101": 14000}


def test_month_view_shows_pay_to_owner_and_admin_only(app, make, as_user, now):
    make.store("mall", start="10:00", grace=10, close="21:00")
    owner = make.user("boss", "owner")
    admin = make.user("viewer", "admin")
    mgr = make.user("mgr", "manager", "mall")
    make.emp("mall", 101, "Aditi")
    make.emp("mall", 102, "Rahul")
    make.punch("mall", 101, "2026-11-02 10:00:00")
    for d in range(1, 6):                           # the store is open (someone punches) every day
        make.punch("mall", 102, f"2026-11-0{d} 10:00:00")
    now.set(datetime(2026, 11, 5, 22, 0))
    o = as_user(owner)
    r = o.post("/stores/mall/salaries", data={"month": "2026-11", "sal_101": "15,000"})
    assert r.status_code == 302
    body = o.get("/calendar/mall/2026-11").data.decode()
    assert ">Salary</th>" in body and "₹15,000" in body
    # 1-5 Nov: present on the 2nd, absent the other four days -> 4 x 500 cut
    # ... and ₹200 professional tax: net 12,800
    assert "₹12,800" in body and "−₹2,000" in body
    assert "₹12,800" in as_user(admin).get("/calendar/mall/2026-11").data.decode()
    m = as_user(mgr).get("/calendar/mall/2026-11").data.decode()
    assert ">Salary</th>" not in m and "15,000" not in m
    assert as_user(mgr).get("/stores/mall/salaries").status_code in (302, 403, 404)
    assert "salary to ₹15,000 from Nov 2026" in o.get("/audit").data.decode()
