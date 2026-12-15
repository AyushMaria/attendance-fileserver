"""Payroll pages: a store's month (mark paid, downloads), each person's pay record, and payslips.

The Owner edits; admins see the store's payroll and records read-only; staff see only their own
payslips, and only for months marked paid."""

import io
import re
from datetime import date, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, url_for

import auth
import clock
import db
import payroll
import salary
from views.common import require_store

bp = Blueprint("payroll", __name__)
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def ip():
    return auth.client_ip()


def _month(text):
    if not text or not MONTH.fullmatch(text):
        abort(404)
    return text


def _money(text, allow_blank=False, allow_zero=True):
    raw = (text or "").replace(",", "").replace("₹", "").strip()
    if raw == "":
        return None if allow_blank else 0.0
    try:
        v = round(float(raw), 2)
    except ValueError:
        raise ValueError("Not a valid amount.")
    if v < 0 or v > 10_000_000 or (v == 0 and not allow_zero):
        raise ValueError("Not a valid amount.")
    return v


def _can_view():
    if g.user["role"] not in ("owner", "admin"):
        abort(404)


def _owner():
    if g.user["role"] != "owner":
        abort(404)


def _paid(conn, store, month):
    return conn.execute("SELECT 1 FROM payroll_months WHERE store=? AND month=?", (store, month)).fetchone() is not None


def _person(conn, store, uid):
    p = conn.execute("SELECT * FROM employees WHERE store=? AND user_id=?", (store, uid)).fetchone()
    if not p:
        abort(404)
    return p


def incentives_for(conn, store, month):
    """{user_id: [(label, amount)]}: payouts of incentive schemes that ended in this month, for CROs
    linked to people at this store (cro_links)."""
    try:
        from stock import service as svc
        from stock.incentives import evaluate
    except Exception:  # noqa: BLE001
        return {}
    titan = svc.TITAN_FOR.get(store) or []
    if not titan:
        return {}
    links = {r["cro_name"].strip().upper(): r["user_id"] for r in
             conn.execute("SELECT cro_name, user_id FROM cro_links WHERE store=?", (store,))}
    if not links:
        return {}
    first, last = payroll.month_bounds(month)
    out = {}
    try:
        schemes, reports = svc.load_schemes(conn), svc.load_reports(conn)
    except Exception:  # noqa: BLE001
        return {}
    for sc in schemes:
        if not (first.isoformat() <= sc.get("end", "") <= last.isoformat()):
            continue
        res = evaluate(sc, reports, set(titan))
        for st in res["stores"]:
            for c in st["leaderboard"]:
                uid = links.get((c["cro"] or "").strip().upper())
                if uid and round(c["total"]):
                    out.setdefault(uid, []).append((f"Incentive: {sc['name']}", round(c["total"], 2)))
    return out


def cro_names(conn, store):
    """CRO names in this store's sales reports, for linking to people."""
    try:
        from stock import service as svc
        reports = svc.load_reports(conn)
    except Exception:  # noqa: BLE001
        return []
    names = set()
    for t in svc.TITAN_FOR.get(store) or []:
        for r in ((reports.get(t) or {}).get("sales") or {}).get("rows") or []:
            if (r.get("cro") or "").strip():
                names.add(r["cro"].strip())
    return sorted(names, key=str.upper)


# ---- the month ---------------------------------------------------------------------------------

@bp.get("/payroll")
@auth.login_required
def index():
    """Each store's payroll for this month and last, at a glance."""
    _can_view()
    conn = db.get_db()
    now = clock.now_local()
    this = now.strftime("%Y-%m")
    last = payroll.month_of(now.date().replace(day=1) - timedelta(days=1))
    stores = []
    for s in sorted(auth.stores_for(g.user)):
        row = conn.execute("SELECT * FROM stores WHERE store=?", (s,)).fetchone()
        if not row:
            continue
        months = []
        for m in (last, this):
            doc = payroll.month_payroll(conn, s, m, incentives=incentives_for(conn, s, m))
            months.append((m, doc))
        stores.append((row, months))
    return render_template("payroll_index.html", stores=stores, this_month=this)


@bp.get("/payroll/<store>")
@auth.login_required
def payroll_home(store):
    _can_view()
    require_store(store)
    m = request.args.get("m", "")
    if not MONTH.fullmatch(m):
        m = clock.now_local().strftime("%Y-%m")
    return redirect(url_for("payroll.month", store=store, month=m))


