"""Watch orders: the app's own pick from a Titan proposal, and how it compares with the manager's.

The manager uploads Titan's proposal with Approved Quantity filled for what they want. From the
same proposal the app makes its own shortlist within the store's budget:

  1. Leave out designs already in the store (unless they sell more than one a month, or the store
     is below Titan's buffer for them: in store + on the way + on order), designs
     already on order, and designs with no sale here in 90 days. Designs never sold here
     may take a small share of the budget, only in display groups below 95% of Titan's norm, and
     only if other models of their family sell here or Titan ranks them Superhead or Head.
  2. Score = 2 x sales here (90 days) + half a point for each of the last 12 months it sold in
     + a bonus when the display group is below 95% full (bigger the emptier) + a small bonus for
     Titan's top ranks. A design never sold here is ranked by how its family and its brand sell at
     this store instead (a back-test on our sales, Dec 2026: 10-15% of such designs sold within 90
     days when their family sells here, 1% when it doesn't).
  3. No more designs in a display group than its gap (norm - in store - on the way - on order),
     unless the design is a proven seller here.
  4. One piece per design, two if it sold 6 or more in 90 days.
  5. Fill from the top of the ranking until the budget (at Titan's billed price) is spent.

One-day bulk orders are left out of the sales counts. Every pick carries
its reasons; every manager line the app would not have picked carries the flags that explain why.

A design with no sale in 90 days is one of three things, and only the first is a warning:
  idle     - in the store now and still not selling;
  restock  - not in the store, but sold here before (the stored sales history
             reaches back further than 90 days): it may not have sold because it wasn't there;
  new      - never sold here in the stored history, and not in the store.
Everything is judged on the ordering store alone; the other store's sales and ratings are not used.
A restocked design that sold `proven` or more here before is picked like a proven seller.
"""

from .alignment import TOP_RANKS, lookup
from .shelf import age_at_sale
from .compute import keys
from .salesdata import BRANDS, _lookup, _n, _sales_index, _stock_index, family

DEFAULTS = {
    "budget": {"mall": 300000, "nirala": 300000, "fastrack": 100000},
    "new_share": 0.10,      # of the budget, for designs with no sales history yet
    "late_days": 10,        # an order still not fully in after this many days is late
    "cover_months": 3,      # flag a brand when the store holds more than this many months of its sales
    "proven": 3,            # sold this many here in 90 days: skip the display-group limit
    "proven_months": 6,     # or sold here in this many of the last 12 months
    "two_pieces": 6,        # sold this many here in 90 days: suggest two pieces
}
FILL_OK = 0.95
EOL = "EOL"           # Titan's status for a design being discontinued
# Titan's seller rating for a design at a store (PRODUCTSTATUS in the alignment report), as score points.
# Checked against our own sales (Dec 2026): the Very Slow .. Very Fast scale only ranks designs that are
# selling. "Slow" sells about as much as "Medium", and ~97% of "Slow" and "Very Slow" designs sold in the
# last 90 days, so neither is marked down or flagged. The real non-sellers are No Consumption and EOL.
TAG_POINTS = {"VERY FAST SELLER": 2, "FAST SELLER": 1.5, "MEDIUM SELLER": 0.5,
              "SLOW SELLER": 0.5, "VERY SLOW SELLER": 0, "NO CONSUMPTION STOCK POSITIVE": -1.5}
NO_SALE_TAGS = {"NO CONSUMPTION STOCK POSITIVE"}
OTHERS = {"mall": ["nirala"], "nirala": ["mall"], "fastrack": ["mall", "nirala"]}
NAMES = {"mall": "Titan Mall", "nirala": "Titan Nirala", "fastrack": "Fastrack"}


def settings(saved):
    s = {**DEFAULTS, **(saved or {})}
    s["budget"] = {**DEFAULTS["budget"], **((saved or {}).get("budget") or {})}
    return s


def _sold(idx, sku, which):
    """Units sold for any spelling of the SKU, without a one-day bulk order."""
    if not idx:
        return 0.0
    best = 0.0
    for k in keys(sku):
        v = idx[which].get(k, 0) - idx["bulk"].get(k, 0)
        best = max(best, v)
    return max(best, 0.0)


