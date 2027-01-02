"""Watch orders: storage, the approval flow, the file for Titan's CFA and delivery tracking.

The flow:
  1. A manager uploads Titan's proposal with Approved Quantity filled for what they want.
     The app makes its own pick from the same proposal and compares (stock/orders.py).
     Status: pending.
  2. An owner approves the manager's version, the app's, or a line-by-line mix, or sends it back
     with a note (returned).                                    Status: approved / returned.
     An owner can recall an order they sent back, which makes it pending again.
  3. The manager downloads the approved file, emails it to Titan's CFA and marks it sent.
                                                                Status: in_transit.
  4. Each new closing stock report is compared with the previous one. Pieces that appeared
     (allowing for that day's sales) are ticked off against open orders, oldest first. Anything
     that appeared with no open order is listed for review, marked as a likely transfer when the
     same design left our other store. Managers can also set received quantities by hand and close
     what Titan didn't supply.                                  Status: received / closed.
  Orders still not fully in after `late_days` are shown as late.
"""

import json
from . import history, results, shelf
from datetime import date, datetime, timedelta, timezone

from . import orders as O
from .alignment import AUTO_NAME, automatics, parse_alignment
from .compute import STORES, keys
from .incentives import now_iso
from .quote import build_file, parse_quote
from .salesdata import BRANDS

OPEN = ("approved", "in_transit")
ARRIVALS_KEEP = 300


def _svc():
    from . import service
    return service


def _store_name(sid):
    return next((s["name"] for s in STORES if s["id"] == sid), sid)


def _today():
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date().isoformat()


def get_settings(conn):
    return O.settings(_svc().kv_get(conn, "order_settings"))


def save_settings(user, conn, body):
    if user["role"] != "owner":
        return {"error": "Only an owner can change order settings."}, 403
    body = body if isinstance(body, dict) else {}
    cur = _svc().kv_get(conn, "order_settings") or {}
    budget = dict(cur.get("budget") or {})
    for sid, v in (body.get("budget") or {}).items():
        if sid in O.DEFAULTS["budget"]:
            try:
                n = float(v)
            except (TypeError, ValueError):
                return {"error": "Budgets must be numbers."}, 400
            if n < 0 or n > 10_000_000:
                return {"error": "Budget out of range."}, 400
            budget[sid] = round(n)
    cur["budget"] = budget
    if "new_share" in body:
        try:
            cur["new_share"] = min(max(float(body["new_share"]), 0), 0.5)
        except (TypeError, ValueError):
            return {"error": "New-design share must be a number."}, 400
    if "late_days" in body:
        try:
            cur["late_days"] = int(min(max(int(body["late_days"]), 1), 60))
        except (TypeError, ValueError):
            return {"error": "Late after must be a number of days."}, 400
    _svc().kv_set(conn, "order_settings", cur)
    return {"ok": True, "settings": O.settings(cur)}, 200


# ---- reading and writing orders -----------------------------------------------------------

def _load(conn, oid):
    row = conn.execute("SELECT id, store, status, created_at, created_by, doc FROM stock_orders WHERE id=?",
                       (oid,)).fetchone()
    if not row:
        return None
    return {"id": row["id"], "store": row["store"], "status": row["status"], "created_at": row["created_at"],
            "created_by": row["created_by"], "doc": json.loads(row["doc"])}


def _save(conn, o):
    conn.execute("UPDATE stock_orders SET status=?, doc=? WHERE id=?",
                 (o["status"], json.dumps(o["doc"], ensure_ascii=False, separators=(",", ":")), o["id"]))


def _event(o, user, what, **extra):
    o["doc"].setdefault("events", []).append({"at": now_iso(), "by": user["display_name"] if user else "App",
                                              "what": what, **extra})


def _open_orders(conn, store_id, statuses=OPEN):
    q = "SELECT id FROM stock_orders WHERE store=? AND status IN (%s) ORDER BY id" % ",".join("?" * len(statuses))
    return [_load(conn, r["id"]) for r in conn.execute(q, (store_id, *statuses))]


def _remaining(o):
    """{row index: pieces still to come} for an order's chosen lines that are not closed."""
    d = o["doc"]
    final, recv, closed = d.get("final") or {}, d.get("received") or {}, set(d.get("closed") or [])
    out = {}
    for i, q in final.items():
        if i in closed:
            continue
        left = q - (recv.get(i) or 0)
        if left > 0:
            out[i] = left
    return out


def on_order(conn, store_id, since=None):
    """{sku key: pieces} still coming on approved and sent orders, and the part sent after `since`.
    Pieces the stock history shows have come in are left out, confirmed or not (see seen())."""
    total, newer = {}, {}
    looks = seen(conn, store_id)
    for o in _open_orders(conn, store_id):
        d = o["doc"]
        sent = ((d.get("sent") or {}).get("at") or d.get("decision", {}).get("at") or o["created_at"])[:10]
        lines = {str(ln["i"]): ln for ln in d["lines"]}
        for i, left in _remaining(o).items():
            ln = lines.get(i)
            left -= looks.get(o["id"], {}).get(i, {}).get("qty", 0)
            if not ln or left <= 0:
                continue
            k = keys(ln["sku"])[0]
            total[k] = total.get(k, 0) + left
            if since is None or sent > since:
                newer[k] = newer.get(k, 0) + left
    return total, newer


