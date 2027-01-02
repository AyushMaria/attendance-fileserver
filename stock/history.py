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


# ---- how long each piece sat ----------------------------------------------------------------

def sitting(snaps, sales_rows, skus):
    """{sku: how long its pieces sat, from our own closing stock and sales files alone}.

    Pieces are followed from one closing stock to the next. One that appears is new that day; one that
    sells, or leaves without a sale, is taken to be the oldest. A piece already there in the first
    closing stock came on an unknown earlier day, so its days are a minimum ("least").
      since  first closing stock on record          asof  latest closing stock on record
      held   pieces there now, oldest first: [{"from", "days", "least"}]
      sold   pieces sold since the records began, oldest sale first: [{"on", "days", "least"}]
      left   the last piece that went without a sale (transfer, return to Titan): same as sold, or None
    """
    if not snaps:
        return {}
    first, last = snaps[0][0], snaps[-1][0]
    wanted = {}
    for sku in skus:
        ks = keys(sku)
        wanted[sku] = next((k for k in ks if any(k in q for _, q in snaps)), ks[0])
    sales = {k: [] for k in wanted.values()}
    for r in sales_rows or []:
        d = _d(r.get("date"))
        if d and d > first and r.get("sku"):
            k = keys(r["sku"])[0]
            if k in sales:
                sales[k].append((d, int(round(float(r.get("qty") or 0)))))

    def follow(k):
        lots = [(first, True)] * int(round(snaps[0][1].get(k, 0)))      # (came on, unknown earlier day)
        sold, left = [], None
        moves = sorted(sales[k])

        def sell(until):
            while moves and (until is None or moves[0][0] <= until):
                day, q = moves.pop(0)
                for _ in range(max(q, 0)):
                    came, least = lots.pop(0) if lots else (day, False)  # came and sold between two files
                    sold.append({"on": day, "days": (day - came).days, "least": least, "_lot": (came, least)})
                for _ in range(max(-q, 0)):                              # a return: that piece is back
                    lots.insert(0, sold.pop()["_lot"] if sold else (day, False))

        for day, q in snaps[1:]:
            sell(day)
            have = int(round(q.get(k, 0)))
            while len(lots) > have:
                came, least = lots.pop(0)
                left = {"on": day, "days": (day - came).days, "least": least}
            lots.extend([(day, False)] * (have - len(lots)))
        sell(None)
        return {"since": first.isoformat(), "asof": last.isoformat(),
                "held": [{"from": c.isoformat(), "days": max((last - c).days, 0), "least": x} for c, x in lots],
                "sold": [{"on": s["on"].isoformat(), "days": s["days"], "least": s["least"]} for s in sold],
                "left": {**left, "on": left["on"].isoformat()} if left else None}

    done = {k: follow(k) for k in set(wanted.values())}
    return {sku: done[k] for sku, k in wanted.items()}


def _day(iso):
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b %Y}"


def sitting_note(s, last_sold=None):
    """What to say about it: {"head", "text", "days", "tone"}. tone: long (90+ days), known or unknown."""
    if not s:
        return {"head": "Sitting time not known", "text": "No closing stock on record for this store yet.",
                "days": None, "tone": "unknown"}

    def n(x):
        return f"{'at least ' if x['least'] else ''}{x['days']} day{'' if x['days'] == 1 else 's'}"

    since = _day(s["since"])
    if s["held"]:
        old, pcs = s["held"][0], len(s["held"])
        head = f"Sitting {n(old)}" if pcs == 1 else f"{pcs} in store, oldest sitting {n(old)}"
        text = (f"In store since our first closing stock, {since}" if old["least"]
                else f"First seen in the closing stock of {_day(old['from'])}")
        if s["sold"]:
            text += f". {len(s['sold'])} sold since {since}, the last on {_day(s['sold'][-1]['on'])} after {n(s['sold'][-1])}"
        elif last_sold:
            text += f". Last sale here {_day(last_sold)}"
        return {"head": head, "text": text + ".", "days": old["days"],
                "tone": "long" if old["days"] >= 90 else "known"}
    gone = s["left"]
    if s["sold"] and not (gone and gone["on"] > s["sold"][-1]["on"]):
        x = s["sold"][-1]
        more = ""
        if len(s["sold"]) > 1:
            avg = round(sum(y["days"] for y in s["sold"]) / len(s["sold"]))
            least = "at least " if any(y["least"] for y in s["sold"]) else ""
            more = f" {len(s['sold'])} sold since {since}, after {least}{avg} days on average."
        return {"head": f"Sat {n(x)} before it sold", "text": f"Sold on {_day(x['on'])}.{more}", "days": x["days"],
                "tone": "long" if x["days"] >= 90 else "known"}
    if gone:
        return {"head": f"Sat {n(gone)}, then left without a sale",
                "text": f"Gone by the closing stock of {_day(gone['on'])}: a transfer, or sent back to Titan.",
                "days": gone["days"], "tone": "long" if gone["days"] >= 90 else "known"}
    return {"head": "Sitting time not known", "text": f"Not in any closing stock since our records began, {since}.",
            "days": None, "tone": "unknown"}
