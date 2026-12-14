"""Shared helpers for sales and stock reports: units sold per design over the last 30 and 90 days
(leaving out one-day bulk orders), stock per design, and Titan's brand codes."""

import re
from datetime import date, timedelta

from .compute import is_watch, keys

BULK_PIECES = 5       # this many of one SKU on one day, making up half its sales, looks like a bulk order

# Titan's brand codes. The sales report's own names win where present.
BRANDS = {"TI": "TITAN", "RG": "Raga", "ED": "EDGE", "SO": "SONATA", "BR": "TOMMY HILFIGER", "XY": "XYLYS",
          "PL": "POLICE", "ZP": "ZOOP", "SP": "POZE", "FT": "FASTRACK WATCH", "FV": "VYB", "WN": "TITAN WEARABLES",
          "WK": "FASTRACK WEARABLES", "AK": "ANNE KLEIN", "NE": "NEBULA", "TF": "TITAN FRAGRANCES", "CL": "CLOCKY"}


def _n(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _ymd(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def family(key):
    """'1843SL02' -> '1843': the case number that every strap and dial version of a design shares."""
    m = re.match(r"^([A-Z]*\d+)", str(key or ""))
    return m.group(1) if m else str(key or "")


def _sales_index(rows):
    """Units sold per SKU key in the last 30 and 90 days of the report, net of returns. Also the last
    12 months: pieces per design (s365), months with a sale (months12), and pieces per family
    (fam365) and per brand of watch (brand365, with the store's total in watch365)."""
    dated = [(_ymd(r.get("date")), r) for r in rows or []]
    dated = [(d, r) for d, r in dated if d]
    if not dated:
        return {}, None, {}, {}
    last = max(d for d, _ in dated)
    brand_of = {}
    d30, d90 = last - timedelta(days=29), last - timedelta(days=89)
    s30, s90, mrp, names, days = {}, {}, {}, {}, {}
    total, last_sold = {}, {}      # over the whole stored history, for new and restocked designs
    d365 = last - timedelta(days=364)
    s365, month_set, fam365, brand365, watch365 = {}, {}, {}, {}, 0.0
    for d, r in dated:
        q = _n(r.get("qty"))
        k = keys(r.get("sku"))[0]
        if d >= d365:
            s365[k] = s365.get(k, 0) + q
            if q > 0:
                month_set.setdefault(k, set()).add((d.year, d.month))
            if is_watch(r.get("brand_code"), r.get("brand")):
                fam365[family(k)] = fam365.get(family(k), 0) + q
                b = str(r.get("brand") or "").upper()
                brand365[b] = brand365.get(b, 0) + q
                watch365 += q
        total[k] = total.get(k, 0) + q
        if q > 0 and (k not in last_sold or d > last_sold[k]):
            last_sold[k] = d
        if r.get("brand_code") and r.get("brand"):
            names[r["brand_code"]] = r["brand"]
        if _n(r.get("mrp")) > 0:
            mrp[k] = _n(r.get("mrp"))
        if r.get("brand"):
            brand_of[k] = r["brand"]
        if d >= d90:
            s90[k] = s90.get(k, 0) + q
            dk = days.setdefault(k, {})
            dk[d] = dk.get(d, 0) + q
            if d >= d30:
                s30[k] = s30.get(k, 0) + q
    # A single day with many pieces of one SKU is usually a bulk or corporate order, not shelf demand.
    bulk = {}
    for k, dk in days.items():
        top = max(dk.values())
        if top >= BULK_PIECES and top * 2 >= s90.get(k, 0):
            bulk[k] = top
    return {"s30": s30, "s90": s90, "brand": brand_of, "bulk": bulk, "total": total, "last_sold": last_sold,
            "s365": s365, "months12": {k: len(v) for k, v in month_set.items()},
            "fam365": fam365, "brand365": brand365, "watch365": watch365,
            "first": min(d for d, _ in dated), "last": last}, last, mrp, names


def _sold(idx, sku, which):
    if not idx:
        return 0.0
    return max((idx[which].get(k, 0) for k in keys(sku)), default=0)


def _stock_index(rows):
    m = {}
    for r in rows or []:
        q = _n(r.get("qty"))
        for k in keys(r.get("sku")):
            e = m.setdefault(k, {"qty": 0.0, "value": 0.0, "brand": r.get("brand"), "desc": r.get("desc")})
            e["qty"] += q
            e["value"] += _n(r.get("value"))
    return m


def _lookup(m, sku):
    for k in keys(sku):
        if k in m:
            return m[k]
    return None
