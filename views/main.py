"""Home page and the three calendars (month, day, person)."""

from datetime import date, datetime, timedelta

from flask import Blueprint, abort, g, redirect, render_template, request, url_for

import auth
import clock
import db
import teams
from attendance import (StoreData, daterange, fmt_day, month_bounds, natural_key,
                        summarize)
from views.common import (employee, parse_day, parse_month, pending_for, require_store,
                          shift_month, store_row, sync_state)

bp = Blueprint("main", __name__)


# ----------------------------------------------------------------- home

@bp.get("/")
@auth.login_required
def home():
    conn = db.get_db()
    now = clock.now_local()
    if g.user["role"] == "cro":
        return redirect(url_for("main.person", store=g.user["emp_store"],
                                user_id=g.user["emp_user_id"], month=now.strftime("%Y-%m")))
    cards = []
    mine = auth.stores_for(g.user, conn)
    for row in conn.execute("SELECT * FROM stores ORDER BY store"):
        if row["store"] not in mine:
            continue
        data = StoreData(conn, row["store"], now.date(), now.date(), now)
        pairs = [(p, data.cell(p["user_id"], now.date())) for p in data.people if p["on_device"]
                 or data.punches.get((p["user_id"], now.date()))]
        cells = [c for _, c in pairs]
        stale, _ = sync_state(row, now)
        def who(*codes):
            return sorted((p["name"] or f"#{p['user_id']}" for p, c in pairs if c.code in codes), key=str.lower)
        split = []
        for key, name in teams.in_use(row["store"], [p for p, _ in pairs]):
            part = [(p, c) for p, c in pairs if teams.key_of(row["store"], p) == key]

            def of_team(*codes, part=part):
                return sorted((p["name"] or f"#{p['user_id']}" for p, c in part if c.code in codes), key=str.lower)
            split.append({"key": key, "name": name, "people": len(part),
                          "totals": summarize([c for _, c in part]), "late": of_team("LT"),
                          "not_in": of_team("NOT_IN_YET"), "absent": of_team("A", "A*")})
        cards.append({"row": row, "totals": summarize(cells), "people": len(cells), "stale": stale, "teams": split,
                      "holiday": data.holidays.get(now.date()),
                      "late": who("LT"), "not_in": who("NOT_IN_YET"), "absent": who("A", "A*")})
    own_month = None
    if g.user["role"] == "manager" and g.user["emp_user_id"] is not None:
        own_month = now.strftime("%Y-%m")
    return render_template("home.html", cards=cards, today=now.date(),
                           pending=len(pending_for(g.user, conn)), own_month=own_month,
                           stock=stock_summary(conn))


def stock_summary(conn):
    """The Stock card on the home page: stock value and how much is over six months old, per store."""
    from stock import service as svc
    if not svc.can_see(g.user, conn):
        return None
    try:
        d = svc.dashboard(g.user, conn)
    except Exception:  # noqa: BLE001  (the home page must not fail because of a stock report)
        return None
    by = {}
    for r in d["stock"]:
        t = by.setdefault(r["store"], {"store": r["store"], "value": 0, "old": 0, "move": 0})
        t["value"] += r["value"]
        if r["shelf_age"] is not None and r["shelf_age"] > 180:
            t["old"] += r["value"]
        if r.get("move") == "now":
            t["move"] += r.get("move_qty") or 0
    return {"stores": list(by.values())}


# ----------------------------------------------------------------- month

@bp.get("/calendar/<store>")
@auth.require_role("owner", "admin", "manager")
def month_jump(store):
    require_store(store)
    wanted = request.args.get("m", "")
    try:
        parse_month_strict(wanted)
    except ValueError:
        wanted = clock.now_local().strftime("%Y-%m")
    return redirect(url_for("main.month", store=store, month=wanted, team=request.args.get("team") or None))


