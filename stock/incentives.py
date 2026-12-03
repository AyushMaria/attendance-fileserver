"""Franchise incentive schemes (set by the owners, not Titan): rules, eligibility
and payouts. A line-for-line port of lib/incentives.js from titan-stock-health."""

import math
import re
import time
from datetime import datetime, timezone

from .compute import STORES, buffer_index, compute, find, is_watch, keys
from .jsnum import js_number, js_str, tidy, truthy

KINDS = ["seasonal", "ageing", "custom"]
STATUSES = ["active", "draft", "ended"]
# Titan's verdicts a scheme can target, plus Titan's own discount approval.
TITAN_FLAGS = ["EOL", "Very Slow Seller", "Slow Seller", "No Consumption Stock Positive", "Best Buy approved"]

# The Diwali 2026 scheme, shown until the owner saves schemes of their own.
DEFAULT_SCHEMES = [{
    "id": "diwali-2026", "name": "Diwali 2026", "kind": "seasonal", "status": "ended",
    "stores": ["nirala", "mall"], "start": "2026-11-07", "end": "2026-11-12",
    "rules": {"watches": "all", "min_days": None, "brands": [], "skus": [], "titan": []},
    "payout": {"mode": "slab", "slabs": [{"from": 0, "amount": 25}, {"from": 5000, "amount": 50},
                                         {"from": 10000, "amount": 100}, {"from": 20000, "amount": 200}],
               "percent": 0, "flat": 0, "top_bonus": 500},
    "snapshot": None,
    "notes": "Per watch by MRP bracket, plus ₹500 for the top seller in each store. Approved by the director.",
}]