def seen(conn, store_id):
    """{order id: {line: {qty, on, was, now, sold}}}: pieces still "not received" that the stock history
    says came in. For each open order, the stock just before it was sent is compared with every later
    day, with sales added back; pieces already recorded, or that look like a transfer, are taken off.
    Oldest order first. A day's own sales are left out of that day's count (its stock may be taken
    before they happened), so this can miss a piece but shouldn't invent one."""
    open_ = _open_orders(conn, store_id, ("in_transit",))
    if not open_:
        return {}
    svc = _svc()
    snaps = [(d.isoformat(), q) for d, q in history.snapshots(conn, store_id)]
    sales = {}
    for r in ((svc.read_report(conn, store_id, "sales") or {}).get("rows")) or []:
        if r.get("sku"):
            sales.setdefault(keys(r["sku"])[0], []).append((str(r.get("date") or "")[:10], float(r.get("qty") or 0)))
    recorded = {}                      # {key: [(day, pieces)]} already ticked off this store's orders
    for o in _open_orders(conn, store_id, ("in_transit", "received", "closed")):
        d, sent = o["doc"], _sent_day(o)
        for ln in d["lines"]:
            got = (d.get("received") or {}).get(str(ln["i"])) or 0
            if got:
                dated = (d.get("arrived") or {}).get(str(ln["i"])) or []
                lst = recorded.setdefault(keys(ln["sku"])[0], [])
                lst += [(a[0], a[1]) for a in dated] + [(sent, max(got - sum(a[1] for a in dated), 0))]
    for a in svc.kv_get(conn, "arrivals") or []:
        if a["store"] == store_id and a.get("hint"):
            recorded.setdefault(keys(a["sku"])[0], []).append((a["date"], a["qty"]))
    out, given = {}, {}
    for o in open_:
        before = [s for s in snaps if s[0] < _sent_day(o)]
        if not before:
            continue
        base, q0 = before[-1]
        lines = {str(ln["i"]): ln for ln in o["doc"]["lines"]}
        for i, need in _remaining(o).items():
            if i not in lines:
                continue
            k = keys(lines[i]["sku"])[0]
            off = sum(q for day, q in recorded.get(k, []) if day > base) + given.get(k, 0)
            best = None
            for day, q in snaps:
                if day <= base:
                    continue
                sold = sum(n for d, n in sales.get(k, []) if base < d < day)
                came = q.get(k, 0) - q0.get(k, 0) + sold - off
                if came > (best["qty"] if best else 0):
                    best = {"qty": came, "on": best["on"] if best else day, "was": q0.get(k, 0), "now": q.get(k, 0), "sold": sold}
            if best:
                best["qty"] = min(best["qty"], need)
                given[k] = given.get(k, 0) + best["qty"]
                out.setdefault(o["id"], {})[i] = {**best, "since": base}
    return out


def _sent_day(o):
    """The day in India an order went to Titan (or was approved)."""
    at = (o["doc"].get("sent") or {}).get("at") or (o["doc"].get("decision") or {}).get("at") or o["created_at"]
    return (datetime.fromisoformat(at.replace("Z", "+00:00")).replace(tzinfo=None) + timedelta(hours=5, minutes=30)).date().isoformat()


RECENT_DAYS = 30


def order_refs(conn, store_id):
    """{sku key: [order]}: this store's orders holding each design and what has come in, oldest first.
    Orders still open, plus lines fully received in the last RECENT_DAYS days. Dated by the proposal,
    as in the orders list. received_on is known only when the closing stock showed the arrival.
    seen, seen_on: pieces of `left` that the stock history shows came in but nobody has confirmed."""
    cutoff = (date.fromisoformat(_today()) - timedelta(days=RECENT_DAYS)).isoformat()
    out, looks = {}, seen(conn, store_id)
    for o in _open_orders(conn, store_id, (*OPEN, "received", "closed")):
        d = o["doc"]
        lines = {str(ln["i"]): ln for ln in d["lines"]}
        recv, arrived, left = d.get("received") or {}, d.get("arrived") or {}, _remaining(o)
        manual = max((e["at"][:10] for e in d.get("events") or [] if e.get("what") == "Updated what arrived"), default="")
        per = {}
        for i, q in (d.get("final") or {}).items():
            if i not in lines or q <= 0:
                continue
            r = per.setdefault(keys(lines[i]["sku"])[0], {"ordered": 0, "received": 0, "left": 0, "on": "", "manual": "",
                                                          "seen": 0, "seen_on": ""})
            got = min(recv.get(i) or 0, q)
            r["ordered"] += q
            r["received"] += got
            r["left"] += left.get(i, 0)
            x = looks.get(o["id"], {}).get(i)
            if x:
                r["seen"] += x["qty"]
                r["seen_on"] = max(r["seen_on"], x["on"])
            r["on"] = max([r["on"], *(a[0] for a in arrived.get(i) or [])])
            if got and not arrived.get(i):
                r["manual"] = manual
        for k, r in per.items():
            done = r["received"] >= r["ordered"]
            if not r["left"] and not (done and max(r["on"], r["manual"]) >= cutoff):
                continue
            out.setdefault(k, []).append({
                "id": o["id"], "date": d.get("quote_date") or o["created_at"][:10],
                "sent": ((d.get("sent") or {}).get("at") or "")[:10] or None, "ordered": r["ordered"],
                "received": r["received"], "left": r["left"], "received_on": r["on"] or None,
                **({"seen": r["seen"], "seen_on": r["seen_on"]} if r["seen"] else {})})
    return out