@bp.get("/day/<store>")
@auth.require_role("owner", "admin", "manager")
def day_jump(store):
    require_store(store)
    wanted = request.args.get("d", "")
    try:
        date.fromisoformat(wanted)
    except ValueError:
        wanted = clock.today().isoformat()
    return redirect(url_for("main.day", store=store, day=wanted, team=request.args.get("team") or None))


@bp.get("/person/<store>/<user_id>")
@auth.login_required
def person_jump(store, user_id):
    wanted = request.args.get("m", "")
    try:
        parse_month_strict(wanted)
    except ValueError:
        wanted = clock.now_local().strftime("%Y-%m")
    return redirect(url_for("main.person", store=store, user_id=user_id, month=wanted))


def parse_month_strict(text):
    y, m = (int(x) for x in text.split("-"))
    return date(y, m, 1)

@bp.get("/calendar/<store>/<month>")
@auth.require_role("owner", "admin", "manager")
def month(store, month):
    row = require_store(store)
    first = parse_month(month)
    first, last = month_bounds(first.year, first.month)
    now = clock.now_local()
    conn = db.get_db()
    data = StoreData(conn, store, first, last, now)
    show_all = request.args.get("all") == "1"
    who = request.args.get("who", "").strip().lower()

    days = list(daterange(first, last))
    rows = []
    split, team = team_choice(store, data.people)
    for p in data.people:
        if team and teams.key_of(store, p) != team:
            continue
        cells = data.row(p["user_id"])
        if not show_all and not p["on_device"] and not any(c.punches for c in cells):
            continue
        if who and who not in p["name"].lower() and who != p["user_id"]:
            continue
        allow = None
        if data.policy.allowance is not None and first <= now.date():
            ref = min(last, now.date())
            a = data.allowance(p["user_id"], ref)
            used = a.used_by(ref)
            allow = {"used": used, "left": a.allowance - used, "of": a.allowance}
        rows.append({"person": p, "cells": cells, "totals": summarize(cells), "allow": allow,
                     "can_act": auth.can_act_for(g.user, store, p["user_id"], conn)})
    # Salaries and pay cuts: the Owner and admins only (managers and staff never see them).
    show_pay = g.user["role"] in ("owner", "admin")
    pay_total = None
    if show_pay:
        import payroll
        import salary
        from views.payroll import incentives_for
        sal = salary.salaries_for(conn, store, first)
        month_key = first.strftime("%Y-%m")
        doc = payroll.month_payroll(conn, store, month_key, incentives=incentives_for(conn, store, month_key))
        pay_total = {"salary": 0, "cut": 0, "pay": 0, "people": 0, "frozen": doc.get("frozen")}
        for r in rows:
            uid = str(r["person"]["user_id"])
            pr = doc["rows"].get(uid)
            if pr:
                # Net pay from the payroll: after professional tax, deposit, loans, advances and additions
                r["pay"] = {"salary": pr["salary"], "per_day": pr["per_day"], "cut_days": pr["cut_days"],
                            "cut": pr["absence"], "pay": pr["net"]}
            else:
                r["pay"] = salary.pay(sal.get(uid), first, r["totals"])
            if r["pay"]:
                pay_total["people"] += 1
                for k in ("salary", "cut", "pay"):
                    pay_total[k] += r["pay"][k]

    def count_in(some):
        return [None if d > now.date() else
                sum(1 for r in some if r["cells"][i].code in ("P", "LT", "HD", "HL"))
                for i, d in enumerate(days)]
    headcount = count_in(rows)
    # One block of rows per team; a store that isn't split is a single unnamed block
    groups = []
    for key, name in split or [("", "")]:
        some = [r for r in rows if not split or teams.key_of(store, r["person"]) == key]
        if some:
            groups.append({"name": name, "rows": some, "headcount": count_in(some)})
    return render_template(
        "month.html", store=row, first=first, days=days, rows=rows, headcount=headcount,
        groups=groups, split=split, team=team,
        holidays=conn.execute("SELECT * FROM holidays WHERE store=? AND start_date<=? AND end_date>=? "
                              "ORDER BY start_date", (store, last.isoformat(), first.isoformat())).fetchall(),
        prev=shift_month(first, -1).strftime("%Y-%m"), next=shift_month(first, 1).strftime("%Y-%m"),
        this_month=now.strftime("%Y-%m"), today=now.date(), show_all=show_all, who=who,
        uses_wo=data.uses_weekly_offs, uses_co=data.uses_comp_offs,
        allowance=data.policy.allowance, uses_half=data.half_hours is not None,
        show_pay=show_pay, pay_total=pay_total)


