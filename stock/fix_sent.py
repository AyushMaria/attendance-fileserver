"""One-time correction (Dec 2026): approved orders nobody marked as emailed to Titan's CFA.

Orders are emailed the day they are approved. Some were marked later, or never, so their sent date is
wrong and stock that came in meanwhile was listed as an arrival with no order. This sets each sent
date to the approval, and matches those arrivals. Orders approved today are left alone: they may not
have gone yet. Arrivals marked as a likely transfer, or already reviewed, are left alone too."""

import copy
from datetime import datetime, timedelta

from . import order_service as S
from .compute import keys

DONE = "fix_sent_2026_12"
STATUSES = ("approved", "in_transit", "received", "closed")


def _day(iso):
    """The date in India of a stored time."""
    t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    return (t.replace(tzinfo=None) + timedelta(hours=5, minutes=30)).date().isoformat() if len(str(iso)) > 10 else str(iso)[:10]


def plan(conn, today=None):
    """(orders to save, arrivals list to save, report lines). Changes nothing."""
    svc = S._svc()
    today = today or S._today()
    arrivals = copy.deepcopy(svc.kv_get(conn, "arrivals") or [])
    changed, report = [], []
    rows = conn.execute("SELECT id FROM stock_orders WHERE status IN (?,?,?,?) ORDER BY id", STATUSES).fetchall()
    for row in rows:
        o = S._load(conn, row["id"])
        d = o["doc"]
        at = (d.get("decision") or {}).get("at")
        head = f"#{o['id']} {o['store']} proposal {d.get('quote_date')} {o['status']}"
        if not at:
            report.append(f"{head}: no approval date, left alone")
            continue
        ok_day = _day(at)
        sent = (d.get("sent") or {}).get("at")
        if sent and _day(sent) == ok_day:
            report.append(f"{head}: approved and sent {ok_day}, fine")
            continue
        if not sent and (o["status"] != "approved" or ok_day >= today):
            report.append(f"{head}: approved {ok_day}, not marked sent, left alone")
            continue
        was = _day(sent) if sent else None
        d["sent"] = {**(d.get("sent") or {"by": "App"}), "at": at, "corrected": True, **({"marked_at": sent} if sent else {})}
        S._event(o, None, f"Sent date corrected to the approval day, {ok_day}" + (f" (was {was})" if was else " (had not been marked as emailed)"))
        if o["status"] == "approved":
            o["status"] = "in_transit"
        found = _match(o, arrivals, ok_day) if o["status"] == "in_transit" else []
        if found:
            S._event(o, None, f"Matched {sum(q for *_, q in found):g} piece(s) that arrived before it was marked as sent")
            S._finish_if_done(o, None)
        changed.append(o)
        left = sum(S._remaining(o).values())
        rem = {k for i in S._remaining(o) for ln in d["lines"] if str(ln["i"]) == i for k in keys(ln["sku"])}
        skipped = [f"{x['sku']} x{x['qty']:g} on {x['date']} ({x.get('hint') or x.get('status')})" for x in arrivals
                   if x["store"] == o["store"] and x["date"] > ok_day and x["qty"] > 0 and rem & set(keys(x["sku"]))]
        report.append(f"{head}: approved {ok_day}, sent {was or 'never marked'} -> {ok_day}; now {o['status']}, "
                      f"{left:g} pcs to come; arrivals matched: "
                      + (", ".join(f"{sku} x{q:g} on {day}" for sku, day, q in found) or "none")
                      + (f"; not used: {', '.join(skipped)}" if skipped else ""))
    return changed, arrivals, report


def _match(o, arrivals, since):
    """Ticks unmatched arrivals after the approval day off this order's lines, earliest first."""
    d = o["doc"]
    lines = {str(ln["i"]): ln for ln in d["lines"]}
    recv = d.setdefault("received", {})
    found = []
    for a in sorted(arrivals, key=lambda a: a["date"]):
        if a["store"] != o["store"] or a.get("status") != "open" or a.get("hint") or a["date"] <= since:
            continue
        for i, need in S._remaining(o).items():
            if a["qty"] <= 0:
                break
            if i not in lines or not set(keys(lines[i]["sku"])) & set(keys(a["sku"])):
                continue
            take = min(a["qty"], need)
            recv[i] = (recv.get(i) or 0) + take
            d.setdefault("arrived", {}).setdefault(i, []).append([a["date"], take])
            a["qty"] -= take
            found.append((lines[i]["sku"], a["date"], take))
        if a["qty"] <= 0:
            a.update(status="matched", order=o["id"])
    return found


def run(conn, apply=False):
    svc = S._svc()
    if svc.kv_get(conn, DONE):
        return []
    conn.execute("BEGIN IMMEDIATE") if apply and not conn.in_transaction else None
    if apply and svc.kv_get(conn, DONE):      # the other worker got here first
        conn.rollback()
        return []
    changed, arrivals, report = plan(conn)
    if apply:
        for o in changed:
            S._save(conn, o)
        svc.kv_set(conn, "arrivals", arrivals)
        svc.kv_set(conn, DONE, {"at": S.now_iso(), "report": report})
        conn.commit()
    return report


APPLY = True       # listed first (28 Dec 2026) and checked; runs once, then the DONE mark stops it


def at_startup(path):
    import db
    conn = db.connect(path)
    try:
        for line in run(conn, APPLY):
            print(f"fix-sent {'done' if APPLY else 'plan'}: {line}", flush=True)
    except Exception as e:  # noqa: BLE001 - never stop the site starting
        conn.rollback()
        print(f"fix-sent failed, nothing changed: {e!r}", flush=True)
    finally:
        conn.close()