def _state(o, cfg):
    """What a list or a badge needs: late, part received, counts and money."""
    d, st = o["doc"], o["status"]
    final = d.get("final") or {}
    recv = d.get("received") or {}
    pcs = sum(final.values())
    got = sum(min(recv.get(i) or 0, q) for i, q in final.items())
    late = False
    if st == "in_transit":
        sent = (d.get("sent") or {}).get("at", "")[:10]
        if sent and (date.fromisoformat(_today()) - date.fromisoformat(sent)).days > cfg["late_days"]:
            late = True
    return {"pcs": pcs, "received_pcs": got, "late": late, "part": st == "in_transit" and got > 0}


def _summary(o, cfg):
    d = o["doc"]
    return {"id": o["id"], "store": o["store"], "store_name": _store_name(o["store"]), "status": o["status"],
            "created_at": o["created_at"], "by": d.get("by_name"), "quote_date": d.get("quote_date"),
            "quote_nos": d.get("quote_nos"), "totals": d.get("totals"), "budget": d.get("budget"),
            "final_totals": d.get("final_totals"), "decision": d.get("decision"), "sent": d.get("sent"),
            **_state(o, cfg)}


# ---- 1. upload ------------------------------------------------------------------------------

def create(user, conn, store_id, filename, data):
    svc = _svc()
    if not data:
        return {"error": "Choose the proposal file."}, 400
    q = parse_quote(data)
    if q.get("error"):
        return {"error": q["error"]}, 400
    store_id = store_id or q["store"]
    if q["store"] and store_id != q["store"]:
        return {"error": f"This proposal is for {_store_name(q['store'])} ({q['store_code']}), not {_store_name(store_id)}."}, 400
    if not store_id or not svc.can_upload(user, conn, store_id):
        return {"error": "You can't place orders for that store."}, 403
    if not any(ln["approved"] for ln in q["lines"]):
        return {"error": "No Approved Quantity is filled in. Fill it for the watches you want, keep every other "
                         "line as it is, and upload again."}, 400
    cfg = get_settings(conn)
    budget = cfg["budget"].get(store_id, 0)
    picks, rows, basis = _evaluate(conn, store_id, q["lines"], cfg, budget)
    doc = {
        "filename": str(filename or "")[:120], "header": q["header"], "rows": q["rows"],
        "lines": [{k: ln[k] for k in ("i", "sku", "brand", "qty", "approved", "mrp", "cost")} for ln in q["lines"]],
        "quote_nos": q["quote_nos"], "quote_date": q["date"], "by_name": user["display_name"],
        "budget": budget, "app": {str(i): p["qty"] for i, p in picks.items()}, "compare": rows,
        "totals": {"manager": O.totals(rows, "manager"), "app": O.totals(rows, "app"),
                   "offered": {"lines": len(q["lines"]), "pcs": sum(ln["qty"] for ln in q["lines"]),
                               "cost": round(sum(ln["qty"] * ln["cost"] for ln in q["lines"]), 2)}},
        "basis": basis, "checks": CHECKS, "events": [],
    }
    cur = conn.execute("INSERT INTO stock_orders (store, status, created_at, created_by, doc) VALUES (?,?,?,?,?)",
                       (store_id, "pending", now_iso(), user["id"], "{}"))
    o = {"id": cur.lastrowid, "store": store_id, "status": "pending", "doc": doc}
    _event(o, user, "Uploaded the proposal with their picks")
    _save(conn, o)
    return {"ok": True, "id": o["id"]}, 200


# The version of the order checks. A pending order checked by an older version is checked again
# when it is next opened (2: new and restocked designs are told apart from idle ones;
# 3: Titan's buffer for each design; 4: sales history on every line and Titan's end-of-life status;
# 5: shelf age at the last sale; 6: average days on the shelf from the stock history;
# 7: Titan's seller rating at each store; 8: judged on the ordering store alone;
# 9: Slow and Very Slow ratings no longer flagged, only No Consumption and end of life;
# 10: months sold in the last 12, and new designs ranked by their family and brand here;
# 11: display groups counted in pieces, as Titan does, after its report renamed the count column;
# 12: which orders an "already on order" watch is in; 13: and what has been received;
# 14: how long each watch sat, from our own closing stock and sales files;
# 15: pieces that have arrived but aren't confirmed no longer count as on order).
CHECKS = 15