@bp.get("/payroll/<store>/<month>")
@auth.login_required
def month(store, month):
    _can_view()
    row = require_store(store)
    month = _month(month)
    conn = db.get_db()
    doc = payroll.month_payroll(conn, store, month, incentives=incentives_for(conn, store, month))
    first, last = payroll.month_bounds(month)
    prev = payroll.month_of(date.fromordinal(first.toordinal() - 1))
    nxt = payroll.next_month(month)
    people = conn.execute("SELECT user_id, name FROM employees WHERE store=? AND hidden=0 AND (left_on IS NULL OR left_on>=?) "
                          "ORDER BY CAST(user_id AS INTEGER), user_id", (store, first.isoformat())).fetchall()
    missing = [p for p in people if str(p["user_id"]) not in doc["rows"]]
    later_paid = conn.execute("SELECT 1 FROM payroll_months WHERE store=? AND month>?", (store, month)).fetchone()
    links = {r["cro_name"]: r["user_id"] for r in conn.execute("SELECT * FROM cro_links WHERE store=?", (store,))}
    return render_template("payroll.html", store=row, month=month, first=first, doc=doc, prev=prev, nxt=nxt,
                           missing=missing, this_month=clock.now_local().strftime("%Y-%m"),
                           today=clock.now_local().date().isoformat(), later_paid=bool(later_paid),
                           cros=cro_names(conn, store) if g.user["role"] == "owner" else [], crolinks=links,
                           people=people)


@bp.post("/payroll/<store>/<month>/paid")
@auth.require_role("owner")
def mark_paid(store, month):
    require_store(store)
    month = _month(month)
    conn = db.get_db()
    if _paid(conn, store, month):
        flash("This month is already marked paid.", "error")
        return redirect(url_for("payroll.month", store=store, month=month))
    earlier = conn.execute("SELECT MAX(month) m FROM payroll_months WHERE store=?", (store,)).fetchone()["m"]
    if earlier and earlier > month:
        flash(f"{earlier} is already paid. Months are marked paid in order.", "error")
        return redirect(url_for("payroll.month", store=store, month=month))
    pays = {}
    for k, v in request.form.items():
        m = re.fullmatch(r"(mode|date|ref)_(.+)", k)
        if m:
            pays.setdefault(m.group(2), {})[m.group(1)] = v.strip()
    for p in pays.values():
        if p.get("mode") not in ("cash", "bank"):
            p["mode"] = "cash"
        if p.get("date") and not DAY.fullmatch(p["date"]):
            p["date"] = ""
    doc = payroll.mark_paid(conn, store, month, pays, g.user["id"], incentives=incentives_for(conn, store, month))
    db.audit(conn, g.user["id"], "payroll.paid", f"{store}:{month}",
             {"people": doc["totals"]["people"], "net": doc["totals"]["net"]}, ip())
    conn.commit()
    flash(f"{month} marked paid: its figures are now fixed.", "ok")
    return redirect(url_for("payroll.month", store=store, month=month))


@bp.post("/payroll/<store>/<month>/reopen")
@auth.require_role("owner")
def reopen(store, month):
    require_store(store)
    month = _month(month)
    conn = db.get_db()
    err = payroll.reopen(conn, store, month)
    if err:
        flash(err, "error")
    else:
        db.audit(conn, g.user["id"], "payroll.reopen", f"{store}:{month}", {}, ip())
        conn.commit()
        flash(f"{month} reopened: figures are worked out live again until you mark it paid.", "ok")
    return redirect(url_for("payroll.month", store=store, month=month))


@bp.post("/payroll/<store>/cro-links")
@auth.require_role("owner")
def cro_links(store):
    require_store(store)
    conn = db.get_db()
    staff = {str(r["user_id"]) for r in conn.execute("SELECT user_id FROM employees WHERE store=?", (store,))}
    for name in cro_names(conn, store):
        uid = request.form.get(f"cro::{name}", None)
        if uid is None:
            continue
        conn.execute("DELETE FROM cro_links WHERE store=? AND cro_name=?", (store, name))
        if uid in staff:
            conn.execute("INSERT INTO cro_links (store, cro_name, user_id) VALUES (?,?,?)", (store, name, uid))
    db.audit(conn, g.user["id"], "payroll.cro_links", store, {}, ip())
    conn.commit()
    flash("Saved which person each salesperson name is.", "ok")
    return redirect(url_for("payroll.month", store=store, month=request.form.get("month") or clock.now_local().strftime("%Y-%m")))


