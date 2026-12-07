"""Re-order suggestions: what each store should get more of, from Titan's buffer
report and the store's own sales.

How Titan replenishes: each SKU has a Buffer Size (target pieces in the store).
Titan's system sends what is short (buffer - in store - in transit), but only
for SKUs whose Validity_State is "Valid". A good seller whose buffer has lapsed
("Expired Invalid", "Newly Invalid") is not sent unless the store asks.

Quantities come from the store's own sales: enough for about a month at the
rate it sold over the last 30 or 90 days, never less than Titan's buffer.

Groups, for each SKU that needs stock:
  request   Selling here, short, and Titan won't send it by itself: ask Titan.
  raise     Titan sends it, but the buffer is smaller than a month of sales: ask for a bigger buffer.
  auto      Titan will send it (or it is on the way). Nothing to do.
  skip      Short of its buffer but not selling: don't chase it.
"""

import math
from datetime import date, timedelta

from .compute import FAST, STORES, buffer_index, find, is_watch, keys

COVER_DAYS = 30        # stock to hold: about a month of sales
SELLING_PIECES = 2
BULK_PIECES = 5       # this many of one SKU on one day, making up half its sales, looks like a bulk order
SLOW = {"Slow Seller", "Very Slow Seller", "No Consumption Stock Positive", "EOL", "No Stock"}
# Titan's brand codes as the buffer report writes them. The sales report's own names win where present.
BRANDS = {"TI": "TITAN", "RG": "Raga", "ED": "EDGE", "SO": "SONATA", "BR": "TOMMY HILFIGER", "XY": "XYLYS",
          "PL": "POLICE", "ZP": "ZOOP", "SP": "POZE", "FT": "FASTRACK WATCH", "FV": "VYB", "WN": "TITAN WEARABLES",
          "WK": "FASTRACK WEARABLES", "AK": "ANNE KLEIN", "NE": "NEBULA", "TF": "TITAN FRAGRANCES", "CL": "CLOCKY"}

GROUPS = [
    {"id": "request", "label": "Ask Titan for these", "note": "Selling well and short, but Titan's buffer for them has lapsed, so they won't be sent automatically."},
    {"id": "raise", "label": "Ask for a bigger buffer", "note": "Titan replenishes these, but only up to a buffer smaller than a month of your sales."},
    {"id": "auto", "label": "Titan is sending", "note": "Short of Titan's buffer and still valid, so Titan's system sends them. Check they arrive."},
    {"id": "skip", "label": "Don't chase", "note": "Below Titan's buffer but slow or not selling here. Leave them unless a customer asks."},
]