def context(store_id, reports, alignment, on_order, cfg, new_on_order=None, shelf_log=None, speed=None):
    """Everything the shortlist needs about one store, built once per proposal.
    on_order: {sku key: pieces} on open orders; new_on_order: the part ordered after the alignment
    report was made (the report already counts older orders as on the way)."""
    rep = reports.get(store_id) or {}
    here, _, _, names = _sales_index(((rep.get("sales") or {}).get("rows")) or [])
    others = []
    for o in OTHERS.get(store_id, []):
        idx = _sales_index((((reports.get(o) or {}).get("sales") or {}).get("rows")) or [])[0]
        if idx:
            others.append(idx)
    shelf, buffers = {}, {}
    for r in (((alignment or {}).get("stores") or {}).get(store_id) or {}).get("rows") or []:
        k = keys(r.get("sku"))[0]
        if r.get("shelf_age") is not None:
            shelf[k] = r["shelf_age"]
        # Titan's buffer for this design at this store, and what Titan counts on the way
        buffers[k] = {"buffer": _n(r.get("buffer")), "transit": _n(r.get("transit")), "tag": r.get("status") or ""}
    # Any store marking a design end of life (Titan shows EOL only where the store holds stock).
    other_tags, eol = {}, set()
    for sid, st in ((alignment or {}).get("stores") or {}).items():
        for r in st.get("rows") or []:
            k = keys(r.get("sku"))[0]
            tag = r.get("status") or ""
            if tag.upper() == EOL:
                eol.add(k)
            if sid in OTHERS.get(store_id, []) and tag and k not in other_tags:
                other_tags[k] = tag
    stock_rows = ((rep.get("stock") or {}).get("rows")) or []
    stock = _stock_index(stock_rows)
    al = alignment or {}
    groups = {g["dg"]: g for g in ((al.get("stores") or {}).get(store_id) or {}).get("groups") or []}

    # Brand cover: pieces in store vs a month of sales, by Titan's brand code.
    code_name = {**BRANDS, **(names or {})}
    stock_by_name = {}
    for r in stock_rows:
        b = str(r.get("brand") or "").upper()
        stock_by_name[b] = stock_by_name.get(b, 0) + _n(r.get("qty"))
    sales90_by_name = {}
    for k, q in (here or {}).get("s90", {}).items():
        b = str(here["brand"].get(k, "")).upper()
        sales90_by_name[b] = sales90_by_name.get(b, 0) + q
    return {"store": store_id, "here": here, "others": others, "stock": stock, "groups": groups,
            "skus": al.get("skus") or {}, "on_order": on_order or {}, "new_on_order": new_on_order or {}, "cfg": cfg,
            "code_name": code_name, "stock_by_name": stock_by_name, "sales90_by_name": sales90_by_name,
            "shelf": shelf, "buffers": buffers, "history_from": (here or {}).get("first"),
            "shelf_log": shelf_log or {}, "speed": speed or {}, "other_tags": other_tags, "eol": eol,
            "has_sales": bool(here), "has_alignment": bool(groups)}


def _on_order(on_order, sku):
    return max((on_order.get(k, 0) for k in keys(sku)), default=0)


def _hist(idx, sku, field):
    vals = [idx[field][k] for k in keys(sku) if idx and k in idx.get(field, {})]
    return max(vals) if vals else None


MEASURED_DAYS = 30   # days on the shelf in the stock history before its speed is trusted over the estimate


