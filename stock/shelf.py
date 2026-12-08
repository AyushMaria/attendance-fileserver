"""How long a watch sat on the shelf before it last sold.

No report says when a piece arrived, but each weekly alignment report (and the old buffer
reports) gives the shelf age of every design in each store. From those we keep a small log per
store and design: when a piece was seen and the arrival date its age implies
(report date - shelf age). A sale's age is then the sale date minus the arrival of the piece the
reports saw on the shelf before it. A piece that came in and sold between two reports was never
seen, so its age stays unknown.

Kept in stock_kv as "shelf_log": {store: {design key: [[first seen, last seen, arrival], ...]}}.
"""

from datetime import date, timedelta

from .compute import keys

KEEP = 8          # observations kept per design


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def record(log, store, report_date, rows):
    """Adds one report's shelf ages to the log. rows: dicts with sku, site and shelf_age."""
    seen = _d(report_date)
    if not seen:
        return log
    st = log.setdefault(store, {})
    for r in rows or []:
        age = r.get("shelf_age")
        if age is None or not (r.get("site") or 0) > 0:
            continue
        try:
            arrival = (seen - timedelta(days=int(age))).isoformat()
        except (TypeError, ValueError, OverflowError):
            continue
        k = keys(r.get("sku"))[0]
        entries = st.setdefault(k, [])
        # The same piece seen again: its arrival date holds (allow a day either way for rounding).
        same = next((e for e in entries if abs((_d(e[2]) - _d(arrival)).days) <= 1), None)
        if same:
            same[0] = min(same[0], seen.isoformat())
            same[1] = max(same[1], seen.isoformat())
        else:
            entries.append([seen.isoformat(), seen.isoformat(), arrival])
            entries.sort(key=lambda e: e[1])
            del entries[:-KEEP]
    return log


def age_at_sale(entries, sale_date):
    """Days the piece had been on the shelf when it sold on sale_date, or None if no report saw it."""
    sold = _d(sale_date)
    if not sold or not entries:
        return None
    fits = [e for e in entries if _d(e[2]) <= sold and _d(e[0]) <= sold]
    if not fits:
        return None
    best = max(fits, key=lambda e: e[1])
    return (sold - _d(best[2])).days


def ensure(conn, svc):
    """The log, started from the reports already stored the first time it is needed."""
    log = svc.kv_get(conn, "shelf_log")
    if log is not None:
        return log
    log = {}
    for row in conn.execute("SELECT store, kind, doc FROM stock_reports WHERE kind='buffer'"):
        import json
        d = json.loads(row["doc"])
        record(log, row["store"], d.get("reportDate") or d.get("uploaded_at"), d.get("rows"))
    al = svc.kv_get(conn, "alignment") or {}
    for store, s in (al.get("stores") or {}).items():
        record(log, store, al.get("date"), s.get("rows"))
    svc.kv_set(conn, "shelf_log", log)
    conn.commit()
    return log


def add_alignment(conn, svc, alignment):
    log = ensure(conn, svc)
    for store, s in (alignment.get("stores") or {}).items():
        record(log, store, alignment.get("date"), s.get("rows"))
    svc.kv_set(conn, "shelf_log", log)