# ----------------------------------------------------------------- day

@bp.get("/day/<store>/<day>")
@auth.require_role("owner", "admin", "manager")
def day(store, day):
    row = require_store(store)
    d = parse_day(day)
    now = clock.now_local()
    data = StoreData(db.get_db(), store, d, d, now)
    present, absent = [], []
    split, team = team_choice(store, data.people)
    for p in data.people:
        if team and teams.key_of(store, p) != team:
            continue
        c = data.cell(p["user_id"], d)
        if c.punches:
            present.append((p, c))
        elif p["on_device"] or c.code in ("L", "CO", "A*", "HLA"):
            absent.append((p, c))
    present.sort(key=lambda pc: pc[1].punches[0])
    order = {"NOT_IN_YET": 0, "A": 1, "A*": 2, "HLA": 3, "L": 3, "CO": 4, "WO": 5, "H": 5, "NODATA": 6, None: 7}
    absent.sort(key=lambda pc: (order.get(pc[1].code, 9), natural_key(pc[0]["user_id"])))
    counts = summarize([c for _, c in present] + [c for _, c in absent])
    counts["on_wo"] = sum(1 for _, c in present if c.weekly_off)
    # One section per team, all on the same time scale; a store that isn't split has one unnamed section
    sections = []
    for key, name in split or [("", "")]:
        came = [pc for pc in present if not split or teams.key_of(store, pc[0]) == key]
        away = [pc for pc in absent if not split or teams.key_of(store, pc[0]) == key]
        if came or away or not split:
            sections.append({"name": name, "absent": away, "counts": summarize([c for _, c in came + away]),
                             "timeline": build_timeline(came, data.rules, d, scale=present)})
    conn = db.get_db()
    # only the Owner can correct a day by hand
    can_act = {p["user_id"] for p, _c in present + absent} if g.user["role"] == "owner" else set()
    return render_template(
        "day.html", store=row, day=d, sections=sections, split=split, team=team, counts=counts,
        can_act=can_act, uses_wo=data.uses_weekly_offs, uses_half=data.half_hours is not None,
        prev=(d - timedelta(days=1)).isoformat(),
        next=(d + timedelta(days=1)).isoformat(), today=now.date(), rules=data.rules,
        is_today=(d == now.date()), store_open=data.store_open_on(d),
        holiday=data.holidays.get(d))


def team_choice(store, people):
    """(the teams to show, the one picked with ?team= or ''). See teams.py."""
    split = teams.in_use(store, people)
    wanted = request.args.get("team", "")
    return split, wanted if wanted in dict(split) else ""