def _shelf_avg(ctx, sku, total_here, buf):
    """Average days a piece sits on our shelf before it sells.
    measured: from the stock history (pieces x days on the shelf / pieces sold on those days);
    est:      until there is enough history, days of sales history x pieces normally kept / pieces sold,
              which counts days it was out of stock too, so it reads slower than the truth;
    none:     on the shelf MEASURED_DAYS+ days with no sale;  never: never sold here."""
    sp = next((ctx["speed"][k] for k in keys(sku) if k in ctx["speed"]), None)
    if sp and sp["days_in"] >= MEASURED_DAYS:
        if sp["sold"] > 0:
            return {"shelf_kind": "measured", "shelf_days": round(sp["piece_days"] / sp["sold"]),
                    "shelf_rate90": sp["sold"] / sp["days_in"] * 90, "shelf_days_in": sp["days_in"]}
        return {"shelf_kind": "none", "shelf_days": None, "shelf_rate90": 0.0, "shelf_days_in": sp["days_in"]}
    here = ctx["here"] or {}
    if total_here > 0 and here.get("first") and here.get("last"):
        span = (here["last"] - here["first"]).days + 1
        held = max((buf or {}).get("buffer") or 0, 1)
        return {"shelf_kind": "est", "shelf_days": round(span * held / total_here), "shelf_rate90": None,
                "shelf_days_in": sp["days_in"] if sp else 0}
    return {"shelf_kind": "never" if ctx["has_sales"] else "", "shelf_days": None, "shelf_rate90": None,
            "shelf_days_in": sp["days_in"] if sp else 0}


def describe(line, ctx):
    """The facts about one proposal line that the pick and the flags use."""
    sku = line["sku"]
    s30, s90 = _sold(ctx["here"], sku, "s30"), _sold(ctx["here"], sku, "s90")
    o90 = sum(_sold(idx, sku, "s90") for idx in ctx["others"])
    st = _lookup(ctx["stock"], sku)
    site = _n((st or {}).get("qty"))
    meta = lookup(ctx["skus"], sku) or ["", "", ""]
    dg, rank, status = meta
    g = ctx["groups"].get(dg) if dg else None
    # The whole stored sales history, for a design with no sale in the last 90 days.
    total_here = max(_hist(ctx["here"], sku, "total") or 0, 0)
    total_other = sum(max(_hist(idx, sku, "total") or 0, 0) for idx in ctx["others"])
    last_here = _hist(ctx["here"], sku, "last_sold")
    last_other = max((d for d in (_hist(idx, sku, "last_sold") for idx in ctx["others"]) if d), default=None)
    history = ""
    # Judged on this store alone: an order is for this store, so the other store's sales don't count.
    if s90 <= 0 and ctx["has_sales"]:
        history = "idle" if site > 0 else ("restock" if last_here else "new")
    shelf = next((ctx["shelf"][k] for k in keys(sku) if k in ctx["shelf"]), None)
    b = next((ctx["buffers"][k] for k in keys(sku) if k in ctx["buffers"]), None)
    on_order = _on_order(ctx["on_order"], sku)
    # Against Titan's buffer: what the store holds now, what's on the way and what's already ordered.
    holds = site + (b["transit"] if b else 0) + on_order
    shelf_avg = _shelf_avg(ctx, sku, total_here, b)
    # The last 12 months here: how steadily it sells, and how its family and brand sell at this store.
    here = ctx["here"] or {}
    s365 = _sold(here, sku, "s365") if here else 0.0
    fam = family(keys(sku)[0])
    fam365 = max((here.get("fam365") or {}).get(fam, 0) - max(s365, 0), 0)
    brand_name = str(ctx["code_name"].get(line.get("brand"), line.get("brand") or "")).upper()
    watch365 = here.get("watch365") or 0
    brand_share = max((here.get("brand365") or {}).get(brand_name, 0), 0) / watch365 if watch365 > 0 else None
    tag = (b or {}).get("tag") or ""
    other_tag = next((ctx["other_tags"][k] for k in keys(sku) if k in ctx["other_tags"]), "")
    is_eol = any(k in ctx["eol"] for k in keys(sku)) or (status or "").upper() == EOL
    return {"key": keys(sku)[0], "s30": s30, "s90": s90, "o90": o90, "site": site, **shelf_avg,
            "history": history, "total_here": total_here, "total_other": total_other,
            "s365": s365, "months12": int(_sold(here, sku, "months12")) if here else 0,
            "family": fam, "fam365": fam365, "brand_name": brand_name, "brand_share": brand_share,
            "last_here": last_here.isoformat() if last_here else None,
            "age_at_sale": age_at_sale(next((ctx["shelf_log"][k] for k in keys(sku) if k in ctx["shelf_log"]), None),
                                       last_here) if last_here else None,
            "last_other": last_other.isoformat() if last_other else None,
            "shelf_age": shelf if site > 0 else None,
            "buffer": b["buffer"] if b else None, "transit": b["transit"] if b else 0, "holds": holds,
            "desc": (st or {}).get("desc") or "", "on_order": on_order,
            "dg": dg, "rank": rank, "status": EOL if is_eol else tag, "tag": tag, "other_tag": other_tag,
            "fill": g["fill"] if g else None, "norm": g["norm"] if g else None, "have": g["have"] if g else None}


