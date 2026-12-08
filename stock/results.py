"""How past orders sold: for each piece an order brought in, how many days it took to sell.

The closing stock reports show when an ordered piece arrived (order_service.track_stock keeps the
date per line). The sales report then shows when that design sold at the store. Sales are matched
oldest piece first: pieces already in the store when the order arrived are taken to sell before
the new ones, and a sale can only take a piece that had arrived by then.

Each piece is credited to whoever picked its line: both (manager and app), manager, app, or owner
(added by the owner when approving).
"""

from datetime import date

from .compute import keys
from .history import stock_before

SOLD_FAST = 60       # days: a piece sold within this counts as a quick sale
WHO = ("both", "manager", "app", "owner")


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _who(c):
    if not c:
        return "owner"
    if c.get("manager") and c.get("app"):
        return "both"
    return "manager" if c.get("manager") else ("app" if c.get("app") else "owner")


def order_results(o, sales_rows, snaps, today):
    """Per line: pieces in, days to sell for each sold piece, days on the shelf for each unsold one."""
    d = o["doc"]
    arrived = d.get("arrived") or {}
    if not arrived:
        return None
    lines = {str(ln["i"]): ln for ln in d.get("lines") or []}
    comp = {str(c["i"]): c for c in d.get("compare") or []}
    out = []
    for i, arr in arrived.items():
        ln = lines.get(i)
        if not ln or not arr:
            continue
        ks = set(keys(ln["sku"]))
        arr = sorted(([_d(a[0]), float(a[1])] for a in arr if _d(a[0])), key=lambda a: a[0])
        if not arr:
            continue
        first = arr[0][0]
        before = sum(q for k, q in stock_before(snaps, first).items() if k in ks)
        queue = [[None, before, False]] + [[a, q, True] for a, q in arr]    # [arrived, pieces, ours]
        sales = sorted((_d(r.get("date")), float(r.get("qty") or 0)) for r in sales_rows or []
                       if r.get("sku") and _d(r.get("date")) and set(keys(r["sku"])) & ks and _d(r.get("date")) >= first)
        sold_days = []
        for day, q in sales:
            if q <= 0:
                continue
            for item in queue:
                if q <= 0:
                    break
                if item[1] <= 0 or (item[0] and item[0] > day):
                    continue
                take = min(item[1], q)
                item[1] -= take
                q -= take
                if item[2]:
                    sold_days += [(day - item[0]).days] * int(round(take))
        waiting = []
        for a, left, ours in queue:
            if ours and left > 0:
                waiting += [(today - a).days] * int(round(left))
        out.append({"i": int(i), "sku": ln["sku"], "who": _who(comp.get(i)), "pcs": sum(q for _, q in arr),
                    "arrived": arr[0][0].isoformat(), "sold_days": sorted(sold_days), "waiting_days": sorted(waiting)})
    return out


def summarize(lines):
    """Totals overall and by who picked: pieces in, sold, sold within SOLD_FAST days, median days to sell."""
    def block(ls):
        sold = sorted(x for ln in ls for x in ln["sold_days"])
        waiting = [x for ln in ls for x in ln["waiting_days"]]
        pcs = sum(ln["pcs"] for ln in ls)
        fast = sum(1 for x in sold if x <= SOLD_FAST)
        return {"pcs": pcs, "sold": len(sold), "fast": fast,
                "median": sold[len(sold) // 2] if sold else None,
                "stale": sum(1 for x in waiting if x > SOLD_FAST),
                "fast_share": round(fast / pcs, 3) if pcs else None}
    out = {"all": block(lines)}
    for w in WHO:
        ls = [ln for ln in lines if ln["who"] == w]
        if ls:
            out[w] = block(ls)
    return out