def _n(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _ymd(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _sales_index(rows):
    """Units sold per SKU key in the last 30 and 90 days of the report, net of returns."""
    dated = [(_ymd(r.get("date")), r) for r in rows or []]
    dated = [(d, r) for d, r in dated if d]
    if not dated:
        return {}, None, {}, {}
    last = max(d for d, _ in dated)
    brand_of = {}
    d30, d90 = last - timedelta(days=29), last - timedelta(days=89)
    s30, s90, mrp, names, days = {}, {}, {}, {}, {}
    for d, r in dated:
        q = _n(r.get("qty"))
        k = keys(r.get("sku"))[0]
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
    return {"s30": s30, "s90": s90, "brand": brand_of, "bulk": bulk}, last, mrp, names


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


def suggest(reports, store_ids):
    """reports as in compute(); store_ids: the stores this login may see."""
    items, stores = [], []
    for s in STORES:
        if s["id"] not in store_ids:
            continue
        rep = reports.get(s["id"]) or {}
        buf = (rep.get("buffer") or {}).get("rows") or []
        sales_idx, sales_to, mrp_idx, names = _sales_index((rep.get("sales") or {}).get("rows"))
        stock_idx = _stock_index((rep.get("stock") or {}).get("rows"))
        has_fields = any("buffer" in r for r in buf[:50])
        info = {"id": s["id"], "name": s["name"], "has_buffer": bool(buf), "has_fields": has_fields,
                "buffer_date": (rep.get("buffer") or {}).get("uploaded_at") or "",
                "sales_through": sales_to.isoformat() if sales_to else "", "has_sales": bool(sales_idx)}
        stores.append(info)
        if not has_fields:
            continue

        seen = set()
        for b in buf:
            sku = b.get("sku")
            seen.update(keys(sku))
            item = _item(s, b, sku, sales_idx, stock_idx, mrp_idx, names)
            if item:
                items.append(item)

        # Selling here but missing from Titan's buffer list altogether, and out of stock or nearly.
        if sales_idx:
            for k, q90 in sales_idx["s90"].items():
                if k in seen or q90 < SELLING_PIECES:
                    continue
                st = stock_idx.get(k) or {}
                on_hand = _n(st.get("qty"))
                bulk = sales_idx["bulk"].get(k, 0)
                s30 = _n(sales_idx["s30"].get(k))
                if bulk and q90 - bulk < SELLING_PIECES:
                    continue   # one bulk order, no steady sales: nothing to re-order
                rate = max(max(s30 - bulk, 0) / 30, (q90 - bulk) / 90)
                target = max(1, math.ceil(rate * COVER_DAYS - 1e-9))
                need = target - on_hand
                if need <= 0:
                    continue
                mrp = (st.get("value", 0) / on_hand) if on_hand else mrp_idx.get(k, 0)
                items.append({
                    "store": s["name"], "sku": k, "desc": st.get("desc") or "",
                    "brand": st.get("brand") or sales_idx["brand"].get(k, ""),
                    "band": "", "status": "Not on Titan's buffer list", "validity": "", "buffer": 0, "site": on_hand,
                    "transit": 0, "gap": 0, "sold30": _n(sales_idx["s30"].get(k)), "sold90": q90,
                    "rate30": round(rate * 30, 1), "target": target, "suggest": need, "mrp": mrp, "value": need * mrp,
                    "watch": is_watch("", st.get("brand") or sales_idx["brand"].get(k, "")), "group": "request",
                    "reason": f"Sold {q90:g} in 90 days but not on Titan's buffer list, so Titan won't send it."
                              + (f" {bulk:g} went on one day (bulk order?), left out of the quantity." if bulk else ""),
                })
    order = {g["id"]: i for i, g in enumerate(GROUPS)}
    items.sort(key=lambda x: (order[x["group"]], -x["rate30"], -x["value"]))
    return {"groups": GROUPS, "stores": stores, "items": items, "cover_days": COVER_DAYS}


def _item(s, b, sku, sales_idx, stock_idx, mrp_idx, names):
    buffer_, site, transit = _n(b.get("buffer")), _n(b.get("site")), _n(b.get("transit"))
    gap = buffer_ - site - transit
    status, validity = b.get("status") or "", b.get("validity") or ""
    sold30, sold90 = _sold(sales_idx, sku, "s30"), _sold(sales_idx, sku, "s90")
    # Pieces a day, from the store's own sales. Titan's Sale Rate runs far higher than what the
    # store actually sells, so it is used only when there is no sales report.
    bulk = max((sales_idx["bulk"].get(k, 0) for k in keys(sku)), default=0) if sales_idx else 0
    if bulk:   # leave a one-day bulk order out of the selling rate
        sold30, sold90 = max(sold30 - bulk, 0), max(sold90 - bulk, 0)
    rate = max(sold30 / 30, sold90 / 90) if sales_idx else _n(b.get("sale_rate"))
    month = math.ceil(rate * COVER_DAYS - 1e-9) if rate > 0 else 0
    target = max(buffer_, month)
    need = target - site - transit
    if gap <= 0 and need <= 0:
        return None
    # Selling here: sold twice in 90 days, or once and Titan rates it a good seller.
    selling = (sold90 >= SELLING_PIECES or (status in FAST and sold90 >= 1)) if sales_idx else status in FAST
    valid = validity == "Valid"
    if selling and need > 0 and not valid:
        group = "request"
        reason = f"Buffer {validity.lower() or 'not set'}: Titan won't send it automatically."
    elif selling and valid and month > buffer_ and need > 0:
        group = "raise"
        reason = f"Titan's buffer is {buffer_:g}; you sell about {month} a month."
    elif valid and gap > 0:
        group = "auto"
        reason = f"{transit:g} on the way." if transit > 0 else f"Titan should send {gap:g} to reach its buffer of {buffer_:g}."
        need = gap
    elif gap > 0 and (status in SLOW or not selling):
        group = "skip"
        reason = f"{status or 'Not rated'}, {sold90:g} sold in 90 days."
        need = gap
    else:
        return None
    if bulk:
        reason += f" Left out {bulk:g} sold on one day (bulk order?)."
        sold30, sold90 = _sold(sales_idx, sku, "s30"), _sold(sales_idx, sku, "s90")
    st = _lookup(stock_idx, sku)
    mrp = (st["value"] / st["qty"]) if st and st["qty"] else next((mrp_idx[k] for k in keys(sku) if k in mrp_idx), 0)
    code = b.get("brand") or ""
    brand = (st or {}).get("brand") or names.get(code) or BRANDS.get(code, code)
    return {
        "store": s["name"], "sku": sku, "desc": b.get("desc") or (st or {}).get("desc") or "", "brand": brand,
        "band": b.get("band") or "", "status": status or "Not rated", "validity": validity, "buffer": buffer_,
        "site": site, "transit": transit, "gap": max(gap, 0), "sold30": sold30, "sold90": sold90,
        "rate30": round(rate * COVER_DAYS, 1), "target": target, "suggest": need, "mrp": mrp, "value": need * mrp,
        "watch": is_watch(code, brand), "group": group, "reason": reason,
    }