def _sheet(doc, store_name, month):
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = month
    head = ["#", "Name", "Salary", "Days employed", "Absent days", "Base pay", "Absence cut", "Additions",
            "Professional tax", "Deposit", "Advance", "Loan", "Deductions", "Deposit refund", "Net pay",
            "Carried to next month", "Paid by", "Paid on", "Reference"]
    ws.append([f"{store_name} payroll {month}" + (" (marked paid)" if doc.get("frozen") else " (not yet paid)")])
    ws.append(head)
    for c in ws[2]:
        c.font = Font(bold=True)
    for uid, r in doc["rows"].items():
        ws.append([uid, r["name"], r["salary"], r["employed"], r["cut_days"], r["base"], r["absence"],
                   sum(a for _, a in r["additions"]), r["pt"], r["deposit"], r["advance"], r["loan"], r["deducted"],
                   r.get("deposit_refund", 0), r["net"], r.get("carry_out", 0),
                   r.get("paid_mode", ""), r.get("paid_on", ""), r.get("paid_ref", "")])
    t = doc["totals"]
    ws.append(["", "Total", "", "", "", t["base"], t["absence"], t["additions"], t["pt"], t["deposit"], t["advance"],
               t["loan"], t["deducted"], t["deposit_refund"], t["net"]])
    for col, w in zip("ABCDEFGHIJKLMNOPQRS", [6, 22, 10, 9, 9, 10, 10, 10, 10, 10, 10, 10, 10, 10, 11, 11, 9, 11, 14]):
        ws.column_dimensions[col].width = w
    return wb


@bp.get("/payroll/<store>/<month>/sheet.xlsx")
@auth.login_required
def sheet(store, month):
    _can_view()
    row = require_store(store)
    month = _month(month)
    conn = db.get_db()
    doc = payroll.month_payroll(conn, store, month, incentives=incentives_for(conn, store, month))
    buf = io.BytesIO()
    _sheet(doc, row["display_name"], month).save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"payroll-{store}-{month}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.get("/payroll/<store>/<month>/bank.xlsx")
@auth.require_role("owner")
def bank_file(store, month):
    require_store(store)
    month = _month(month)
    conn = db.get_db()
    import openpyxl
    doc = payroll.month_payroll(conn, store, month, incentives=incentives_for(conn, store, month))
    pay = {r["user_id"]: r for r in conn.execute("SELECT * FROM staff_pay WHERE store=?", (store,))}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bank transfer"
    ws.append(["Beneficiary name", "Account number", "IFSC", "Bank", "Amount", "Narration"])
    missing = []
    for uid, r in doc["rows"].items():
        mode = r.get("paid_mode") or r["pay_mode"]
        if mode != "bank" or r["net"] <= 0:
            continue
        sp = pay.get(uid)
        if not sp or not sp["bank_account"]:
            missing.append(r["name"])
            continue
        ws.append([sp["bank_holder"] or r["name"], sp["bank_account"], sp["bank_ifsc"], sp["bank_name"],
                   round(r["net"], 2), f"Salary {month}"])
    if missing:
        ws.append([])
        ws.append(["No bank details for: " + ", ".join(missing)])
    for col, w in zip("ABCDEF", [26, 22, 14, 20, 12, 18]):
        ws.column_dimensions[col].width = w
    db.audit(conn, g.user["id"], "payroll.bank_file", f"{store}:{month}", {}, ip())
    conn.commit()
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"bank-transfer-{store}-{month}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ---- a person's pay record ---------------------------------------------------------------------

@bp.route("/payroll/<store>/person/<uid>", methods=["GET", "POST"])
@auth.login_required
def person(store, uid):
    _can_view()
    row = require_store(store)
    conn = db.get_db()
    p = _person(conn, store, uid)
    if request.method == "POST":
        _owner()
        try:
            msg = _save_person(conn, store, uid, p)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("payroll.person", store=store, uid=uid))
        conn.commit()
        if msg:
            flash(msg, "ok")
        return redirect(url_for("payroll.person", store=store, uid=uid))
    sp = conn.execute("SELECT * FROM staff_pay WHERE store=? AND user_id=?", (store, uid)).fetchone()
    items = conn.execute("SELECT * FROM pay_items WHERE store=? AND user_id=? ORDER BY month DESC, id DESC",
                         (store, uid)).fetchall()
    paid = {r["month"] for r in conn.execute("SELECT month FROM payroll_months WHERE store=?", (store,))}
    now = clock.now_local()
    return render_template("payroll_person.html", store=row, p=p, sp=sp, items=items, paid=paid,
                           loans=payroll.loan_status(conn, store, uid), dep=payroll.deposit_status(conn, store, uid),
                           history=salary.history(conn, store).get(str(uid), []),
                           current=salary.salaries_for(conn, store, now.date().replace(day=1)).get(str(uid)),
                           this_month=now.strftime("%Y-%m"), today=now.date().isoformat(),
                           notice_ends=payroll.notice_ends(sp["notice_given_on"]) if sp else None)


