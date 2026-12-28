"""Which days' reports each store has uploaded, and which are missing.

  Closing stock  due every day: a report uploaded that day, or one dated that day and uploaded later.
  CRO-wise sales due the next day: the portal holds that day's sales. A day a file covered without a
                 single sale counts as in.

What was uploaded, when and by whom comes from the activity log; what is held from the stock
snapshots and the stored sales. An owner can mark a day as not needed (closed, or no sales)."""

import json
import re
from collections import Counter
from datetime import date, datetime, timedelta

import db

from .compute import STORES
from .incentives import now_iso

KINDS = {"stock": "Closing stock", "sales": "CRO-wise sales"}
BAD = ("missing", "old", "wrong")
MARKS = "upload_marks"
STAMP = re.compile(r"^(20\d{2})(\d{2})(\d{2})\d{4}_")       # 202612221413_Closing Stock….xlsx
DAY = re.compile(r"20\d{2}-\d{2}-\d{2}")


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _uploads(conn, stores):
    """Report uploads from the activity log, oldest first, with the days each file covers if known."""
    out = []
    for r in conn.execute("SELECT a.at, a.target, a.details, a.actor, u.display_name AS who FROM audit_log a "
                          "LEFT JOIN users u ON u.id=a.actor WHERE a.action='stock.upload' ORDER BY a.id"):
        store, _, kind = r["target"].partition(":")
        if store not in stores or kind not in KINDS:
            continue
        try:
            det = json.loads(r["details"] or "{}") or {}
            at = datetime.fromisoformat(r["at"].replace("Z", "")[:19]) + timedelta(hours=5, minutes=30)
        except ValueError:
            continue
        name = str(det.get("file") or "")
        days = [_d(x) for x in DAY.findall(str(det.get("covers") or ""))]
        m = STAMP.match(name)
        if not days and kind == "stock" and m:
            days = [_d("-".join(m.groups()))]
        days = [x for x in days if x]
        out.append({"store": store, "kind": kind, "at": at, "day": at.date(), "file": name, "who": r["who"] or "",
                    "actor": r["actor"], "from": min(days) if days else None, "to": max(days) if days else None,
                    "stamped": bool(m), "copy_of": None})
    for i, u in enumerate(out):                 # the very same export, already uploaded for another store
        if u["stamped"]:
            u["copy_of"] = next((v["store"] for v in out[:i] if v["kind"] == u["kind"] and v["file"] == u["file"]
                                 and v["store"] != u["store"]), None)
    return out


def _stock(d, today, ups, held):
    mine = [u for u in ups if u["day"] == d]
    if mine:
        good = [u for u in mine if not (u["to"] and u["to"] < d - timedelta(days=1))]
        last = (good or mine)[-1]
        if last["copy_of"]:
            return {"state": "wrong", "up": last}
        return {"state": "ok" if good else "old", "up": last}
    if d in held:
        return {"state": "late", "up": next((u for u in ups if u["day"] > d), None)}
    return {"state": "due" if d == today else "missing"}


def _sales(d, today, ups, sold):
    if d == today:
        return {"state": "none"}
    cover = [u for u in ups if u["from"] and u["from"] <= d <= u["to"] and not u["copy_of"]]
    if cover:
        late = cover[0]["day"] > d + timedelta(days=1) and not any(
            u["day"] == d + timedelta(days=1) and not u["from"] for u in ups)
        return {"state": "late" if late else "ok", "up": cover[0], "count": sold.get(d, 0)}
    copied = [u for u in ups if u["copy_of"] and (
        u["from"] <= d <= u["to"] if u["from"] else u["day"] == d + timedelta(days=1))]
    if copied and d in sold:
        return {"state": "wrong", "up": copied[-1]}
    if d in sold:
        return {"state": "ok", "up": next((u for u in ups if u["day"] > d), None), "count": sold[d]}
    return {"state": "due" if d == today - timedelta(days=1) else "missing"}