def _evaluate(conn, store_id, lines, cfg, budget):
    """The app's pick and the comparison for a proposal, from today's reports."""
    svc = _svc()
    alignment = svc.load_alignment(conn) or {}
    total, newer = on_order(conn, store_id, since=alignment.get("date"))
    reports = svc.read_all(conn)
    history.ensure(conn, svc, store_id)
    snaps, sales = history.snapshots(conn, store_id), (((reports.get(store_id) or {}).get("sales") or {}).get("rows")) or []
    spd, covered = history.speed(snaps, sales)
    ctx = O.context(store_id, reports, alignment, total, cfg, newer,
                    shelf_log=(shelf.ensure(conn, svc) or {}).get(store_id), speed=spd)
    picks, facts, _ = O.shortlist(lines, ctx, budget)
    rows = O.compare(lines, picks, facts, ctx)
    refs = order_refs(conn, store_id)
    sat = history.sitting(snaps, sales, [r["sku"] for r in rows])
    for r in rows:
        r["sat"] = history.sitting_note(sat.get(r["sku"]), r["last_here"])
        r["on_orders"] = next((refs[k] for k in keys(r["sku"]) if k in refs), [])
    sales_dates = sorted(r.get("date") or "" for r in (((reports.get(store_id) or {}).get("sales") or {}).get("rows") or []))
    basis = {"alignment_date": alignment.get("date"), "sales_through": sales_dates[-1] if sales_dates else None,
             "orders": refs, "has_sales": ctx["has_sales"], "has_alignment": ctx["has_alignment"],
             "history_from": ctx["history_from"].isoformat() if ctx.get("history_from") else None,
             "others": " + ".join(O.NAMES[o] for o in O.OTHERS.get(store_id, [])),
             "shelf_days_covered": covered}
    return picks, rows, basis


def _recheck(conn, o):
    """Brings a pending order's comparison up to the current checks, and up to date when another of the
    store's orders was approved, sent or received since. The manager's picks stay as sent."""
    d = o["doc"]
    if o["status"] != "pending":
        return
    if d.get("checks") == CHECKS and (d.get("basis") or {}).get("orders") == order_refs(conn, o["store"]):
        return
    picks, rows, basis = _evaluate(conn, o["store"], d["lines"], get_settings(conn), d.get("budget") or 0)
    d.update(app={str(i): p["qty"] for i, p in picks.items()}, compare=rows, basis=basis, checks=CHECKS)
    d["totals"] = {**(d.get("totals") or {}), "manager": O.totals(rows, "manager"), "app": O.totals(rows, "app")}
    _save(conn, o)


# ---- listing and reading ----------------------------------------------------------------------

def _results(conn, o, cache):
    """How an order's pieces sold, from its arrivals, the stock history and the sales report."""
    if not (o["doc"].get("arrived")):
        return None
    st = o["store"]
    if st not in cache:
        svc = _svc()
        rows = ((svc.read_report(conn, st, "sales") or {}).get("rows")) or []
        last = max((r.get("date") or "" for r in rows), default="")
        today = date.fromisoformat(last[:10]) if last else date.fromisoformat(_today())
        cache[st] = (rows, history.snapshots(conn, st), today)
    rows, snaps, today = cache[st]
    lines = results.order_results(o, rows, snaps, today)
    return {"lines": lines, "summary": results.summarize(lines), "through": today.isoformat()} if lines else None


def _visible(user, conn, o):
    return o and o["store"] in _svc().titan_stores(user, conn)


def listing(user, conn):
    svc = _svc()
    m = svc.me(user, conn)
    cfg = get_settings(conn)
    out, track = [], []
    if m["stores"]:
        q = "SELECT id FROM stock_orders WHERE store IN (%s) AND status!='cancelled' ORDER BY id DESC LIMIT 200" \
            % ",".join("?" * len(m["stores"]))
        loaded = [_load(conn, r["id"]) for r in conn.execute(q, m["stores"])]
        looks = {}
        for s in m["stores"]:
            looks.update(seen(conn, s))
        out = [{**_summary(o, cfg), "seen_pcs": sum(x["qty"] for x in looks.get(o["id"], {}).values())} for o in loaded]
        cache, by_store = {}, {}
        for o in loaded:
            r = _results(conn, o, cache)
            if r:
                by_store.setdefault(o["store"], []).extend(r["lines"])
        track = [{"store": s, "store_name": _store_name(s), **results.summarize(ls)} for s, ls in by_store.items()]
    al = svc.load_alignment(conn) or {}
    arrivals = [a for a in (svc.kv_get(conn, "arrivals") or []) if a["store"] in m["stores"] and a.get("status") == "open"]
    return {"me": m, "orders": out, "settings": cfg,
            "stores": [{"id": s["id"], "name": s["name"]} for s in STORES if s["id"] in m["stores"]],
            "alignment": {"date": al.get("date"), "uploaded_at": al.get("uploaded_at"), "by": al.get("by")} if al else None,
            "arrivals": arrivals[:100], "results": track, "sold_fast_days": results.SOLD_FAST,
            "pending": sum(1 for o in out if o["status"] == "pending")}


PICK_DAYS = 60       # how far back the dashboard's order comparison goes