def _score(f):
    # Speed on the shelf once the stock history can measure it; units sold in 90 days until then.
    here = f["shelf_rate90"] if f.get("shelf_kind") in ("measured", "none") else f["s90"]
    s = 2 * here + 0.5 * min(f.get("months12") or 0, 12)      # how much, and how steadily
    if f["history"] == "new":
        # Never sold here: go by how its family and its brand sell at this store.
        fam = f.get("fam365") or 0
        s += 0 if fam <= 0 else (2 if fam < 4 else (2.5 if fam < 11 else 3))
        s += 2 * (f.get("brand_share") or 0)
    if f["history"] == "restock":
        s += 0.5 * f["total_here"]      # sold before it ran out
    if f["buffer"] and f["holds"] < f["buffer"]:
        s += 1                          # below Titan's buffer for this store
    s += TAG_POINTS.get((f.get("tag") or "").upper(), 0)     # Titan's rating at this store
    if f["fill"] is not None and f["fill"] < FILL_OK:
        s += 3 * (1 - f["fill"])
    if f["rank"] == "SUPERHEAD":
        s += 1
    elif f["rank"] == "HEAD":
        s += 0.5
    return s


def _pct(x):
    return f"{round(x * 100)}%"


def shortlist(lines, ctx, budget):
    """{line index: {qty, reasons}} for the app's pick, plus the money it spends."""
    cfg = ctx["cfg"]
    other_name = " + ".join(NAMES[o] for o in OTHERS.get(ctx["store"], []))
    facts = {ln["i"]: describe(ln, ctx) for ln in lines}
    cands, fresh = [], []
    for ln in lines:
        f = facts[ln["i"]]
        if f["on_order"] > 0:
            continue
        if (f.get("status") or "").upper() == EOL and f["s90"] < cfg["proven"]:
            continue        # Titan is discontinuing it: only a proven seller here is worth reordering
        if f["site"] > 0 and f["s30"] <= 1 and not (f["buffer"] and f["holds"] < f["buffer"]):
            continue
        if f["s90"] > 0 or (f["history"] == "restock" and f["total_here"] >= cfg["proven"]):
            cands.append(ln)
        elif f["fill"] is not None and f["fill"] < FILL_OK and (
                f["rank"] in TOP_RANKS or (f["history"] == "new" and f["fam365"] > 0)):
            fresh.append(ln)
    order = lambda ln: (-_score(facts[ln["i"]]), -facts[ln["i"]]["s90"], ln["cost"])  # noqa: E731
    cands.sort(key=order)
    fresh.sort(key=order)

    # Room left in each display group: Titan's norm minus what's in store, on the way and on order.
    room = {}
    for dg, g in ctx["groups"].items():
        room[dg] = max(g["norm"] - g["have"], 0)
    for k, q in ctx["new_on_order"].items():
        meta = ctx["skus"].get(k)
        if meta and meta[0] in room:
            room[meta[0]] = max(room[meta[0]] - (1 if q else 0), 0)

    picks, spent, spent_new = {}, 0.0, 0.0

    def take(ln, is_new):
        nonlocal spent, spent_new
        f = facts[ln["i"]]
        qty = 2 if f["s90"] >= cfg["two_pieces"] else 1
        qty = min(qty, ln["qty"] or 1)
        proven = (f["s90"] >= cfg["proven"] or f["months12"] >= cfg["proven_months"]
                  or (f["history"] == "restock" and f["total_here"] >= cfg["proven"]))
        if f["dg"] in room and not proven and room[f["dg"]] < 1:
            return
        cost = ln["cost"] * qty
        if spent + cost > budget and qty > 1:
            qty, cost = 1, ln["cost"]
        if spent + cost > budget:
            return
        if is_new and spent_new + cost > budget * cfg["new_share"]:
            return
        reasons = []
        if f["s90"]:
            reasons.append(f"Sold {f['s90']:g} here in 90 days")
        if f["months12"] >= 3:
            reasons.append(f"Sold in {f['months12']} of the last 12 months")
        if f["history"] == "restock":
            reasons.append(restock_note(f, other_name))
        if (f.get("status") or "").upper() == EOL:
            reasons.append("Titan: end of life, but a proven seller here")
        if is_new:
            top = f["rank"] in TOP_RANKS
            if f["fam365"] > 0:
                reasons.append(family_note(f) + (f"; Titan rank {f['rank'].title()}" if top else ""))
            else:
                reasons.append(f"New design, Titan rank {f['rank'].title()}")
            if (f.get("brand_share") or 0) >= 0.1:
                reasons.append(f"{f['brand_name'].title()} is {_pct(f['brand_share'])} of this store's watch sales")
        if f["fill"] is not None and f["fill"] < FILL_OK:
            reasons.append(f"{f['dg']} display {_pct(f['fill'])} full")
        if f["site"]:
            reasons.append(f"{f['site']:g} in store, sells {f['s30']:g} a month")
        if f["buffer"] and f["holds"] < f["buffer"]:
            reasons.append(f"Below Titan's buffer ({f['holds']:g} of {f['buffer']:g})")
        if TAG_POINTS.get((f.get("tag") or "").upper(), 0) > 0:
            reasons.append(f"Titan: {f['tag']} here")
        picks[ln["i"]] = {"qty": qty, "reasons": reasons}
        spent += cost
        if is_new:
            spent_new += cost
        if f["dg"] in room:
            room[f["dg"]] = max(room[f["dg"]] - 1, 0)

    for ln in cands:
        take(ln, False)
    for ln in fresh:
        take(ln, True)
    return picks, facts, round(spent, 2)


