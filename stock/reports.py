"""What a saved report keeps, shared by the upload page and the Gmail import.
A port of lib/reports.js from titan-stock-health."""

import hashlib
import json
import math

from .jsnum import js_str, tidy

MAX_ROWS = 50000
KEEP = {
    "stock": ["sku", "desc", "brand", "qty", "ucp", "value"],
    "sales": ["sku", "date", "type", "brand", "brand_code", "cro", "qty", "mrp", "net"],
}


def pick(r, ks):
    o = {}
    for k in ks:
        v = r.get(k) if isinstance(r, dict) else None
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            o[k] = tidy(v) if math.isfinite(v) else 0
        elif v is None:
            o[k] = None
        else:
            o[k] = js_str(v)[:120]
    return o


def slim(kind, rows):
    return [pick(r, KEEP[kind]) for r in rows]


def rows_hash(rows):
    """Same rows in any order give the same hash, so a re-sent report is recognised as unchanged."""
    lines = sorted(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


SALES_KEEP_DAYS = 760      # about 25 months of CRO sales history per store
MAX_STORED = 150000        # rows of history kept per store, newest first


def merge_sales(prev_rows, new_rows):
    """Add a CRO sales file to the history already stored. The new file replaces every day it covers
    (so a re-sent or corrected day is replaced, not doubled); other days are kept. History older
    than SALES_KEEP_DAYS before the latest sale is dropped.
    Returns (rows, {"from", "to", "file_from", "file_to"})."""
    days = sorted({str(r.get("date") or "")[:10] for r in new_rows if r.get("date")})
    lo, hi = (days[0], days[-1]) if days else ("", "")
    keep = [r for r in prev_rows or []
            if not days or not r.get("date") or not (lo <= str(r["date"])[:10] <= hi)]
    rows = keep + list(new_rows)
    dated = sorted(str(r["date"])[:10] for r in rows if r.get("date"))
    if dated:
        from datetime import date, timedelta
        try:
            cutoff = (date.fromisoformat(dated[-1]) - timedelta(days=SALES_KEEP_DAYS)).isoformat()
            rows = [r for r in rows if not r.get("date") or str(r["date"])[:10] >= cutoff]
        except ValueError:
            pass
    if len(rows) > MAX_STORED:
        rows = sorted(rows, key=lambda r: str(r.get("date") or ""), reverse=True)[:MAX_STORED]
    dated = sorted(str(r["date"])[:10] for r in rows if r.get("date"))
    return rows, {"from": dated[0] if dated else "", "to": dated[-1] if dated else "", "file_from": lo, "file_to": hi}
