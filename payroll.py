"""Payroll: each person's pay for a month, from salary, attendance and the items on their pay record.

For one person and month:

  base        salary x days employed / days in the month (part months for joiners and leavers)
  absence cut salary / days in the month for each A, half that for each HD and HLA, counted only on
              days employed and up to today (salary.py has the rule)
  + additions one-off additions and incentives for the month
  - prof. tax ₹200 a month, ₹300 in February (Maharashtra), unless set otherwise for the person
  - deposit   the monthly deposit instalment until the target (one month's salary at joining) is held
  - advances  money given in the month, plus anything not recovered in an earlier month
  - loans     each loan's instalment until it is repaid
  - deductions one-off deductions for the month

Deductions never take pay below the floor (₹0). What can't be taken is dropped in this order:
one-off deductions, advances, loan instalments, deposit, professional tax. Unrecovered advances and
deductions carry to the next month; a loan simply runs a month longer; a deposit is collected later.

Leaving: the month of the last working day is the final settlement.
  notice served      that month's pay, plus the whole deposit back, minus every advance and loan
                     still owed (no floor: if more is owed than is due, the settlement shows it)
  notice not served  no salary for that month and the deposit is kept; anything owed is shown

A month marked paid is frozen: its figures are saved (payroll_months) and shown from then on, and
deposits, loan repayments and carried amounts are counted from paid months only.
"""

import calendar
import json
from datetime import date, timedelta

import clock
from attendance import StoreData
from salary import salaries_for

FLOOR = 0


def month_bounds(month):
    first = date(int(month[:4]), int(month[5:7]), 1)
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return first, last


def month_of(d):
    return d.strftime("%Y-%m") if d else None


def next_month(month):
    first, last = month_bounds(month)
    return month_of(last + timedelta(days=1))


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10]) if s else None
    except ValueError:
        return None


def prof_tax(first, override):
    if override is not None:
        return override
    return 300 if first.month == 2 else 200


def notice_ends(notice_given_on):
    """One calendar month after the notice: given 15 Dec -> serve until 14 Jan."""
    d = _d(notice_given_on)
    if not d:
        return None
    y, m = (d.year + (d.month == 12), d.month % 12 + 1)
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day) - timedelta(days=1)


# ---- what has been paid ----------------------------------------------------------------------

def paid_months(conn, store):
    """{month: doc} for months marked paid, oldest first."""
    out = {}
    for r in conn.execute("SELECT month, doc FROM payroll_months WHERE store=? ORDER BY month", (store,)):
        out[r["month"]] = json.loads(r["doc"])
    return out


def _history(paid, uid, before):
    """Deposit held, loan repayments and carry, from paid months before `before`."""
    held, loans, carry = 0.0, {}, 0.0
    for m, doc in paid.items():
        if m >= before:
            break
        row = (doc.get("rows") or {}).get(uid)
        if not row:
            continue
        held += row.get("deposit", 0) - row.get("deposit_refund", 0)
        for lid, amt in (row.get("loan_parts") or {}).items():
            loans[lid] = loans.get(lid, 0) + amt
        carry = row.get("carry_out", 0)
    return held, loans, carry


# ---- one month ---------------------------------------------------------------------------------

