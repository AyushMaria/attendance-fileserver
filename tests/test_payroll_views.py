"""Payroll pages: who sees them, the person page forms, mark paid / reopen, downloads, payslips."""

import io
from datetime import datetime

import openpyxl

from tests.test_payroll import setup


def owner_and_month(make, conn, now, **kw):
    setup(make, conn, now, **kw)
    return make.user("boss", "owner")


def test_who_can_see_payroll(app, conn, make, as_user, now):
    owner = owner_and_month(make, conn, now, absent=(3,))
    admin = make.user("viewer", "admin")
    mgr = make.user("mgr", "manager", "mall", 500)
    body = as_user(owner).get("/payroll/mall/2026-11").data.decode()
    assert "Aditi" in body and "Mark November as paid" in body
    # 15000 - 500 absence - 200 tax
    assert "₹14,300" in body
    a = as_user(admin).get("/payroll/mall/2026-11")
    assert a.status_code == 200 and "Mark November as paid" not in a.data.decode()
    assert as_user(admin).post("/payroll/mall/2026-11/paid").status_code in (302, 403, 404)
    assert conn.execute("SELECT COUNT(*) FROM payroll_months").fetchone()[0] == 0
    assert as_user(mgr).get("/payroll/mall/2026-11").status_code == 404
    assert as_user(mgr).get("/payroll/mall/person/101").status_code == 404
    assert as_user(admin).get("/payroll/mall/2026-11/bank.xlsx").status_code in (302, 403, 404)


def test_person_forms_flow_into_payroll(app, conn, make, as_user, now):
    owner = owner_and_month(make, conn, now)
    o = as_user(owner)
    r = o.post("/payroll/mall/person/101", data={"what": "item", "kind": "advance", "month": "2026-11",
                                                  "amount": "2,000", "reason": "Diwali"})
    assert r.status_code == 302
    o.post("/payroll/mall/person/101", data={"what": "item", "kind": "addition", "month": "2026-11", "amount": "500"})
    o.post("/payroll/mall/person/101", data={"what": "deposit", "deposit_monthly": "1000", "deposit_from": "2026-11"})
    sp = conn.execute("SELECT * FROM staff_pay WHERE user_id='101'").fetchone()
    assert sp["deposit_target"] == 15000          # salary in the starting month
    o.post("/payroll/mall/person/101", data={"what": "loan", "amount": "3000", "instalment": "1000", "start_month": "2026-11"})
    # bad IFSC is refused, nothing saved
    o.post("/payroll/mall/person/101", data={"what": "settings", "pay_mode": "bank", "bank_account": "12345678",
                                             "bank_ifsc": "BAD"})
    assert not conn.execute("SELECT bank_ifsc FROM staff_pay WHERE user_id='101'").fetchone()[0]
    o.post("/payroll/mall/person/101", data={"what": "settings", "pay_mode": "bank", "bank_account": "1234 5678",
                                             "bank_ifsc": "hdfc0001234", "bank_holder": "Aditi K"})
    body = o.get("/payroll/mall/2026-11").data.decode()
    # 15000 + 500 - 200 tax - 1000 deposit - 1000 loan - 2000 advance = 11,300
    assert "₹11,300" in body
    page = o.get("/payroll/mall/person/101").data.decode()
    assert "Diwali" in page and "HDFC0001234" in page

    # mark paid, then the month's items can't change
    r = o.post("/payroll/mall/2026-11/paid", data={"mode_101": "bank", "date_101": "2026-12-01", "ref_101": "UTR1"})
    assert r.status_code == 302
    doc = o.get("/payroll/mall/2026-11").data.decode()
    assert "Marked paid" in doc and "UTR1" in doc
    o.post("/payroll/mall/person/101", data={"what": "item", "kind": "deduction", "month": "2026-11", "amount": "100"})
    assert conn.execute("SELECT COUNT(*) FROM pay_items WHERE kind='deduction'").fetchone()[0] == 0
    page = o.get("/payroll/mall/person/101").data.decode()
    assert "₹1,000" in page and "₹2,000 left" in page        # deposit held, loan balance

    bank = o.get("/payroll/mall/2026-11/bank.xlsx")
    ws = openpyxl.load_workbook(io.BytesIO(bank.data)).active
    rows = list(ws.values)
    assert rows[1][:3] == ("Aditi K", "12345678", "HDFC0001234") and rows[1][4] == 11300
    sheet = openpyxl.load_workbook(io.BytesIO(o.get("/payroll/mall/2026-11/sheet.xlsx").data)).active
    assert any(r[1] == "Aditi" for r in sheet.values)

    # reopen
    o.post("/payroll/mall/2026-11/reopen")
    assert conn.execute("SELECT COUNT(*) FROM payroll_months").fetchone()[0] == 0
    actions = {r[0] for r in conn.execute("SELECT action FROM audit_log")}
    assert {"payroll.advance", "payroll.paid", "payroll.reopen", "payroll.loan"} <= actions


def test_leaving_form_and_payslips(app, conn, make, as_user, now):
    owner = owner_and_month(make, conn, now)
    staff = make.user("aditi", "cro", "mall", 101)
    o = as_user(owner)
    o.post("/payroll/mall/person/101", data={"what": "leaving", "notice_given_on": "2026-10-20",
                                             "left_on": "2026-11-19", "served": "yes"})
    assert conn.execute("SELECT left_on FROM employees WHERE user_id='101'").fetchone()[0] == "2026-11-19"
    body = o.get("/payroll/mall/2026-11").data.decode()
    assert "notice served" in body
    # 19 of 30 days: 9,500 - 200 tax
    assert "₹9,300" in body

    s = as_user(staff)
    assert "No payslips yet" in s.get("/payslips").data.decode()
    o.post("/payroll/mall/2026-11/paid", data={"mode_101": "cash"})
    slip = s.get("/payslips").data.decode()
    assert "2026-11" in slip and "₹9,300" in slip and "Professional tax" in slip
    assert "Rahul" not in slip
    # leavers are off December's calendar
    now.set(datetime(2026, 12, 10, 12, 0))
    cal = o.get("/calendar/mall/2026-12").data.decode()
    assert "Aditi" not in cal


def test_incentive_links_add_to_pay(app, conn, make, as_user, now, monkeypatch):
    owner = owner_and_month(make, conn, now)
    import views.payroll as vp
    monkeypatch.setattr(vp, "incentives_for", lambda c, s, m: {"101": [("Incentive: Raga", 750.0)]})
    body = as_user(owner).get("/payroll/mall/2026-11").data.decode()
    assert "Incentive: Raga" in body and "₹15,550" in body


def test_payroll_index_and_nav(app, conn, make, as_user, now):
    owner = owner_and_month(make, conn, now)
    staff = make.user("aditi", "cro", "mall", 101)
    o = as_user(owner)
    body = o.get("/payroll").data.decode()
    assert "2026-11" in body and "Not paid" in body
    assert ">Payroll<" in body
    s = as_user(staff).get("/", follow_redirects=True).data.decode()
    assert "Payslips" in s and ">Payroll<" not in s
    assert as_user(staff).get("/payroll").status_code == 404