def brand_cover(code, ctx):
    """Months of sales the store holds for a brand code, or None when unknown."""
    name = str(ctx["code_name"].get(code, code)).upper()
    stock = ctx["stock_by_name"].get(name, 0)
    sold = ctx["sales90_by_name"].get(name, 0)
    if not stock:
        return None
    if not sold:
        return float("inf")
    return stock / (sold / 3)


def _date(iso):
    from datetime import date
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b %Y}"


def restock_note(f, other_name):
    if f["last_here"]:
        sold = f" ({f['total_here']:g} sold)" if f["total_here"] else ""
        return f"Restocking: last sold here {_date(f['last_here'])}{sold}"
    return "Restocking: sold here before"


def family_note(f):
    return f"New here; other {f['family']} models sold {f['fam365']:g} here in 12 months"


def notes(line, f, ctx):
    """Plain information about a line: new to the store, or back after a gap. Not a warning."""
    if f["history"] == "restock":
        return [restock_note(f, " + ".join(NAMES[o] for o in OTHERS.get(ctx["store"], [])))]
    if f["history"] == "new":
        since = f" (sales history from {_date(ctx['history_from'].isoformat())})" if ctx.get("history_from") else ""
        fam = (f"Other {f['family']} models sold {f['fam365']:g} here in 12 months" if f["fam365"] > 0
               else f"No other {f['family']} model has sold here in 12 months")
        return [f"New to this store: never sold here{since}, and not in stock", fam]
    return []