def by_brand(o, is_auto):
    """Pieces per brand on one order: the manager's, the app's, and what the owner approved.
    Titan's automatics are counted as a brand of their own (see alignment.automatics)."""
    d = o["doc"]
    lines = {str(ln["i"]): ln for ln in d.get("lines") or []}
    out = {}

    def add(ln, field, qty, name=None):
        code, cost = ln.get("brand"), ln.get("cost") or 0
        if code == "TI" and is_auto(ln.get("sku"), ln.get("dg")):
            name = AUTO_NAME
        name = str(name or BRANDS.get(code, code) or "No brand").upper()
        r = out.setdefault(name, {"brand": name, "manager": 0, "app": 0, "ordered": 0,
                                  "manager_cost": 0, "app_cost": 0, "ordered_cost": 0})
        r[field] += qty
        r[field + "_cost"] += qty * cost

    names, groups = {}, {}
    for c in d.get("compare") or []:
        names[c.get("brand")] = c.get("brand_name")
        groups[str(c["i"])] = c.get("dg")
        for who in ("manager", "app"):
            if c.get(who):
                add(c, who, c[who], c.get("brand_name"))
    for i, q in (d.get("final") or {}).items():
        ln = lines.get(str(i))
        if ln and q:
            add({**ln, "dg": groups.get(str(i))}, "ordered", q, names.get(ln.get("brand")))
    return sorted(out.values(), key=lambda r: (-r["ordered"], -r["manager"], -r["app"], r["brand"]))


def picks(user, conn):
    """For the dashboard: recent orders by brand, and how each side's past picks have sold."""
    stores = _svc().me(user, conn)["stores"]
    if not stores:
        return {"orders": [], "sold": [], "days": PICK_DAYS, "sold_fast_days": results.SOLD_FAST}
    rows = conn.execute("SELECT id FROM stock_orders WHERE store IN (%s) AND status NOT IN ('cancelled','returned') "
                        "ORDER BY id DESC LIMIT 200" % ",".join("?" * len(stores)), stores)
    loaded = [_load(conn, r["id"]) for r in rows]
    since = (date.fromisoformat(_today()) - timedelta(days=PICK_DAYS)).isoformat()
    cache, sold = {}, {}
    is_auto = automatics(_svc().load_alignment(conn))
    for o in loaded:
        r = _results(conn, o, cache)
        if r:
            sold.setdefault(o["store"], []).extend(r["lines"])
    return {"orders": [{"id": o["id"], "store": _store_name(o["store"]), "status": o["status"],
                        "date": o["doc"].get("quote_date") or o["created_at"][:10], "brands": by_brand(o, is_auto)}
                       for o in loaded if (o["doc"].get("quote_date") or o["created_at"][:10]) >= since],
            "sold": [{"store": _store_name(s), **results.summarize(ls)} for s, ls in sold.items()],
            "days": PICK_DAYS, "sold_fast_days": results.SOLD_FAST}


def pending_info(user, conn):
    """For the owner's dashboard banner: orders waiting for approval, and whether any has waited over a day."""
    if user["role"] != "owner":
        return None
    rows = conn.execute("SELECT created_at FROM stock_orders WHERE status='pending'").fetchall()
    if not rows:
        return None
    oldest = min(r["created_at"] for r in rows)
    waited = datetime.now(timezone.utc) - datetime.fromisoformat(oldest.replace("Z", "+00:00"))
    return {"count": len(rows), "overdue": waited > timedelta(days=1)}


def detail(user, conn, oid):
    o = _load(conn, oid)
    if not _visible(user, conn, o):
        return {"error": "Order not found."}, 404
    _recheck(conn, o)
    svc = _svc()
    cfg = get_settings(conn)
    d = o["doc"]
    m = svc.me(user, conn)
    lines = {str(ln["i"]): ln for ln in d["lines"]}
    recv, closed = d.get("received") or {}, set(d.get("closed") or [])
    is_auto = automatics(svc.load_alignment(conn))
    # Named here, not saved with the order, so older orders get it too.
    compare = [{**c, "brand_name": AUTO_NAME} if c.get("brand") == "TI" and is_auto(c.get("sku"), c.get("dg")) else c
               for c in d.get("compare") or []]
    tracking = []
    for i, q in (d.get("final") or {}).items():
        ln = lines.get(i, {})
        r = recv.get(i) or 0
        tracking.append({"i": int(i), "sku": ln.get("sku"), "brand": ln.get("brand"), "qty": q, "received": r,
                         "mrp": ln.get("mrp"), "cost": ln.get("cost"),
                         "status": "not_supplied" if i in closed and r < q else ("received" if r >= q else ("part" if r else "waiting"))})
    tracking.sort(key=lambda t: ["waiting", "part", "not_supplied", "received"].index(t["status"]))
    is_mgr = svc.can_upload(user, conn, o["store"])
    looks = seen(conn, o["store"]).get(o["id"], {}) if o["status"] == "in_transit" else {}
    return {"ok": True, "me": m, "order": {
        "seen": [{"i": int(i), "sku": lines[i]["sku"], **x} for i, x in looks.items()],
        **_summary(o, cfg), "compare": compare, "basis": d.get("basis"), "events": d.get("events"),
        "final": d.get("final"), "brands": by_brand(o, is_auto), "tracking": tracking, "filename": d.get("filename"),
        "can_decide": m["is_owner"] and o["status"] == "pending",
        "can_recall": m["is_owner"] and o["status"] == "returned",
        "newer": _newer_upload(conn, o) if o["status"] == "returned" else None,
        "can_send": is_mgr and o["status"] == "approved",
        "can_receive": is_mgr and o["status"] == "in_transit",
        "can_cancel": (m["is_owner"] or (is_mgr and o["created_by"] == user["id"])) and o["status"] in ("pending", "returned", "approved"),
        "has_file": o["status"] in ("approved", "in_transit", "received", "closed"),
        "results": _results(conn, o, {}),
    }}, 200