def now_iso():
    """new Date().toISOString()"""
    t = datetime.now(timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _ymd(s):
    s = js_str(s) if truthy(s) else ""
    return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else ""


def _clamp(v, lo, hi):
    n = js_number(v)
    return tidy(min(hi, max(lo, n))) if math.isfinite(n) else 0


def _clean_list(a, n=200):
    out = []
    for x in a if isinstance(a, list) else []:
        t = (js_str(x) if truthy(x) else "").strip()[:60]
        if t:
            out.append(t)
    return out[:n]


def _base36(n):
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while n:
        n, r = divmod(n, 36)
        s = digits[r] + s
    return s or "0"


def clean_scheme(x, prev=None):
    """Checks and tidies a scheme sent from the editor. Returns (scheme, None) or (None, error)."""
    x = x if isinstance(x, dict) else {}
    name = (js_str(x.get("name")) if truthy(x.get("name")) else "").strip()[:80]
    if not name:
        return None, "Give the scheme a name."
    start, end = _ymd(x.get("start")), _ymd(x.get("end"))
    if not start or not end:
        return None, "Pick a start and end date."
    if end < start:
        return None, "The end date is before the start date."
    stores = [s for s in _clean_list(x.get("stores")) if any(t["id"] == s for t in STORES)]
    if not stores:
        return None, "Pick at least one store."
    r = x.get("rules") if isinstance(x.get("rules"), dict) else {}
    watches = "filtered" if r.get("watches") == "filtered" else "all"
    min_days = None if r.get("min_days") in ("", None) else _clamp(r.get("min_days"), 1, 3650)
    filtered = watches == "filtered"
    raw_skus = r.get("skus")
    if isinstance(raw_skus, list):
        sku_text = "\n".join("" if v is None else js_str(v) for v in raw_skus)
    else:
        sku_text = js_str(raw_skus) if truthy(raw_skus) else ""
    rules = {
        "watches": watches, "min_days": min_days if filtered else None,
        "brands": _clean_list(r.get("brands"), 60) if filtered else [],
        "skus": _clean_list(re.split(r"[\s,;]+", sku_text), 2000) if filtered else [],
        "titan": [t for t in _clean_list(r.get("titan")) if t in TITAN_FLAGS] if filtered else [],
    }
    if filtered and not rules["min_days"] and not rules["brands"] and not rules["skus"] and not rules["titan"]:
        return None, 'Choose at least one rule for eligible watches, or pick "Every watch".'
    p = x.get("payout") if isinstance(x.get("payout"), dict) else {}
    mode = p.get("mode") if p.get("mode") in ("slab", "percent", "flat") else "slab"
    slabs = [{"from": _clamp(s.get("from"), 0, 1e8), "amount": _clamp(s.get("amount"), 0, 1e6)}
             for s in (p.get("slabs") if isinstance(p.get("slabs"), list) else []) if isinstance(s, dict)]
    slabs = sorted(slabs, key=lambda s: s["from"])[:12]
    if mode == "slab" and not slabs:
        return None, "Add at least one price bracket."
    payout = {"mode": mode, "slabs": slabs, "percent": _clamp(p.get("percent"), 0, 100),
              "flat": _clamp(p.get("flat"), 0, 1e6), "top_bonus": _clamp(p.get("top_bonus"), 0, 1e6)}
    sid = (prev or {}).get("id") or re.sub(r"[^a-z0-9-]", "", js_str(x.get("id")) if truthy(x.get("id")) else "",
                                           flags=re.I)[:40] or f"s-{_base36(int(time.time() * 1000))}"
    return {
        "id": sid, "name": name, "kind": x.get("kind") if x.get("kind") in KINDS else "custom",
        "status": x.get("status") if x.get("status") in STATUSES else "draft",
        "stores": stores, "start": start, "end": end, "rules": rules, "payout": payout,
        "notes": (js_str(x.get("notes")) if truthy(x.get("notes")) else "")[:600],
        "snapshot": (prev or {}).get("snapshot") or None, "updated_at": now_iso(),
    }, None


def take_snapshot(scheme, reports):
    """For "on the shelf N+ days" rules: freeze which SKUs qualified when the scheme
    was set up, so a watch that sells mid-scheme still counts, and new arrivals
    don't creep in."""
    days = scheme["rules"].get("min_days")
    if not days:
        return None
    stock = compute(reports)["stock"]
    out = {"taken_at": now_iso(), "min_days": days, "skus": {}}
    for s in STORES:
        if s["id"] not in scheme["stores"]:
            continue
        seen = {}
        for r in stock:
            if r["store"] == s["name"] and r["shelf_age"] is not None and r["shelf_age"] >= days:
                seen.setdefault(r["sku"], True)
        out["skus"][s["id"]] = list(seen)
    return out


def _key_set(lst):
    k = set()
    for x in lst or []:
        k.update(keys(x))
    return k


def _hit(st, sku):
    return any(k in st for k in keys(sku))


def earn_per_piece(payout, mrp, net):
    if payout["mode"] == "percent":
        return (net * payout["percent"]) / 100
    if payout["mode"] == "flat":
        return payout["flat"]
    amt = 0
    for s in payout["slabs"]:
        if mrp >= s["from"]:
            amt = s["amount"]
    return amt


def _matcher(scheme, store_id, buf_idx):
    """One matcher per store: is this SKU (of this brand) eligible under the scheme's rules?"""
    r = scheme["rules"]
    if r.get("watches") == "all":
        return lambda sku, brand, brand_code: is_watch(brand_code, brand)
    snap_skus = ((scheme.get("snapshot") or {}).get("skus") or {}).get(store_id)
    snap = _key_set(snap_skus) if r.get("min_days") and snap_skus else None
    skus = _key_set(r["skus"]) if r.get("skus") else None
    brands = {b.upper() for b in r["brands"]} if r.get("brands") else None
    titan = set(r["titan"]) if r.get("titan") else None

    def ok(sku, brand, brand_code):
        if not is_watch(brand_code, brand):
            return False
        if r.get("min_days") and not (snap and _hit(snap, sku)):
            return False
        if skus and not _hit(skus, sku):
            return False
        if brands and (js_str(brand) if truthy(brand) else "").upper() not in brands:
            return False
        if titan:
            b = find(buf_idx, sku)
            flags = [b.get("status"), "Best Buy approved" if b.get("best_buy") and b.get("best_buy") != "NORMAL" else ""] if b else []
            if not any(f in titan for f in flags):
                return False
        return True
    return ok


def evaluate(scheme, reports, allowed):
    """Results for one scheme, limited to the stores this login may see."""
    stock = compute(reports)["stock"]
    store_ids = [s for s in scheme["stores"] if s in allowed]
    out = {"stores": [], "eligible_stock": [],
           "totals": {"pcs": 0, "net": 0, "payout": 0, "stock_pcs": 0, "stock_value": 0}}
    for sid in store_ids:
        s = next(x for x in STORES if x["id"] == sid)
        rep = reports.get(sid) or {}
        idx = buffer_index(((rep.get("buffer") or {}).get("rows")))
        ok = _matcher(scheme, sid, idx)
        cro = {}
        for r in ((rep.get("sales") or {}).get("rows") or []):
            d = r.get("date")
            if not d or d < scheme["start"] or d > scheme["end"]:
                continue
            if not ok(r.get("sku"), r.get("brand"), r.get("brand_code")):
                continue
            name = r.get("cro") or "Unknown"
            c = cro.get(name) or {"cro": name, "pcs": 0, "net": 0, "payout": 0}
            # Returns and cancelled bills carry negative quantities, so they take the incentive back.
            if scheme["payout"]["mode"] == "percent":
                per = earn_per_piece(scheme["payout"], r.get("mrp"), r.get("net"))
            else:
                per = earn_per_piece(scheme["payout"], r.get("mrp"), 0) * r.get("qty")
            c["pcs"] += r.get("qty")
            c["net"] += r.get("net")
            c["payout"] += per
            cro[c["cro"]] = c
        board = [c for c in cro.values() if c["pcs"] or c["net"]]
        positive = sorted([c for c in board if c["net"] > 0], key=lambda c: -c["net"])
        top = positive[0] if positive else None
        for c in board:
            c["bonus"] = scheme["payout"]["top_bonus"] if top and c["cro"] == top["cro"] else 0
            c["total"] = c["payout"] + c["bonus"]
        board.sort(key=lambda c: (-c["total"], -c["net"]))
        tot = {"pcs": 0, "net": 0, "payout": 0}
        for c in board:
            tot = {"pcs": tot["pcs"] + c["pcs"], "net": tot["net"] + c["net"], "payout": tot["payout"] + c["total"]}
        out["stores"].append({"id": sid, "name": s["name"], "leaderboard": board, "totals": tot})
        out["totals"]["pcs"] += tot["pcs"]
        out["totals"]["net"] += tot["net"]
        out["totals"]["payout"] += tot["payout"]

        for r in (x for x in stock if x["store"] == s["name"]):
            if not ok(r["sku"], r["brand"], ""):
                continue
            mrp = r["value"] / r["qty"] if r["qty"] else 0
            earn = earn_per_piece(scheme["payout"], mrp, mrp)
            out["eligible_stock"].append({"store": s["name"], "sku": r["sku"], "desc": r["desc"], "brand": r["brand"],
                                          "qty": r["qty"], "mrp": mrp, "value": r["value"],
                                          "shelf_age": r["shelf_age"], "earn": earn})
            out["totals"]["stock_pcs"] += r["qty"]
            out["totals"]["stock_value"] += r["value"]
    out["eligible_stock"].sort(key=lambda e: (-e["earn"], -e["value"]))
    return out