def _attendance(conn, actor, days, now):
    """{day: how that person's day stands on the attendance calendar}, or {} if the login has no staff record."""
    from attendance import StoreData
    u = conn.execute("SELECT emp_store, emp_user_id FROM users WHERE id=?", (actor,)).fetchone()
    if not u or u["emp_user_id"] is None or not days:
        return {}
    say = {"A": "absent", "A*": "absent, leave asked for", "WO": "on weekly off", "CO": "on comp off",
           "L": "on leave", "HD": "at work, half day", "HL": "on half-day leave", "HLA": "on half-day leave"}
    try:
        data = StoreData(conn, u["emp_store"], min(days), max(days), now, user_ids=[u["emp_user_id"]])
        out = {}
        for d in days:
            c = data.cell(u["emp_user_id"], d)
            if c.code in say:
                out[d] = say[c.code]
            elif getattr(c, "first", None):
                out[d] = "at work"
        return out
    except Exception as e:  # noqa: BLE001 - extra information only; the record stands without it
        print(f"Upload record: no attendance for that person: {e!r}")
        return {}


def record(conn, stores, now, days=14, attendance=False):
    """The day-by-day record for these stores: {stores, days: [{day, cells}], missing, alignment}."""
    from . import service as svc
    today = now.date()
    first = today - timedelta(days=days - 1)
    names = {s["id"]: s["name"] for s in STORES}
    ups = _uploads(conn, stores)
    marks = svc.kv_get(conn, MARKS) or {}
    info = []
    grid = {d: {} for d in (today - timedelta(days=i) for i in range(days))}
    missing = []
    for st in stores:
        by = {k: [u for u in ups if u["store"] == st and u["kind"] == k] for k in KINDS}
        held = {_d(r["day"]) for r in conn.execute("SELECT day FROM stock_snapshots WHERE store=? AND day>=?",
                                                   (st, first.isoformat()))}
        sold = Counter(filter(None, (_d(r.get("date")) for r in (svc.read_report(conn, st, "sales") or {}).get("rows") or [])))
        recent = Counter((u["actor"], u["who"]) for u in ups if u["store"] == st and u["day"] >= first)
        who = recent.most_common(1)[0][0] if recent else None
        bad = []
        for kind in KINDS:
            start = by[kind][0]["day"] if by[kind] else None     # nothing is owed before the first upload
            for d in grid:
                if not start or d < start:
                    continue
                c = (_stock if kind == "stock" else _sales)(d, today, by[kind], held if kind == "stock" else sold)
                mark = marks.get(f"{st}:{kind}:{d.isoformat()}")
                if mark and c["state"] in BAD:
                    c = {"state": "excused", "mark": mark}
                if c.get("up") and c["up"]["copy_of"]:
                    c["copy_name"] = names[c["up"]["copy_of"]]
                grid[d][(st, kind)] = c
                if c["state"] in BAD:
                    bad.append({"day": d, "store": st, "store_name": names[st], "kind": kind, "label": KINDS[kind], **c})
        if attendance and who and bad:
            due = {(b["day"] + timedelta(days=1 if b["kind"] == "sales" else 0)) for b in bad}
            att = _attendance(conn, who[0], sorted(due), now)
            for b in bad:
                on = b["day"] + timedelta(days=1 if b["kind"] == "sales" else 0)
                b["who"], b["due"], b["att"] = who[1], on, att.get(on)
        missing += bad
        info.append({"id": st, "name": names[st], "missing": len(bad), "who": who[1] if who else None})
    missing.sort(key=lambda b: (-b["day"].toordinal(), stores.index(b["store"]), b["kind"] != "stock"))
    al = svc.kv_get(conn, "alignment") or {}
    ad = _d(al.get("date"))
    return {"stores": info, "days": [{"day": d, "cells": c} for d, c in grid.items()], "missing": missing,
            "alignment": {"date": ad, "age": (today - ad).days} if ad else None}


def mark(user, conn, form):
    """An owner says a day's report isn't needed, or takes that back. Returns an error, or None."""
    from . import service as svc
    st, kind, d = form.get("store"), form.get("kind"), _d(form.get("day"))
    if user["role"] != "owner":
        return "Only an owner can do this."
    if st not in {s["id"] for s in STORES} or kind not in KINDS or not d:
        return "Pick a store, a report and a day."
    marks = svc.kv_get(conn, MARKS) or {}
    key = f"{st}:{kind}:{d.isoformat()}"
    if form.get("undo"):
        marks.pop(key, None)
    else:
        marks[key] = {"by": user["display_name"], "at": now_iso(), "note": str(form.get("note") or "").strip()[:120]}
    svc.kv_set(conn, MARKS, marks)
    db.audit(conn, user["id"], "stock.upload_mark", key, {"undo": bool(form.get("undo")), "note": form.get("note") or ""})
    return None