def compute(conn, store, month, now=None, incentives=None):
    """{"rows": {user_id: row}, "totals": {...}} for a store and month, worked out live.
    incentives: {user_id: [(label, amount)]} to add (from the Stock section's schemes)."""
    now = now or clock.now_local()
    first, last = month_bounds(month)
    days_in = (last - first).days + 1
    sal = salaries_for(conn, store, first)
    paid = paid_months(conn, store)
    pay = {r["user_id"]: r for r in conn.execute("SELECT * FROM staff_pay WHERE store=?", (store,))}
    items = {}
    for r in conn.execute("SELECT * FROM pay_items WHERE store=? AND month=? ORDER BY id", (store, month)):
        items.setdefault(r["user_id"], []).append(r)
    loans = {}
    for r in conn.execute("SELECT * FROM pay_loans WHERE store=? AND start_month<=? ORDER BY id", (store, month)):
        loans.setdefault(r["user_id"], []).append(r)
    people = conn.execute(
        "SELECT * FROM employees WHERE store=? AND hidden=0 AND (left_on IS NULL OR left_on>=?) "
        "ORDER BY CAST(user_id AS INTEGER), user_id", (store, first.isoformat())).fetchall()
    people = [p for p in people if str(p["user_id"]) in sal]
    data = StoreData(conn, store, first, last, now, user_ids=[p["user_id"] for p in people]) if people else None
    upto = min(last, now.date())
    rows = {}
    for p in people:
        uid = str(p["user_id"])
        s = float(sal[uid])
        sp = pay.get(uid)
        keys = sp.keys() if sp else []
        joined = _d(sp["joined_on"]) if sp else None
        left = _d(p["left_on"])
        start = max(first, joined) if joined else first
        end = min(last, left) if left else last
        if start > end:
            continue
        per_day = s / days_in
        employed = (end - start).days + 1
        base = round(s * employed / days_in, 2)
        # Unapproved absence, only on days employed and up to today
        cut_days = 0.0
        d = start
        while d <= min(end, upto):
            code = data.cell(uid, d).code
            cut_days += 1 if code == "A" else (0.5 if code in ("HD", "HLA") else 0)
            d += timedelta(days=1)
        absence = round(per_day * cut_days)
        final = bool(left and first <= left <= last)
        served = bool(sp["notice_served"]) if sp and sp["notice_served"] is not None else None
        held, loan_paid, carry_in = _history(paid, uid, month)

        adds = [(r["reason"] or "Addition", r["amount"]) for r in items.get(uid, []) if r["kind"] == "addition"]
        adds += list((incentives or {}).get(uid, []))
        deducts = [(r["reason"] or "Deduction", r["amount"]) for r in items.get(uid, []) if r["kind"] == "deduction"]
        advance = sum(r["amount"] for r in items.get(uid, []) if r["kind"] == "advance")
        pt = prof_tax(first, sp["pt_override"] if sp and "pt_override" in keys else None)

        # Deposit: an instalment until the target is held
        dep_target = (sp["deposit_target"] if sp else 0) or 0
        dep_monthly = (sp["deposit_monthly"] if sp else 0) or 0
        dep_from = (sp["deposit_from"] if sp else None) or month
        held_total = held + ((sp["deposit_opening"] if sp else 0) or 0)
        dep_due = min(dep_monthly, max(dep_target - held_total, 0)) if dep_monthly and dep_from <= month else 0

        # Loans: each one's instalment until repaid
        loan_due = {}
        for ln in loans.get(uid, []):
            bal = ln["amount"] - loan_paid.get(str(ln["id"]), 0)
            if bal > 0:
                loan_due[str(ln["id"])] = min(ln["instalment"], bal)

        earned = base - absence + sum(a for _, a in adds)
        row = {"user_id": uid, "name": p["name"] or f"#{uid}", "salary": s, "days": days_in, "employed": employed,
               "base": base, "cut_days": cut_days, "absence": absence, "per_day": round(per_day, 2),
               "additions": [[l, a] for l, a in adds], "pt": 0, "deposit": 0, "advance": 0, "loan": 0,
               "loan_parts": {}, "deductions": [[l, a] for l, a in deducts], "deducted": 0,
               "carry_in": carry_in, "carry_out": 0, "deposit_refund": 0, "final": final, "notice_served": served,
               "deposit_held": round(held_total, 2), "left_on": p["left_on"],
               "pay_mode": (sp["pay_mode"] if sp else None) or "cash"}

        if final:
            owed = carry_in + advance + sum(a for _, a in deducts) + sum(
                ln["amount"] - loan_paid.get(str(ln["id"]), 0) for ln in loans.get(uid, [])
                if ln["amount"] - loan_paid.get(str(ln["id"]), 0) > 0)
            if served:
                refund = held_total
                row.update(pt=pt, deposit_refund=round(refund, 2), owed=round(owed, 2),
                           net=round(earned - pt + refund - owed, 2))
                row["advance"] = carry_in + advance
                row["loan_parts"] = {str(ln["id"]): ln["amount"] - loan_paid.get(str(ln["id"]), 0)
                                     for ln in loans.get(uid, []) if ln["amount"] - loan_paid.get(str(ln["id"]), 0) > 0}
                row["loan"] = sum(row["loan_parts"].values())
                row["deducted"] = sum(a for _, a in deducts)
            else:
                # Notice not served (or not yet recorded): no salary for the month, deposit kept.
                row.update(base=0, absence=0, net=0, owed=round(owed, 2), forfeited_deposit=round(held_total, 2),
                           forfeited_salary=round(earned, 2), pending_notice=served is None)
                row["additions"] = []
            rows[uid] = row
            continue

        # Take deductions in priority order, never below the floor; what's left over carries or waits.
        room = earned - FLOOR
        def take(amount):
            nonlocal room
            got = max(min(amount, room), 0)
            room -= got
            return got
        row["pt"] = take(pt)
        row["deposit"] = take(dep_due)
        for lid, amt in loan_due.items():
            got = take(amt)
            if got:
                row["loan_parts"][lid] = got
        row["loan"] = sum(row["loan_parts"].values())
        want_adv = carry_in + advance
        row["advance"] = take(want_adv)
        want_ded = sum(a for _, a in deducts)
        row["deducted"] = take(want_ded)
        row["carry_out"] = round((want_adv - row["advance"]) + (want_ded - row["deducted"]), 2)
        row["net"] = round(earned - row["pt"] - row["deposit"] - row["loan"] - row["advance"] - row["deducted"], 2)
        rows[uid] = row

    tot = {k: round(sum(r.get(k, 0) or 0 for r in rows.values()), 2)
           for k in ("base", "absence", "pt", "deposit", "advance", "loan", "deducted", "deposit_refund", "net")}
    tot["additions"] = round(sum(a for r in rows.values() for _, a in r["additions"]), 2)
    tot["people"] = len(rows)
    return {"month": month, "rows": rows, "totals": tot, "frozen": False}