def flags(line, f, ctx):
    """Why a manager's line looks doubtful. Empty when it is a sound pick. A design with no recent
    sale is flagged only when it is in the store now and still not selling: one that wasn't in the
    store couldn't sell, so it gets a note instead (see notes())."""
    out = []
    if (f.get("status") or "").upper() == EOL:
        out.append("Titan: end of life (being discontinued)")
    elif (f.get("tag") or "").upper() in NO_SALE_TAGS:
        out.append("Titan: in stock here with no recent sale (No Consumption)")
    if f["history"] == "idle":
        age = f" ({f['shelf_age']:g} days on the shelf)" if f.get("shelf_age") else ""
        out.append(f"In store and no sale here in 90 days{age}")
    if f["site"] > 0 and f["s30"] <= 1 and f["history"] != "idle" and not f["buffer"]:
        out.append(f"Already {f['site']:g} in store")
    if f["on_order"] > 0:
        out.append(f"Already on order ({f['on_order']:g})")
    if f["buffer"] and f["holds"] >= f["buffer"] and f["s30"] <= 1:
        parts = [f"{f['site']:g} in store" if f["site"] else "", f"{f['transit']:g} on the way" if f["transit"] else "",
                 f"{f['on_order']:g} on order" if f["on_order"] else ""]
        out.append(f"Already at Titan's buffer of {f['buffer']:g} ({', '.join(p for p in parts if p)})")
    if f["norm"] and f["have"] is not None and f["have"] >= f["norm"]:
        out.append(f"{f['dg']} display already full ({f['have']:g} of {f['norm']:g})")
    cov = brand_cover(line["brand"], ctx)
    if cov is not None and cov > ctx["cfg"]["cover_months"]:
        name = ctx["code_name"].get(line["brand"], line["brand"])
        out.append(f"{name}: no sales in 90 days" if cov == float("inf") else f"{name}: {cov:.0f} months of stock in store")
    return out


def compare(lines, picks, facts, ctx):
    """One row per proposal line that either side picked, with the difference and flags."""
    rows = []
    for ln in lines:
        m = ln.get("approved") or 0
        a = (picks.get(ln["i"]) or {}).get("qty", 0)
        if not m and not a:
            continue
        f = facts[ln["i"]]
        side = "both" if m and a else ("manager" if m else "app")
        rows.append({
            "i": ln["i"], "sku": ln["sku"], "brand": ln["brand"],
            "brand_name": ctx["code_name"].get(ln["brand"], ln["brand"]), "desc": f["desc"],
            "mrp": ln["mrp"], "cost": ln["cost"], "offered": ln["qty"], "manager": m, "app": a,
            "side": side, "qty_differs": bool(m and a and m != a),
            "s30": f["s30"], "s90": f["s90"], "o90": f["o90"], "site": f["site"], "on_order": f["on_order"],
            "buffer": f["buffer"], "transit": f["transit"],
            "dg": f["dg"], "fill": f["fill"], "rank": f["rank"], "status": f["status"], "history": f["history"],
            "tag": f["tag"], "other_tag": f["other_tag"],
            "total_here": f["total_here"], "total_other": f["total_other"],
            "months12": f["months12"], "s365": f["s365"], "family": f["family"], "fam365": f["fam365"],
            "brand_share": f["brand_share"],
            "last_here": f["last_here"], "last_other": f["last_other"], "age_at_sale": f["age_at_sale"],
            "shelf_age": f["shelf_age"],
            "shelf_kind": f["shelf_kind"], "shelf_days": f["shelf_days"], "shelf_days_in": f["shelf_days_in"],
            "reasons": (picks.get(ln["i"]) or {}).get("reasons", []),
            "flags": flags(ln, f, ctx) if m else [],
            "notes": notes(ln, f, ctx),
        })
    order = {"manager": 0, "app": 1, "both": 2}
    rows.sort(key=lambda r: (order[r["side"]], -len(r["flags"]), -r["s90"]))
    return rows


def totals(rows, field):
    pcs = sum(r[field] for r in rows)
    return {"lines": sum(1 for r in rows if r[field]), "pcs": pcs,
            "cost": round(sum(r[field] * r["cost"] for r in rows), 2),
            "mrp": round(sum(r[field] * r["mrp"] for r in rows), 2)}
