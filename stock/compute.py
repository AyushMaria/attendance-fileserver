"""Joins each store's closing stock to its shelf ages (from the weekly alignment report) and shapes
the rows the dashboard draws. Started as a port of lib/compute.js from titan-stock-health."""

import re

from .jsnum import truthy

STORES = [
    {"id": "nirala", "name": "Titan Nirala", "code": "WTLMW"},
    {"id": "mall", "name": "Titan Mall", "code": "WTAMW"},
    {"id": "fastrack", "name": "Fastrack Store", "code": ""},
]
STORE_IDS = [s["id"] for s in STORES]
KINDS = ["stock", "sales"]


def store(store_id):
    return next((s for s in STORES if s["id"] == store_id), None)


def norm(s):
    return re.sub(r"\s+", "", str(s) if truthy(s) else "").upper()


def keys(sku):
    """Titan writes the same design with a two-letter batch prefix (NM, NT, NU,
    NE...) and sometimes a trailing W/K/F/A/C/P variant letter. These keys line
    the two reports up."""
    c = norm(sku)
    if len(c) >= 8 and re.match(r"^N[A-Z]", c):
        c = c[2:]
    out = [c]
    if re.search(r"\d[WKFACP]$", c):
        out.append(c[:-1])
    return out


FAST = {"Very Fast Seller", "Fast Seller", "Medium Seller"}
# Fragrance, clocks, accessories, packaging, gift cards, freebies, belts, wallets, straps, earbuds.
NON_WATCH = {"TF", "CL", "SF", "VM", "PK", "GP", "GC", "BT", "WT", "FB", "FE"}
NON_WATCH_NAMES = re.compile(r"FRAGRANCE|CLOCKY|SUPERFIBRE|PACKAGING|SPINNER|TEES|SKINN|GIFT|BELT|WALLET|STRAP|HEARABLE",
                             re.I)


def is_watch(brand_code, brand):
    return brand_code not in NON_WATCH and not NON_WATCH_NAMES.search(str(brand) if truthy(brand) else "")


def bucket(age):
    if age is None:
        return "Age unknown"
    if age <= 90:
        return "0–3 M"
    if age <= 180:
        return "3–6 M"
    if age <= 365:
        return "6–12 M"
    return "12+ M"


def age_index(buf):
    m = {}
    for r in buf or []:
        m["=" + norm(r.get("sku"))] = r
    for r in buf or []:
        for k in keys(r.get("sku")):
            prev = m.get(k)
            # Prefer the row that actually holds stock at the store.
            if not prev or (_n(prev.get("site")) <= 0 and _n(r.get("site")) > 0):
                m[k] = r
    return m


def find(idx, sku):
    e = idx.get("=" + norm(sku))
    if e:
        return e
    for k in keys(sku):
        r = idx.get(k)
        if r:
            return r
    return None


