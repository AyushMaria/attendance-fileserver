"""Stock history: what each store held, day by day, so speed can be measured on the shelf.

Every closing stock report the managers upload (or email) is kept as a small snapshot,
{design key: pieces}, one per store and report date, in stock_snapshots. Between two snapshots the
store is taken to hold what the earlier one showed, for up to MAX_GAP days; past that a day is not
covered, so a gap in uploads never counts as days on the shelf.

From that and the sales report:
  days_in     days the design was in the store (covered days with at least one piece)
  piece_days  pieces x days, summed over those days
  sold        pieces sold on days it was in the store, net of returns
  avg days on shelf = piece_days / sold   (how long a piece waits, on average, before it sells)
  shelf rate        = sold / days_in      (pieces a day while it is on display)
"""

import json
from datetime import date, timedelta

from .compute import keys

MAX_GAP = 10          # days a snapshot stands for when the next report is late


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _qty(rows):
    m = {}
    for r in rows or []:
        if not r.get("sku"):
            continue
        try:
            q = float(r.get("qty") or 0)
        except (TypeError, ValueError):
            continue
        k = keys(r["sku"])[0]
        m[k] = m.get(k, 0) + q
    return {k: q for k, q in m.items() if q > 0}


def record(conn, store, day, rows):
    """Keeps one closing stock report as that day's snapshot (a later report for the day replaces it)."""
    d = _d(day)
    if not d:
        return
    conn.execute("INSERT INTO stock_snapshots (store, day, doc) VALUES (?,?,?) "
                 "ON CONFLICT(store, day) DO UPDATE SET doc=excluded.doc",
                 (store, d.isoformat(), json.dumps(_qty(rows), separators=(",", ":"))))


def ensure(conn, svc, store):
    """Starts a store's history from the closing stock already on file, the first time it's needed."""
    if conn.execute("SELECT 1 FROM stock_snapshots WHERE store=? LIMIT 1", (store,)).fetchone():
        return
    doc = svc.read_report(conn, store, "stock") or {}
    if doc.get("rows"):
        record(conn, store, doc.get("reportDate") or doc.get("uploaded_at"), doc["rows"])
        conn.commit()


def snapshots(conn, store):
    return [(_d(r["day"]), json.loads(r["doc"])) for r in
            conn.execute("SELECT day, doc FROM stock_snapshots WHERE store=? ORDER BY day", (store,))]


def held_on(snaps, day):
    """{key: pieces} the store held on a day, or None if no snapshot covers it."""
    best = None
    for d, q in snaps:
        if d > day:
            break
        best = (d, q)
    if not best or (day - best[0]).days > MAX_GAP:
        return None
    return best[1]


def speed(snaps, sales_rows, until=None):
    """{key: {days_in, piece_days, sold}} over the covered days, plus how many days were covered."""
    if not snaps:
        return {}, 0
    start = snaps[0][0]
    end = until or max(snaps[-1][0], max((_d(r.get("date")) or start for r in sales_rows or []), default=start))
    sold_on = {}
    for r in sales_rows or []:
        d = _d(r.get("date"))
        if d and start <= d <= end and r.get("sku"):
            k = keys(r["sku"])[0]
            sold_on.setdefault(d, {})
            sold_on[d][k] = sold_on[d].get(k, 0) + float(r.get("qty") or 0)
    out, covered = {}, 0
    i, cur = 0, None
    day = start
    while day <= end:
        while i < len(snaps) and snaps[i][0] <= day:
            cur = snaps[i]
            i += 1
        if cur and (day - cur[0]).days <= MAX_GAP:
            covered += 1
            held = cur[1]
            for k, q in held.items():
                e = out.setdefault(k, {"days_in": 0, "piece_days": 0.0, "sold": 0.0})
                e["days_in"] += 1
                e["piece_days"] += q
            # A piece that sold that day was on the shelf: count it even if the snapshot is older.
            for k, q in (sold_on.get(day) or {}).items():
                e = out.setdefault(k, {"days_in": 0, "piece_days": 0.0, "sold": 0.0})
                if k not in held:
                    e["days_in"] += 1
                    e["piece_days"] += max(q, 0)
                e["sold"] += q
        day += timedelta(days=1)
    return out, covered


def stock_before(snaps, day):
    """Pieces of each design the store held just before a day (the latest snapshot before it)."""
    best = {}
    for d, q in snaps:
        if d >= day:
            break
        best = q
    return best
