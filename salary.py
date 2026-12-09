"""Monthly salaries and the pay cut for unapproved absences.

A salary is set per person from a month on (staff_salaries), so a raise doesn't change earlier
months. For a month:

  day's pay  = salary / days in the month
  cut days   = A (absent) + half of each HD (half day, too few hours) and HLA (half-day leave,
               absent the other half)
  pay        = salary - day's pay x cut days

Approved leave (L, HL), comp-offs, weekly offs and late days are not cut, and a leave still
waiting for approval (A*) isn't cut until it is rejected. In the current month only days up to
today count, as in the month's other totals.
"""

import calendar


def _month(first):
    return first.strftime("%Y-%m")


def salaries_for(conn, store, first):
    """{user_id: salary} in force in the month starting `first`."""
    out = {}
    for r in conn.execute("SELECT user_id, amount FROM staff_salaries WHERE store=? AND from_month<=? "
                          "ORDER BY from_month", (store, _month(first))):
        out[r["user_id"]] = r["amount"]
    return out


def history(conn, store):
    """{user_id: [("Dec 2026", amount), ...]} newest first."""
    from datetime import date
    out = {}
    for r in conn.execute("SELECT user_id, from_month, amount FROM staff_salaries WHERE store=? "
                          "ORDER BY from_month DESC", (store,)):
        label = date.fromisoformat(r["from_month"] + "-01").strftime("%b %Y")
        out.setdefault(r["user_id"], []).append((label, r["amount"]))
    return out


def set_salary(conn, store, user_id, from_month, amount, by):
    """amount None removes the salary set from that month."""
    if amount is None:
        conn.execute("DELETE FROM staff_salaries WHERE store=? AND user_id=? AND from_month=?",
                     (store, user_id, from_month))
        return
    conn.execute("INSERT INTO staff_salaries (store, user_id, from_month, amount, set_by) VALUES (?,?,?,?,?) "
                 "ON CONFLICT(store, user_id, from_month) DO UPDATE SET amount=excluded.amount, "
                 "set_by=excluded.set_by, set_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')",
                 (store, user_id, from_month, amount, by))


def cut_days(totals):
    """Unapproved days that cost pay, from summarize()'s raw counts."""
    d = totals.get("A", 0) + 0.5 * (totals.get("HD", 0) + totals.get("HLA", 0))
    return int(d) if float(d).is_integer() else d


def pay(salary, first, totals):
    """{'salary', 'per_day', 'cut_days', 'cut', 'pay'} for one person and month, or None without a salary."""
    if salary is None:
        return None
    days = calendar.monthrange(first.year, first.month)[1]
    per_day = salary / days
    cd = cut_days(totals)
    cut = round(per_day * cd)
    return {"salary": salary, "per_day": round(per_day, 2), "cut_days": cd, "cut": cut, "pay": round(salary - cut)}