# ---- 2-4. actions -----------------------------------------------------------------------------

def _final_totals(o):
    d = o["doc"]
    lines = {str(ln["i"]): ln for ln in d["lines"]}
    fin = d.get("final") or {}
    return {"lines": len(fin), "pcs": sum(fin.values()),
            "cost": round(sum(q * lines[i]["cost"] for i, q in fin.items() if i in lines), 2),
            "mrp": round(sum(q * lines[i]["mrp"] for i, q in fin.items() if i in lines), 2)}


def _newer_upload(conn, o):
    """The latest order uploaded after this one from the same Titan quotation, or None."""
    nos = set(o["doc"].get("quote_nos") or [])
    for r in conn.execute("SELECT id FROM stock_orders WHERE store=? AND id>? AND status!='cancelled' ORDER BY id DESC",
                          (o["store"], o["id"])).fetchall():
        x = _load(conn, r["id"])
        if nos & set(x["doc"].get("quote_nos") or []):
            return {"id": x["id"], "status": x["status"], "by": x["doc"].get("by_name"), "at": x["created_at"]}
    return None


def act(user, conn, oid, body):
    o = _load(conn, oid)
    if not _visible(user, conn, o):
        return {"error": "Order not found."}, 404
    svc = _svc()
    body = body if isinstance(body, dict) else {}
    action = body.get("action")
    d = o["doc"]
    is_owner = user["role"] == "owner"
    is_mgr = svc.can_upload(user, conn, o["store"])
    note = str(body.get("note") or "").strip()[:500]
    offered = {str(ln["i"]): ln["qty"] for ln in d["lines"]}

    if action in ("approve", "return"):
        if not is_owner:
            return {"error": "Only an owner can approve orders."}, 403
        if o["status"] != "pending":
            return {"error": "This order has already been decided."}, 409
        if action == "return":
            if not note:
                return {"error": "Add a note for the manager saying what to change."}, 400
            o["status"] = "returned"
            d["decision"] = {"by": user["display_name"], "at": now_iso(), "mode": "returned", "note": note}
            _event(o, user, "Sent back to the manager", note=note)
        else:
            mode = body.get("mode")
            if mode == "manager":
                final = {str(ln["i"]): ln["approved"] for ln in d["lines"] if ln["approved"]}
            elif mode == "app":
                final = dict(d.get("app") or {})
            elif mode == "custom":
                final = {}
                for i, q in (body.get("lines") or {}).items():
                    i = str(i)
                    try:
                        q = float(q)
                    except (TypeError, ValueError):
                        return {"error": "Quantities must be numbers."}, 400
                    if i not in offered or q < 0 or q > max(offered[i], 1) * 5:
                        return {"error": "A quantity doesn't match the proposal."}, 400
                    if q:
                        final[i] = q
            else:
                return {"error": "Choose whose version to approve."}, 400
            if not final:
                return {"error": "Nothing is chosen to order."}, 400
            d["final"] = final
            o["status"] = "approved"
            d["decision"] = {"by": user["display_name"], "at": now_iso(), "mode": mode, "note": note}
            d["final_totals"] = _final_totals(o)
            label = {"manager": "the manager's version", "app": "the app's version", "custom": "a mix, line by line"}[mode]
            _event(o, user, f"Approved {label}", note=note, pcs=d["final_totals"]["pcs"], cost=d["final_totals"]["cost"])
    elif action == "recall":
        if not is_owner:
            return {"error": "Only an owner can recall an order."}, 403
        if o["status"] != "returned":
            return {"error": "Only an order that was sent back can be recalled."}, 409
        newer = _newer_upload(conn, o)
        if newer and not body.get("anyway"):
            return {"error": "The manager has already uploaded this proposal again. Open the new order instead.",
                    "newer": newer}, 409
        o["status"] = "pending"
        d.pop("decision", None)          # the note stays in the order's history
        d["checks"] = None               # check it against today's reports when it's next opened
        _event(o, user, "Recalled, waiting for approval again")
    elif action == "sent":
        if not is_mgr:
            return {"error": "Only the store's manager or an owner can do this."}, 403
        if o["status"] != "approved":
            return {"error": "Only an approved order can be marked sent."}, 409
        o["status"] = "in_transit"
        d["sent"] = {"by": user["display_name"], "at": now_iso()}
        _event(o, user, "Emailed to Titan's CFA")
    elif action == "receive":
        if not is_mgr:
            return {"error": "Only the store's manager or an owner can do this."}, 403
        if o["status"] != "in_transit":
            return {"error": "Only an order on its way can be received."}, 409
        recv = d.setdefault("received", {})
        fin = d.get("final") or {}
        changed = 0
        for i, q in (body.get("lines") or {}).items():
            i = str(i)
            if i not in fin:
                return {"error": "That line isn't on the order."}, 400
            try:
                q = float(q)
            except (TypeError, ValueError):
                return {"error": "Quantities must be numbers."}, 400
            q = min(max(q, 0), fin[i])
            if q != (recv.get(i) or 0):
                recv[i] = q
                changed += 1
        if body.get("all"):
            for i, q in fin.items():
                if (recv.get(i) or 0) < q:
                    recv[i] = q
                    changed += 1
        _event(o, user, "Updated what arrived", lines=changed)
        _finish_if_done(o, user)
    elif action == "receive_seen":
        if not is_mgr:
            return {"error": "Only the store's manager or an owner can do this."}, 403
        if o["status"] != "in_transit":
            return {"error": "Only an order on its way can be received."}, 409
        looks = seen(conn, o["store"]).get(o["id"], {})
        chosen = {str(i) for i in body.get("lines") or []} & set(looks)
        if not chosen:
            return {"error": "Tick the watches that have arrived."}, 400
        loose = svc.kv_get(conn, "arrivals") or []
        for i in chosen:
            x = looks[i]
            recv = d.setdefault("received", {})
            recv[i] = (recv.get(i) or 0) + x["qty"]
            d.setdefault("arrived", {}).setdefault(i, []).append([x["on"], x["qty"]])
            k, left = keys(next(ln["sku"] for ln in d["lines"] if str(ln["i"]) == i))[0], x["qty"]
            for a in loose:                       # the same pieces, if listed as arrived with no order
                if left > 0 and a["store"] == o["store"] and a.get("status") == "open" and not a.get("hint") \
                        and a["date"] > x["since"] and keys(a["sku"])[0] == k:
                    take = min(a["qty"], left)
                    a["qty"] -= take
                    left -= take
                    if a["qty"] <= 0:
                        a.update(status="matched", order=o["id"])
        svc.kv_set(conn, "arrivals", loose)
        _event(o, user, "Confirmed arrivals found in the stock history", lines=len(chosen), pcs=sum(looks[i]["qty"] for i in chosen))
        _finish_if_done(o, user)
    elif action == "close":
        if not is_mgr:
            return {"error": "Only the store's manager or an owner can do this."}, 403
        if o["status"] != "in_transit":
            return {"error": "Only an order on its way can be closed."}, 409
        left = _remaining(o)
        d["closed"] = sorted(set(d.get("closed") or []) | set(left))
        _event(o, user, "Closed the rest as not supplied", lines=len(left), pcs=sum(left.values()))
        _finish_if_done(o, user)
    elif action == "cancel":
        if not (is_owner or (is_mgr and o["created_by"] == user["id"])):
            return {"error": "You can't cancel this order."}, 403
        if o["status"] not in ("pending", "returned", "approved"):
            return {"error": "An order already sent to Titan can't be cancelled here."}, 409
        o["status"] = "cancelled"
        _event(o, user, "Cancelled", note=note)
    else:
        return {"error": "Unknown action."}, 400
    _save(conn, o)
    return {"ok": True, "status": o["status"]}, 200