def _ensure(conn, store, uid):
    conn.execute("INSERT OR IGNORE INTO staff_pay (store, user_id) VALUES (?,?)", (store, uid))


def _save_person(conn, store, uid, p):
    f = request.form
    what = f.get("what")
    paid = {r["month"] for r in conn.execute("SELECT month FROM payroll_months WHERE store=?", (store,))}
    _ensure(conn, store, uid)
    if what == "settings":
        joined = f.get("joined_on", "").strip() or None
        if joined and not DAY.fullmatch(joined):
            raise ValueError("Pick a joining date.")
        pt = _money(f.get("pt_override"), allow_blank=True)
        mode = f.get("pay_mode") if f.get("pay_mode") in ("cash", "bank") else "cash"
        acct = re.sub(r"\s", "", f.get("bank_account", ""))[:30]
        ifsc = f.get("bank_ifsc", "").strip().upper()[:15]
        if acct and not acct.isdigit():
            raise ValueError("The account number should be digits only.")
        if ifsc and not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc):
            raise ValueError("That IFSC doesn't look right: 4 letters, a 0, then 6 letters or digits.")
        conn.execute("UPDATE staff_pay SET joined_on=?, pt_override=?, pay_mode=?, bank_name=?, bank_holder=?, "
                     "bank_account=?, bank_ifsc=?, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') "
                     "WHERE store=? AND user_id=?",
                     (joined, pt, mode, f.get("bank_name", "").strip()[:60], f.get("bank_holder", "").strip()[:80],
                      acct, ifsc, store, uid))
        db.audit(conn, g.user["id"], "payroll.person", f"{store}:{uid}", {"what": "settings"}, ip())
        return "Saved."
    if what == "deposit":
        monthly = _money(f.get("deposit_monthly"))
        start = _month(f.get("deposit_from") or clock.now_local().strftime("%Y-%m"))
        opening = _money(f.get("deposit_opening"))
        target = _money(f.get("deposit_target"), allow_blank=True)
        if target is None:
            # One month's salary at joining (the salary in force when the deposit starts)
            first, _ = payroll.month_bounds(start)
            target = salary.salaries_for(conn, store, first).get(str(uid)) or 0
        conn.execute("UPDATE staff_pay SET deposit_monthly=?, deposit_from=?, deposit_opening=?, deposit_target=? "
                     "WHERE store=? AND user_id=?", (monthly, start, opening, target, store, uid))
        db.audit(conn, g.user["id"], "payroll.deposit", f"{store}:{uid}",
                 {"monthly": monthly, "from": start, "opening": opening, "target": target}, ip())
        return f"Deposit saved: ₹{monthly:,.0f} a month until ₹{target:,.0f} is held."
    if what == "item":
        kind = f.get("kind")
        if kind not in ("advance", "addition", "deduction"):
            raise ValueError("Pick what this is.")
        m = _month(f.get("month") or clock.now_local().strftime("%Y-%m"))
        if m in paid:
            raise ValueError(f"{m} is already marked paid. Reopen it on the payroll page first, or put this in the next month.")
        amount = _money(f.get("amount"), allow_zero=False)
        reason = f.get("reason", "").strip()[:120]
        conn.execute("INSERT INTO pay_items (store, user_id, month, kind, amount, reason, created_by) VALUES (?,?,?,?,?,?,?)",
                     (store, uid, m, kind, amount, reason, g.user["id"]))
        db.audit(conn, g.user["id"], f"payroll.{kind}", f"{store}:{uid}", {"amount": amount, "month": m, "reason": reason}, ip())
        return {"advance": "Advance recorded", "addition": "Addition recorded", "deduction": "Deduction recorded"}[kind] + f" for {m}."
    if what == "item_delete":
        it = conn.execute("SELECT * FROM pay_items WHERE id=? AND store=? AND user_id=?", (f.get("id"), store, uid)).fetchone()
        if not it:
            abort(404)
        if it["month"] in paid:
            raise ValueError(f"{it['month']} is marked paid, so this can't be removed. Reopen the month first.")
        conn.execute("DELETE FROM pay_items WHERE id=?", (it["id"],))
        db.audit(conn, g.user["id"], "payroll.item_delete", f"{store}:{uid}", {"kind": it["kind"], "amount": it["amount"]}, ip())
        return "Removed."
    if what == "loan":
        amount = _money(f.get("amount"), allow_zero=False)
        inst = _money(f.get("instalment"), allow_zero=False)
        start = _month(f.get("start_month") or clock.now_local().strftime("%Y-%m"))
        if start in paid:
            raise ValueError(f"{start} is already marked paid. Start the repayments in a later month.")
        conn.execute("INSERT INTO pay_loans (store, user_id, amount, instalment, start_month, reason, created_by) "
                     "VALUES (?,?,?,?,?,?,?)", (store, uid, amount, min(inst, amount), start, f.get("reason", "").strip()[:120], g.user["id"]))
        db.audit(conn, g.user["id"], "payroll.loan", f"{store}:{uid}", {"amount": amount, "instalment": inst, "from": start}, ip())
        return f"Loan recorded: ₹{amount:,.0f} at ₹{min(inst, amount):,.0f} a month from {start}."
    if what == "loan_delete":
        ln = next((x for x in payroll.loan_status(conn, store, uid) if str(x[0]["id"]) == f.get("id")), None)
        if not ln:
            abort(404)
        if ln[1] > 0:
            raise ValueError("Repayments of this loan are in a paid month, so it can't be removed.")
        conn.execute("DELETE FROM pay_loans WHERE id=?", (ln[0]["id"],))
        db.audit(conn, g.user["id"], "payroll.loan_delete", f"{store}:{uid}", {"amount": ln[0]["amount"]}, ip())
        return "Loan removed."
    if what == "leaving":
        notice = f.get("notice_given_on", "").strip() or None
        left = f.get("left_on", "").strip()
        if not left or not DAY.fullmatch(left) or (notice and not DAY.fullmatch(notice)):
            raise ValueError("Pick the last working day (and the notice date, if notice was given).")
        if payroll.month_of(date.fromisoformat(left)) in paid:
            raise ValueError("That month is already marked paid. Reopen it first.")
        served = {"yes": 1, "no": 0}.get(f.get("served"))
        conn.execute("UPDATE staff_pay SET notice_given_on=?, notice_served=? WHERE store=? AND user_id=?",
                     (notice, served, store, uid))
        conn.execute("UPDATE employees SET left_on=? WHERE store=? AND user_id=?", (left, store, uid))
        db.audit(conn, g.user["id"], "payroll.leaving", f"{store}:{uid}",
                 {"left_on": left, "notice": notice, "served": served}, ip())
        return "Leaving recorded. Their final settlement is on the payroll page for that month."
    if what == "leaving_undo":
        if p["left_on"] and payroll.month_of(date.fromisoformat(p["left_on"])) in paid:
            raise ValueError("Their final month is marked paid. Reopen it first.")
        conn.execute("UPDATE employees SET left_on=NULL WHERE store=? AND user_id=?", (store, uid))
        conn.execute("UPDATE staff_pay SET notice_given_on=NULL, notice_served=NULL WHERE store=? AND user_id=?", (store, uid))
        db.audit(conn, g.user["id"], "payroll.leaving_undo", f"{store}:{uid}", {}, ip())
        return "Leaving undone."
    abort(400)


# ---- payslips ----------------------------------------------------------------------------------

@bp.get("/payslips")
@auth.login_required
def my_payslips():
    u = g.user
    if u["emp_user_id"] is None:
        abort(404)
    conn = db.get_db()
    store, uid = u["emp_store"], str(u["emp_user_id"])
    slips = []
    for m, doc in sorted(payroll.paid_months(conn, store).items(), reverse=True):
        r = (doc.get("rows") or {}).get(uid)
        if r:
            slips.append((m, r))
    return render_template("payslips.html", slips=slips, store=store, sel=request.args.get("m"))


@bp.get("/payroll/<store>/<month>/slip/<uid>")
@auth.login_required
def slip(store, month, uid):
    _can_view()
    require_store(store)
    month = _month(month)
    conn = db.get_db()
    doc = payroll.month_payroll(conn, store, month, incentives=incentives_for(conn, store, month))
    r = doc["rows"].get(uid)
    if not r:
        abort(404)
    return render_template("payslips.html", slips=[(month, r)], store=store, sel=month, preview=not doc.get("frozen"))