def build_timeline(present, rules, d, scale=None):
    """Geometry for the inline SVG: one bar per person from first to last
    punch, grouped by the shift they were counted on, each group with a
    dashed line at its start + grace. The same first-punch-in,
    last-punch-out rule the old daily Excel chart used."""
    if not present:
        return None
    hours = []
    for _p, c in scale or present:
        hours += [t.hour + t.minute / 60 for t in c.punches]
    end = rules.day_end
    lo = min([8.0] + [h - 0.5 for h in hours])
    hi = max([end.hour + end.minute / 60 + 0.5, 18.0] + [h + 0.5 for h in hours])
    lo, hi = float(int(lo)), float(min(24, int(hi) + 1 if hi % 1 else int(hi)))
    span = hi - lo

    def x(t):
        return round(max(0.0, min(100.0, (t.hour + t.minute / 60 + t.second / 3600 - lo) / span * 100)), 3)

    groups = {}
    for p, c in present:
        shift = c.shift
        key = (shift.start, shift.name) if shift else (rules.start_time, "")
        g = groups.setdefault(key, {"shift": shift, "bars": []})
        g["bars"].append({
            "person": p, "cell": c,
            "x1": x(c.punches[0]), "x2": x(c.punches[-1]),
            "dots": [(x(t), t.strftime("%H:%M")) for t in c.punches],
            "late": c.code == "LT",
            "tip": ", ".join(t.strftime("%H:%M") for t in c.punches),
        })
    out = []
    for key in sorted(groups):
        g = groups[key]
        shift = g["shift"]
        start, grace = (shift.start, shift.grace_minutes) if shift else (rules.start_time, rules.grace_minutes)
        late_after = datetime.combine(d, shift.late_after if shift else rules.late_after).time()
        title = (f"{shift.name} shift · {shift.start:%H:%M}–{shift.end:%H:%M}"
                 if shift and shift.name else "")
        out.append({"title": title, "bars": g["bars"], "start_x": x(late_after),
                    "start_label": f"start {start:%H:%M} (+{grace} min)"})
    ticks = []
    h = int(lo)
    while h <= hi:
        label = f"{(h - 1) % 12 + 1}{'am' if h % 24 < 12 else 'pm'}"
        ticks.append((round((h - lo) / span * 100, 3), label))
        h += 1
    return {"groups": out, "ticks": ticks, "has_shifts": bool(rules.shifts)}


# ----------------------------------------------------------------- person

@bp.get("/person/<store>/<user_id>/<month>")
@auth.login_required
def person(store, user_id, month):
    conn = db.get_db()
    if not auth.can_view_person(g.user, store, user_id, conn):
        abort(404)
    row = store_row(store)
    emp = employee(store, user_id)
    if emp is None or (emp["hidden"] and g.user["role"] != "owner"):
        abort(404)
    first = parse_month(month)
    first, last = month_bounds(first.year, first.month)
    now = clock.now_local()
    data = StoreData(conn, store, first, last, now, user_ids=[user_id])
    cells = data.row(user_id)
    weeks = []
    lead = [None] * first.weekday()
    padded = lead + cells
    padded += [None] * (-len(padded) % 7)
    for i in range(0, len(padded), 7):
        weeks.append(padded[i:i + 7])
    leaves = conn.execute(
        "SELECT l.*, u.display_name AS decided_by_name FROM leaves l "
        "LEFT JOIN users u ON u.id=l.decided_by WHERE l.store=? AND l.user_id=? "
        "ORDER BY l.start_date DESC, l.id DESC LIMIT 30", (store, str(user_id))).fetchall()
    wo_now, wo_from = data.wo_history(user_id).current(now.date())
    return render_template(
        "person.html", store=row, emp=emp, first=first, weeks=weeks, totals=summarize(cells),
        credits=data.credits(user_id), leaves=leaves, today=now.date(),
        prev=shift_month(first, -1).strftime("%Y-%m"), next=shift_month(first, 1).strftime("%Y-%m"),
        this_month=now.strftime("%Y-%m"), is_self=auth.is_self(g.user, store, user_id),
        wo_now=wo_now, wo_from=wo_from, comp_on=data.cfg.comp_from is not None, cfg=data.cfg,
        uses_wo=data.uses_weekly_offs, uses_co=data.uses_comp_offs,
        allow=data.allowance(user_id), policy=data.policy, uses_half=data.half_hours is not None,
        can_act=auth.can_act_for(g.user, store, user_id, conn))


@bp.app_template_filter("dayfmt")
def dayfmt(d):
    return fmt_day(d) if d else ""