def _finish_if_done(o, user):
    if o["status"] == "in_transit" and not _remaining(o):
        d = o["doc"]
        short = any((d.get("received") or {}).get(i, 0) < q for i, q in (d.get("final") or {}).items())
        o["status"] = "closed" if short else "received"
        _event(o, user, "All in" if not short else "Closed with lines not supplied")


def order_file(user, conn, oid, only_chosen=False):
    o = _load(conn, oid)
    if not _visible(user, conn, o):
        return None, None
    if o["status"] not in ("approved", "in_transit", "received", "closed"):
        return None, None
    d = o["doc"]
    final = {int(i): q for i, q in (d.get("final") or {}).items()}
    text = build_file(d["header"], d["rows"], final, only_chosen)
    name = f"Proposal_{_store_name(o['store']).replace(' ', '-')}_{(d.get('quote_date') or '')}_approved.csv"
    return text, name


# ---- the weekly alignment report --------------------------------------------------------------

def upload_alignment(user, conn, filename, data):
    svc = _svc()
    if not svc.me(user, conn)["can_upload"]:
        return {"error": "You can't upload reports."}, 403
    if not data:
        return {"error": "Choose the alignment report."}, 400
    a = parse_alignment(data, filename)
    if a.get("error"):
        return {"error": a["error"]}, 400
    prev = svc.load_alignment(conn) or {}
    if prev.get("date") and a["date"] < prev["date"]:
        return {"error": f"An older report than the one loaded ({prev['date']})."}, 400
    a.update({"uploaded_at": now_iso(), "by": user["display_name"], "filename": str(filename or "")[:120]})
    svc.kv_set(conn, "alignment", a)
    shelf.add_alignment(conn, svc, a)
    return {"ok": True, "date": a["date"], "stores": {k: len(v["groups"]) for k, v in a["stores"].items()},
            "designs": len(a["skus"])}, 200