def _n(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _rows(reports, store_id, kind):
    return ((reports.get(store_id) or {}).get(kind) or {}).get("rows")


def _qty_index(rows):
    """Pieces in a store's closing stock, by design (batch prefix and variant letter ignored)."""
    m = {}
    for r in rows or []:
        q = _n(r.get("qty"))
        if q:
            k = keys(r.get("sku"))[0]
            m[k] = m.get(k, 0) + q
    return m


def _room(store_id, ob, sku, on_hand, room_left):
    """What the other store already holds of a design and how many more it needs to reach Titan's buffer.
    Returns (pieces in store, pieces on the way, buffer, room key, pieces to send)."""
    ks = keys(sku)
    held = on_hand.get(store_id) or {}
    if held:   # the closing stock is the latest count; without it, Titan's figure from the alignment report
        have_qty = next((held[k] for k in ks if k in held), 0)
    else:
        have_qty = max(_n(ob.get("site")), 0)
    transit = max(_n(ob.get("transit")), 0)
    buf = max(_n(ob.get("buffer")), 0)
    key = (store_id, ks[0])
    if key not in room_left:
        # No buffer from Titan: send one only if the store has none at all.
        room_left[key] = max(buf - have_qty - transit, 0) if buf else (1 if have_qty + transit == 0 else 0)
    return have_qty, transit, buf, key, room_left[key]


def compute(reports):
    """reports: {store_id: {stock?: {rows, ...}, sales?: {...}, ages?: {...}}}
    ages: that store's rows from the weekly alignment report (service.load_reports adds them)."""
    idx = {s["id"]: age_index(_rows(reports, s["id"], "ages")) for s in STORES}
    on_hand = {s["id"]: _qty_index(_rows(reports, s["id"], "stock")) for s in STORES}
    room_left = {}   # (store id, design) -> pieces still needed to reach the buffer, shared by every suggestion
    stock = []
    for s in STORES:
        st = _rows(reports, s["id"], "stock")
        if not st:
            continue
        has_ages = bool((reports.get(s["id"]) or {}).get("ages"))
        for r in st:
            qty_all = r.get("qty")
            if not truthy(qty_all):
                continue
            b = find(idx[s["id"]], r.get("sku")) if has_ages else None
            age0 = b.get("shelf_age") if b else None
            # Pieces Titan's report still shows in transit have just arrived: count them at 0 days.
            fresh = min(qty_all, max(0, qty_all - max(0, _n(b.get("site"))))) if b and age0 is not None else 0
            if 0 < fresh < qty_all:
                parts = [(qty_all - fresh, age0), (fresh, 0)]
            else:
                parts = [(qty_all, 0 if fresh > 0 else age0)]
            for qty, age in parts:
                transfer, other_store_status, to_store = False, "", ""
                move = {"other_store_qty": None, "other_store_transit": None, "other_store_buffer": None,
                        "move": "", "move_qty": 0}
                if age is not None and age > 180:
                    choices = []
                    for o in STORES:
                        if o["id"] == s["id"] or not (reports.get(o["id"]) or {}).get("ages"):
                            continue
                        ob = find(idx[o["id"]], r.get("sku"))
                        if ob and ob.get("status") in FAST:
                            choices.append((o, ob, _room(o["id"], ob, r.get("sku"), on_hand, room_left)))
                    if choices:
                        # Prefer a store whose buffer still has room; otherwise the first one selling it well.
                        o, ob, (have_qty, transit, buf, key, room) = next((c for c in choices if c[2][4] > 0), choices[0])
                        transfer, other_store_status, to_store = True, ob.get("status"), o["name"]
                        send = min(qty, room)
                        if send > 0:
                            room_left[key] = room - send
                        move = {"other_store_qty": have_qty, "other_store_transit": transit,
                                "other_store_buffer": buf, "move": "now" if send > 0 else "later", "move_qty": send}
                value = (_n(r.get("value")) * qty) / qty_all if qty_all else 0
                stock.append({
                    "store": s["name"], "sku": r.get("sku"), "desc": r.get("desc"), "brand": r.get("brand"),
                    "qty": qty, "value": value, "shelf_age": age, "bucket": bucket(age),
                    "status": (b.get("status") or "Not rated") if b else "Not in Titan's report",
                    "best_buy": (b.get("best_buy") or "NORMAL") if b else "NORMAL",
                    "transfer": transfer, "to_store": to_store, "other_store_status": other_store_status, **move,
                })
    sales = []
    for s in STORES:
        rows = _rows(reports, s["id"], "sales")
        if not rows:
            continue
        for r in rows:
            watch = is_watch(r.get("brand_code"), r.get("brand"))
            sales.append({"store": s["name"], "date": r.get("date"), "cro": r.get("cro") or "Unknown",
                          "brand": r.get("brand"), "category": "Watch" if watch else "Other",
                          "qty": r.get("qty"), "net": r.get("net"), "type": r.get("type")})
    files = []
    for s in STORES:
        for k in KINDS + ["ages"]:
            f = (reports.get(s["id"]) or {}).get(k) or {}
            files.append({"store": s["name"], "kind": "alignment" if k == "ages" else k,
                          "uploaded_at": f.get("uploaded_at") or None,
                          "report_date": f.get("reportDate") or "", "rows": len(f.get("rows") or []),
                          "filename": f.get("filename") or "", "store_code": f.get("storeCode") or "",
                          "by": f.get("by") or ""})
    matched = {}
    for s in STORES:
        mine = [x for x in stock if x["store"] == s["name"]]
        tot = 0
        for x in mine:
            tot += x["value"]
        m = 0
        for x in mine:
            if x["shelf_age"] is not None:
                m += x["value"]
        if mine:
            matched[s["name"]] = m / tot if tot else 0
    return {"stock": stock, "sales": sales, "files": files, "matched": matched}