def month_payroll(conn, store, month, now=None, incentives=None):
    """The frozen figures for a paid month, else worked out live."""
    r = conn.execute("SELECT * FROM payroll_months WHERE store=? AND month=?", (store, month)).fetchone()
    if r:
        doc = json.loads(r["doc"])
        doc.update(frozen=True, paid_at=r["paid_at"], paid_by=r["paid_by"])
        return doc
    return compute(conn, store, month, now, incentives)


def mark_paid(conn, store, month, payments, by, now=None, incentives=None):
    """Freezes the month. payments: {user_id: {"mode": "cash"|"bank", "date": "YYYY-MM-DD", "ref": ""}}."""
    doc = compute(conn, store, month, now, incentives)
    for uid, row in doc["rows"].items():
        p = payments.get(uid) or {}
        row["paid_mode"] = p.get("mode") or row["pay_mode"]
        row["paid_on"] = p.get("date") or (now or clock.now_local()).date().isoformat()
        row["paid_ref"] = (p.get("ref") or "")[:60]
    doc["frozen"] = True
    conn.execute("INSERT INTO payroll_months (store, month, doc, paid_by) VALUES (?,?,?,?)",
                 (store, month, json.dumps(doc, separators=(",", ":")), by))
    return doc


def reopen(conn, store, month):
    later = conn.execute("SELECT month FROM payroll_months WHERE store=? AND month>? LIMIT 1", (store, month)).fetchone()
    if later:
        return f"{later['month']} is marked paid too. Reopen the later months first."
    conn.execute("DELETE FROM payroll_months WHERE store=? AND month=?", (store, month))
    return None


def deposit_status(conn, store, uid):
    """What a person's deposit stands at, from paid months."""
    sp = conn.execute("SELECT * FROM staff_pay WHERE store=? AND user_id=?", (store, uid)).fetchone()
    held, _, carry = _history(paid_months(conn, store), uid, "9999-99")
    held += (sp["deposit_opening"] if sp else 0) or 0
    target = (sp["deposit_target"] if sp else 0) or 0
    return {"held": round(held, 2), "target": target, "left": round(max(target - held, 0), 2), "carry": carry}


def loan_status(conn, store, uid):
    """[(loan row, repaid, balance)] from paid months."""
    _, paid, _ = _history(paid_months(conn, store), uid, "9999-99")
    return [(ln, paid.get(str(ln["id"]), 0), round(ln["amount"] - paid.get(str(ln["id"]), 0), 2))
            for ln in conn.execute("SELECT * FROM pay_loans WHERE store=? AND user_id=? ORDER BY id", (store, uid))]