# ---- delivery tracking from closing stock -------------------------------------------------------

def _qty_by_key(rows):
    m = {}
    for r in rows or []:
        k = keys(r.get("sku"))[0] if r.get("sku") else None
        if k:
            m[k] = m.get(k, 0) + float(r.get("qty") or 0)
    return m


def track_stock(conn, store_id, doc):
    """Called after a closing stock report is saved (browser upload or email import)."""
    svc = _svc()
    new_date = str(doc.get("reportDate") or "")[:10] or _today()
    history.record(conn, store_id, new_date, doc.get("rows"))
    snap_key = f"stock_snap:{store_id}"
    snap = svc.kv_get(conn, snap_key)
    new_qty = _qty_by_key(doc.get("rows"))
    if not snap or new_date < snap["date"]:
        if not snap:
            svc.kv_set(conn, snap_key, {"date": new_date, "qty": new_qty})
        return {"tracked": False}
    # Two files a day apart can carry the same date, so one dated the same as the last is compared too.
    # The same file again changes nothing.

    # Sales between the two reports (returns are negative), so a piece that arrived and sold is still seen.
    sold = {}
    for r in ((svc.read_report(conn, store_id, "sales") or {}).get("rows")) or []:
        d = str(r.get("date") or "")[:10]
        if snap["date"] < d <= new_date and r.get("sku"):
            k = keys(r["sku"])[0]
            sold[k] = sold.get(k, 0) + float(r.get("qty") or 0)
    old = snap["qty"]
    came, left = {}, {}
    for k in set(old) | set(new_qty) | set(sold):
        delta = new_qty.get(k, 0) - old.get(k, 0) + sold.get(k, 0)
        if delta > 0:
            came[k] = delta
        elif delta < 0:
            left[k] = -delta

    # Tick arrivals off open orders, oldest first.
    matched = 0
    for o in _open_orders(conn, store_id, ("in_transit",)):
        d = o["doc"]
        lines = {str(ln["i"]): ln for ln in d["lines"]}
        recv = d.setdefault("received", {})
        hit = 0
        for i, need in _remaining(o).items():
            ln = lines.get(i)
            if not ln:
                continue
            for k in keys(ln["sku"]):
                if came.get(k, 0) > 0:
                    take = min(came[k], need)
                    recv[i] = (recv.get(i) or 0) + take
                    d.setdefault("arrived", {}).setdefault(i, []).append([new_date, take])
                    came[k] -= take
                    hit += take
                    matched += take
                    break
        if hit:
            _event(o, None, f"Closing stock of {new_date} shows {hit:g} piece(s) arrived")
            _finish_if_done(o, None)
            _save(conn, o)

    # Whatever is left arrived with no order on record.
    drops = svc.kv_get(conn, "stock_drops") or {}
    stock_rows = {keys(r.get("sku"))[0]: r for r in doc.get("rows") or [] if r.get("sku")}
    arrivals = svc.kv_get(conn, "arrivals") or []
    new_items = 0
    for k, q in came.items():
        if q <= 0:
            continue
        hint = ""
        for other, dd in drops.items():
            if other == store_id or not dd.get("date"):
                continue
            if abs((date.fromisoformat(dd["date"]) - date.fromisoformat(new_date)).days) <= 3 and dd["keys"].get(k):
                hint = f"Likely a transfer from {_store_name(other)}"
        r = stock_rows.get(k) or {}
        arrivals.insert(0, {"id": f"{store_id}-{new_date}-{k}", "store": store_id, "store_name": _store_name(store_id),
                            "date": new_date, "sku": r.get("sku") or k, "desc": r.get("desc") or "",
                            "brand": r.get("brand") or "", "qty": q, "hint": hint, "status": "open"})
        new_items += 1
    seen, kept = set(), []
    for a in arrivals:
        if a["id"] not in seen:
            seen.add(a["id"])
            kept.append(a)
    svc.kv_set(conn, "arrivals", kept[:ARRIVALS_KEEP])
    drops[store_id] = {"date": new_date, "keys": left}
    svc.kv_set(conn, "stock_drops", drops)
    svc.kv_set(conn, snap_key, {"date": new_date, "qty": new_qty})
    return {"tracked": True, "matched": matched, "unrecorded": new_items}


def dismiss_arrival(user, conn, body):
    svc = _svc()
    aid = str((body or {}).get("id") or "")
    arrivals = svc.kv_get(conn, "arrivals") or []
    a = next((x for x in arrivals if x["id"] == aid), None)
    if not a or a["store"] not in svc.titan_stores(user, conn):
        return {"error": "Not found."}, 404
    if not svc.can_upload(user, conn, a["store"]):
        return {"error": "You can't change this."}, 403
    a["status"] = "reviewed"
    a["reviewed_by"] = user["display_name"]
    a["note"] = str((body or {}).get("note") or "")[:200]
    svc.kv_set(conn, "arrivals", arrivals)
    return {"ok": True}, 200
