"""Watch orders: reading Titan's proposal, the app's pick, the comparison, owner approval,
the file for the CFA, delivery tracking from closing stock, and the alignment report."""

import io
import json
from datetime import date, timedelta

import openpyxl

from stock import orders as O
from stock.alignment import build as build_alignment
from stock.quote import build_file, parse_quote
from tests.test_stock import upload, world  # noqa: F401  (world is a fixture)

HEAD = ("QuotationNo,QuotationDate,QuotationItemNo,TOCLocation,CustomerCode,CustomerName,Material,Batch,Brand,"
        "QuotationQuantity,MRP,TotalMRP,MOP,TotalMOP,NetValue,OrginLoc,ApprovedQuantity")


def proposal(lines, store="WTAMW"):
    """lines: (material, brand, qty, mrp, approved)"""
    out = [HEAD]
    for n, (sku, brand, qty, mrp, appr) in enumerate(lines, 1):
        net = round(mrp * qty * 0.74, 2)
        out.append(f"260255358,20261205,{n},{store},1118979,TRADELYNK,{sku},,{brand},{qty},{mrp},{mrp * qty},"
                   f"{mrp},{mrp * qty},{net},WPUN1008,{appr if appr else ''}")
    return ("\r\n".join(out) + "\r\n").encode()


def sale(sku, n, day="2026-11-20", code="TI", brand="TITAN"):
    end = date.fromisoformat(day)
    return [{"sku": sku, "date": (end - timedelta(days=i)).isoformat(), "type": "INV", "brand": brand,
             "brand_code": code, "cro": "Ram", "qty": 1, "mrp": 10000, "net": 10000} for i in range(n)]


def stock(sku, qty, brand="TITAN"):
    return {"sku": sku, "desc": "Watch", "brand": brand, "qty": qty, "ucp": 10000, "value": 10000 * qty}


# ---- the proposal file ------------------------------------------------------------------------

def test_proposal_reads_and_writes_back_unchanged():
    raw = proposal([("NU1805NM01", "TI", 1, 9045, 1), ("TH1782756", "BR", 1, 15999, 0)])
    q = parse_quote(raw)
    assert q["store"] == "mall" and q["date"] == "2026-12-05" and q["quote_nos"] == ["260255358"]
    assert [ln["approved"] for ln in q["lines"]] == [1, 0] and q["lines"][0]["cost"] == round(9045 * 0.74, 2)
    assert build_file(q["header"], q["rows"], {0: 1}).encode() == raw          # same file back
    out = build_file(q["header"], q["rows"], {1: 2}).splitlines()
    assert out[1].endswith("WPUN1008,") and out[2].endswith("WPUN1008,2")
    assert len(build_file(q["header"], q["rows"], {1: 2}, only_chosen=True).splitlines()) == 2
    assert "error" in parse_quote(b"a,b\n1,2\n")


# ---- the app's pick ------------------------------------------------------------------------

def ctx_for(sales_here=(), sales_other=(), stock_rows=(), groups=None, skus=None, on_order=None, cfg=None):
    reports = {"mall": {"sales": {"rows": list(sales_here)}, "stock": {"rows": list(stock_rows)}},
               "nirala": {"sales": {"rows": list(sales_other)}}}
    al = {"stores": {"mall": {"groups": groups or []}}, "skus": skus or {}}
    return O.context("mall", reports, al, on_order or {}, O.settings(cfg), on_order or {})


def lines_of(*specs):
    return [{"i": i, "sku": s, "brand": b, "qty": q, "approved": a, "mrp": c / 0.74, "cost": c}
            for i, (s, b, q, c, a) in enumerate(specs)]


def test_pick_ranks_by_sales_and_leaves_out_the_wrong_lines():
    L = lines_of(("A1", "TI", 1, 10000, 0), ("B1", "TI", 1, 10000, 0), ("C1", "TI", 1, 10000, 0),
                 ("D1", "TI", 1, 10000, 0), ("E1", "TI", 2, 10000, 0), ("F1", "TI", 1, 10000, 0))
    ctx = ctx_for(sales_here=sale("A1", 2) + sale("B1", 1) + sale("C1", 1) + sale("E1", 7) + sale("F1", 1),
                  sales_other=sale("D1", 3),
                  stock_rows=[stock("C1", 1)], on_order={"F1": 1})
    picks, facts, spent = O.shortlist(L, ctx, 1_000_000)
    # C1 already in store and slow, F1 already on order, D1 sold only at the other store (not counted)
    assert set(picks) == {0, 1, 4}
    assert picks[4]["qty"] == 2                  # sold 7 here: two pieces
    assert spent == 40000


def test_budget_and_new_design_share():
    L = lines_of(("A1", "TI", 1, 120000, 0), ("B1", "TI", 1, 100000, 0), ("C1", "TI", 1, 90000, 0),
                 ("N1", "TI", 1, 25000, 0), ("N2", "TI", 1, 40000, 0))
    groups = [{"dg": "TI-GCLSQ", "norm": 10, "have": 5, "fill": 0.5, "gap": 5, "merch": 8}]
    skus = {k: ["TI-GCLSQ", "SUPERHEAD", ""] for k in ("N1", "N2", "A1", "B1", "C1")}
    ctx = ctx_for(sales_here=sale("A1", 3) + sale("B1", 2) + sale("C1", 1), groups=groups, skus=skus)
    picks, _, spent = O.shortlist(L, ctx, 300000)
    # A1 + B1 = 220k; C1 (90k) would pass 300k; N1 fits the 10% (30k) new-design share, N2 doesn't
    assert set(picks) == {0, 1, 3} and spent == 245000
    assert "New design, Titan rank Superhead" in picks[3]["reasons"]


def test_display_group_room_unless_proven():
    L = lines_of(("A1", "TI", 1, 1000, 0), ("B1", "TI", 1, 1000, 0), ("C1", "TI", 1, 1000, 0))
    groups = [{"dg": "TI-EDGE", "norm": 10, "have": 9, "fill": 0.9, "gap": 1, "merch": 12}]
    skus = {k: ["TI-EDGE", "BELLY", ""] for k in ("A1", "B1", "C1")}
    ctx = ctx_for(sales_here=sale("A1", 5) + sale("B1", 1) + sale("C1", 1), groups=groups, skus=skus)
    picks, _, _ = O.shortlist(L, ctx, 1_000_000)
    assert set(picks) == {0}                     # A1 (proven, 5 sold) goes in and fills the one free slot; B1, C1 wait


def test_flags_on_the_managers_lines():
    L = lines_of(("TH1", "BR", 1, 12000, 1), ("A1", "TI", 1, 10000, 1))
    groups = [{"dg": "TOMMY", "norm": 60, "have": 61, "fill": 1.0, "gap": 0, "merch": 233}]
    ctx = ctx_for(sales_here=sale("A1", 3) + sale("TH9", 1, code="BR", brand="TOMMY HILFIGER"),
                  stock_rows=[stock("TH5", 10, "TOMMY HILFIGER"), stock("A1", 1)],
                  groups=groups, skus={"TH1": ["TOMMY", "TAIL", ""]})
    picks, facts, _ = O.shortlist(L, ctx, 1_000_000)
    rows = {r["sku"]: r for r in O.compare(L, picks, facts, ctx)}
    assert rows["TH1"]["side"] == "manager"
    # TH1 was never in the store, so no sales is not held against it: a note, not a flag
    assert rows["TH1"]["flags"] == ["TOMMY display already full (61 of 60)",
                                    "TOMMY HILFIGER: 30 months of stock in store"]
    assert rows["TH1"]["history"] == "new" and rows["TH1"]["notes"][0].startswith("New to this store")
    assert rows["A1"]["side"] == "both" and rows["A1"]["flags"] == []   # in store, but sells 3 a month


def test_no_recent_sale_idle_restock_or_new():
    """No sale in 90 days means different things: in store and not selling (a warning), sold before
    but not in stock (restocking), or never sold here (new to the store)."""
    old = sale("R1", 4, day="2026-05-10")                         # sold 4 here in May, then ran out
    L = lines_of(("I1", "TI", 1, 10000, 1), ("R1", "TI", 1, 10000, 1), ("N1", "TI", 1, 10000, 1),
                 ("O1", "TI", 1, 10000, 1))
    ctx = ctx_for(sales_here=sale("A1", 2) + old, sales_other=sale("O1", 1, day="2026-06-01") + sale("Z9", 1),
                  stock_rows=[stock("I1", 2)])
    ctx["shelf"] = {"I1": 240}
    picks, facts, _ = O.shortlist(L, ctx, 1_000_000)
    rows = {r["sku"]: r for r in O.compare(L, picks, facts, ctx)}
    assert rows["I1"]["history"] == "idle"
    assert rows["I1"]["flags"] == ["In store and no sale here in 90 days (240 days on the shelf)"]
    assert rows["R1"]["history"] == "restock" and rows["R1"]["flags"] == []
    assert rows["R1"]["notes"] == ["Restocking: last sold here 10 May 2026 (4 sold)"]
    assert rows["O1"]["history"] == "new"        # sold only at the other store: new to this one
    assert rows["N1"]["history"] == "new" and rows["N1"]["flags"] == []
    # R1 sold well before it ran out, so the app picks it as a proven seller; N1 and O1 are not picked
    assert set(picks) == {1} and "Restocking: last sold here 10 May 2026 (4 sold)" in picks[1]["reasons"]


def test_titans_buffer_on_each_line():
    """Titan's buffer for the store: a manager's line is flagged when the store already holds it (in
    store + on the way + on order); a design below it is still picked though one is in store."""
    L = lines_of(("B1", "TI", 1, 10000, 1), ("B2", "TI", 1, 10000, 0))
    ctx = ctx_for(sales_here=sale("B1", 1) + sale("B2", 1), stock_rows=[stock("B1", 1), stock("B2", 1)])
    ctx["buffers"] = {"B1": {"buffer": 2, "transit": 1}, "B2": {"buffer": 2, "transit": 0}}
    picks, facts, _ = O.shortlist(L, ctx, 1_000_000)
    rows = {r["sku"]: r for r in O.compare(L, picks, facts, ctx)}
    assert rows["B1"]["buffer"] == 2 and rows["B1"]["transit"] == 1
    assert rows["B1"]["flags"] == ["Already at Titan's buffer of 2 (1 in store, 1 on the way)"]
    assert 0 not in picks                                   # B1 holds its buffer
    assert "Below Titan's buffer (1 of 2)" in picks[1]["reasons"]   # B2: 1 in store, buffer 2


def test_titans_rating_at_this_store():
    """Titan's rating at this store: a fast one helps the app's pick. Slow and Very Slow designs still
    sell (checked against our sales), so only No Consumption flags the manager's line."""
    L = lines_of(("T1", "TI", 1, 10000, 1), ("T2", "TI", 1, 10000, 0), ("T3", "TI", 1, 10000, 0),
                 ("T4", "TI", 1, 10000, 1), ("T5", "TI", 1, 10000, 1))
    ctx = ctx_for(sales_here=sale("T1", 1) + sale("T2", 1) + sale("T3", 1) + sale("T4", 1) + sale("T5", 1))
    tag = lambda t: {"buffer": 0, "transit": 0, "tag": t}
    ctx["buffers"] = {"T1": tag("No Consumption Stock Positive"), "T2": tag("Very Fast Seller"), "T3": tag("No Stock"),
                      "T4": tag("Very Slow Seller"), "T5": tag("Slow Seller")}
    picks, facts, _ = O.shortlist(L, ctx, 1_000_000)
    rows = {r["sku"]: r for r in O.compare(L, picks, facts, ctx)}
    assert rows["T1"]["flags"] == ["Titan: in stock here with no recent sale (No Consumption)"]
    assert rows["T4"]["flags"] == [] and rows["T5"]["flags"] == []
    assert rows["T4"]["tag"] == "Very Slow Seller" and rows["T4"]["status"] == "Very Slow Seller"
    assert "Titan: Very Fast Seller here" in picks[1]["reasons"]
    # very fast > slow (as medium) > very slow = unrated > no consumption
    assert O._score(facts[1]) > O._score(facts[4]) > O._score(facts[3]) == O._score(facts[2]) > O._score(facts[0])


def monthly(sku, months, end="2026-11-20"):
    """One sale in each of the last `months` months."""
    e = date.fromisoformat(end)
    return [r for m in range(months) for r in sale(sku, 1, day=(e - timedelta(days=30 * m)).isoformat())]


def test_steady_sellers_rank_higher_and_count_as_proven():
    """Months sold in the last 12 count alongside the 90-day figure (back-test, Dec 2026: a design that
    sold in 7+ of 12 months sold again within 90 days 80% of the time; in 2-3 months, 37%)."""
    L = lines_of(("S1", "TI", 1, 10000, 0), ("B1", "TI", 1, 10000, 0))
    groups = [{"dg": "TI-X", "norm": 10, "have": 10, "fill": 1.0}]            # the display is full
    ctx = ctx_for(sales_here=monthly("S1", 8) + sale("B1", 3), groups=groups,
                  skus={"S1": ["TI-X", "TAIL", ""], "B1": ["TI-X", "TAIL", ""]})
    picks, facts, _ = O.shortlist(L, ctx, 1_000_000)
    assert (facts[0]["months12"], facts[0]["s90"]) == (8, 3) and facts[1]["months12"] == 1
    assert O._score(facts[0]) > O._score(facts[1])                           # same 90 days, steadier year
    assert "Sold in 8 of the last 12 months" in picks[0]["reasons"]
    # two sales in 90 days is under the proven bar, but 6 months of the last 12 is proven: display limit skipped
    L2 = lines_of(("S2", "TI", 1, 10000, 0), ("B2", "TI", 1, 10000, 0))
    ctx2 = ctx_for(sales_here=monthly("S2", 6, end="2026-10-20") + sale("B2", 2), groups=groups,
                   skus={"S2": ["TI-X", "TAIL", ""], "B2": ["TI-X", "TAIL", ""]})
    picks2, facts2, _ = O.shortlist(L2, ctx2, 1_000_000)
    assert facts2[0]["s90"] == 2 and facts2[0]["months12"] == 6 and set(picks2) == {0}


def test_new_designs_ranked_by_family_and_brand_here():
    """A design never sold here goes by how its family and brand sell at this store (back-test: 10-15%
    sold within 90 days when the family sells here, 1% when it doesn't)."""
    L = lines_of(("1843KM09", "TI", 1, 10000, 0),      # family 1843 sells here; Titan ranks it only Tail
                 ("7777SL01", "TI", 1, 10000, 0),      # top rank, but its family never sold here
                 ("5555SL01", "BR", 1, 10000, 1))      # manager's pick: family and brand unknown here
    groups = [{"dg": "TI-X", "norm": 10, "have": 5, "fill": 0.5}]
    ctx = ctx_for(sales_here=sale("1843SL02", 4) + sale("1843NL01", 2, day="2026-06-01") + sale("A1", 1), groups=groups,
                  skus={"1843KM09": ["TI-X", "TAIL", ""], "7777SL01": ["TI-X", "HEAD", ""], "5555SL01": ["TI-X", "TAIL", ""]},
                  cfg={"new_share": 0.5})
    picks, facts, _ = O.shortlist(L, ctx, 30000)                             # room for one new design
    assert facts[0]["family"] == "1843" and facts[0]["fam365"] == 6 and facts[1]["fam365"] == 0
    assert facts[0]["brand_share"] == 1.0 and facts[2]["brand_share"] == 0
    assert O._score(facts[0]) > O._score(facts[1])
    assert set(picks) == {0}
    assert picks[0]["reasons"][0] == "New here; other 1843 models sold 6 here in 12 months"
    assert "Titan is 100% of this store's watch sales" in picks[0]["reasons"]
    rows = {r["sku"]: r for r in O.compare(L, picks, facts, ctx)}
    assert rows["5555SL01"]["notes"][1] == "No other 5555 model has sold here in 12 months"
    assert rows["1843KM09"]["notes"][1] == "Other 1843 models sold 6 here in 12 months"
    assert rows["5555SL01"]["flags"] == []                                   # a note, not a warning


# ---- the flow, through the site ------------------------------------------------------------

def post_proposal(c, raw, store=None):
    data = {"file": (io.BytesIO(raw), "proposal.csv")}
    if store:
        data["store"] = store
    return c.post("/stock/api/orders", data=data, content_type="multipart/form-data")


def test_upload_approve_send_and_track(world, as_user, conn):  # noqa: F811
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    assert upload(mgr, "mall", "sales", sale("NU1805NM01", 4) + sale("NU2656WM01", 2)).status_code == 200
    assert upload(mgr, "mall", "stock", [stock("NM9999SL01", 3)], reportDate="2026-12-01").status_code == 200

    raw = proposal([("NU1805NM01", "TI", 1, 9045, 0), ("NU2656WM01", "TI", 1, 3185, 1), ("TH1782756", "BR", 1, 15999, 1)])
    assert post_proposal(mgr, proposal([("NU1805NM01", "TI", 1, 9045, 0)])).status_code == 400   # nothing approved
    assert post_proposal(mgr, raw, "nirala").status_code == 400                                  # wrong store
    assert post_proposal(as_user(world["nirala_mgr"]), raw).status_code == 403
    r = post_proposal(mgr, raw)
    assert r.status_code == 200
    oid = r.get_json()["id"]

    d = owner.get(f"/stock/api/orders/{oid}").get_json()["order"]
    assert d["status"] == "pending" and d["can_decide"]
    sides = {c["sku"]: c["side"] for c in d["compare"]}
    assert sides == {"NU1805NM01": "app", "NU2656WM01": "both", "TH1782756": "manager"}
    assert as_user(world["nirala_mgr"]).get(f"/stock/api/orders/{oid}").status_code == 404
    assert as_user(world["cro"]).get("/stock/orders").status_code == 404
    assert mgr.post(f"/stock/api/orders/{oid}", json={"action": "approve", "mode": "manager"}).status_code == 403
    assert mgr.get(f"/stock/orders/{oid}/file").status_code == 404                               # not approved yet
    assert "waiting for your approval" in owner.get("/stock").get_data(as_text=True)
    assert owner.post(f"/stock/api/orders/{oid}", json={"action": "return"}).status_code == 400  # needs a note

    # Owner keeps the shared line, swaps Tommy for the app's pick
    r = owner.post(f"/stock/api/orders/{oid}", json={"action": "approve", "mode": "custom", "lines": {"0": 1, "1": 1}})
    assert r.status_code == 200 and r.get_json()["status"] == "approved"
    f = mgr.get(f"/stock/orders/{oid}/file")
    rows = f.get_data(as_text=True).splitlines()
    assert f.status_code == 200 and rows[1].endswith(",1") and rows[2].endswith(",1") and rows[3].endswith("WPUN1008,")
    assert mgr.post(f"/stock/api/orders/{oid}", json={"action": "sent"}).get_json()["status"] == "in_transit"

    # Next day: one NU1805NM01 arrived and sold the same day, NU2656WM01 not yet; a stranger arrived too
    upload(mgr, "mall", "sales", sale("NU1805NM01", 4) + sale("NU2656WM01", 2) + sale("NU1805NM01", 1, "2026-12-02"))
    upload(mgr, "mall", "stock", [stock("NM9999SL01", 3), stock("NU4444SL01", 2)], reportDate="2026-12-02")
    d = mgr.get(f"/stock/api/orders/{oid}").get_json()["order"]
    assert d["status"] == "in_transit" and d["part"] and d["received_pcs"] == 1
    lst = mgr.get("/stock/api/orders").get_json()
    assert [(a["sku"], a["qty"]) for a in lst["arrivals"]] == [("NU4444SL01", 2)]
    aid = lst["arrivals"][0]["id"]
    assert mgr.post("/stock/api/arrivals", json={"id": aid}).status_code == 200
    assert mgr.get("/stock/api/orders").get_json()["arrivals"] == []

    # The rest never comes: close it
    r = mgr.post(f"/stock/api/orders/{oid}", json={"action": "close"})
    assert r.get_json()["status"] == "closed"
    d = mgr.get(f"/stock/api/orders/{oid}").get_json()["order"]
    assert {t["sku"]: t["status"] for t in d["tracking"]} == {"NU1805NM01": "received", "NU2656WM01": "not_supplied"}
    # How it sold: the piece that arrived on 2 Dec sold the same day
    res = d["results"]
    assert [(ln["sku"], ln["arrived"], ln["sold_days"]) for ln in res["lines"]] == [("NU1805NM01", "2026-12-02", [0])]
    assert res["summary"]["all"]["fast"] == 1
    track = mgr.get("/stock/api/orders").get_json()["results"]
    assert track[0]["store"] == "mall" and track[0]["all"]["sold"] == 1


def test_received_by_hand_late_and_transfers(world, as_user, conn):  # noqa: F811
    owner, mgr, nmgr = as_user(world["owner"]), as_user(world["mall_mgr"]), as_user(world["nirala_mgr"])
    upload(mgr, "mall", "sales", sale("NU1805NM01", 4))
    oid = post_proposal(mgr, proposal([("NU1805NM01", "TI", 2, 9045, 2)])).get_json()["id"]
    owner.post(f"/stock/api/orders/{oid}", json={"action": "approve", "mode": "manager"})
    mgr.post(f"/stock/api/orders/{oid}", json={"action": "sent"})
    # sent 12 days ago -> late
    row = conn.execute("SELECT doc FROM stock_orders WHERE id=?", (oid,)).fetchone()
    doc = json.loads(row["doc"])
    doc["sent"]["at"] = (date.today() - timedelta(days=12)).isoformat() + "T10:00:00.000Z"
    conn.execute("UPDATE stock_orders SET doc=? WHERE id=?", (json.dumps(doc), oid))
    conn.commit()
    assert mgr.get(f"/stock/api/orders/{oid}").get_json()["order"]["late"]
    r = mgr.post(f"/stock/api/orders/{oid}", json={"action": "receive", "lines": {"0": 2}})
    assert r.get_json()["status"] == "received"

    # A design leaves Nirala and turns up at the Mall: flagged as a likely transfer
    upload(nmgr, "nirala", "stock", [stock("NU7777SL01", 2)], reportDate="2026-12-01")
    upload(mgr, "mall", "stock", [stock("NM9999SL01", 1)], reportDate="2026-12-01")
    upload(nmgr, "nirala", "stock", [stock("NU7777SL01", 1)], reportDate="2026-12-02")
    upload(mgr, "mall", "stock", [stock("NM9999SL01", 1), stock("NU7777SL01", 1)], reportDate="2026-12-02")
    arr = owner.get("/stock/api/orders").get_json()["arrivals"]
    assert arr[0]["sku"] == "NU7777SL01" and arr[0]["hint"] == "Likely a transfer from Titan Nirala"


def test_settings_and_alignment_upload(world, as_user):  # noqa: F811
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    assert mgr.post("/stock/api/order-settings", json={"budget": {"mall": 1}}).status_code == 403
    r = owner.post("/stock/api/order-settings", json={"budget": {"mall": 250000}, "new_share": 0.2, "late_days": 7})
    assert r.get_json()["settings"]["budget"]["mall"] == 250000 and r.get_json()["settings"]["late_days"] == 7

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Active Line"
    ws.append([None, None, "WDJCE"])
    ws.append([])
    ws.append(["L.SKU", "SKU Description", "UCP", "Item Category"])
    ws.append(["NU9999SL01", "TI-WATCH", 5000, "SUPERHEAD"])
    ws = wb.create_sheet("Buffers")
    ws.append(["Stock Location", "SKU", "DG", "Item Category", "Product Status", "Buffer Size"])
    ws.append(["WTAMW", "NU2656WM01", "TI-LKARI", "HEAD", "Fast Seller", 1])
    ws = wb.create_sheet("Alignment")
    ws.append([None, None, None, 140000])
    ws.append(["Store Code", "Channel", "Store Category", "Priority", "Display Group", "AUCP", "Display Norms",
               "Display Value", "Mercha0dise Count", "Total Merchandise Align%", "Total Merchandise Gap", "Total SAS",
               "SAS Count", "Total SAS Align%", "Total SAS + SIT", "SAS + SIT Count"])
    ws.append(["WTAMW", "WOT", "C", "P2", "TI-LKARI", 3027, 40, 1, 55, 1, 15, 9, 9, 0.2, 10, 10])
    ws.append(["WXXXW", "WOT", "C", "P2", "TI-LKARI", 3027, 40, 1, 55, 1, 15, 9, 9, 0.2, 10, 10])
    out = io.BytesIO()
    wb.save(out)
    r = mgr.post("/stock/api/alignment", data={"file": (io.BytesIO(out.getvalue()), "West2 Merchandise Alignment Report 011226.xlsx")},
                 content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["date"] == "2026-12-01" and r.get_json()["stores"] == {"mall": 1}
    al = owner.get("/stock/api/orders").get_json()["alignment"]
    assert al["date"] == "2026-12-01"
    bad = mgr.post("/stock/api/alignment", data={"file": (io.BytesIO(b"nope"), "x.xlsb")}, content_type="multipart/form-data")
    assert bad.status_code == 400


def test_alignment_build_keeps_our_stores_and_a_design_map():
    a = build_alignment({
        "Alignment": iter([[None], ["Store Code", "Display Group", "Display Norms", "Mercha0dise Count", "SAS + SIT Count"],
                           ["WTLMW", "TI-GSMRT", 35, 26, 21], ["OTCBE", "CLOCKS", 12, 30, 27]]),
        "Buffers": iter([["SKU", "DG", "Item Category", "Product Status"], ["NU2656WM01", "TI-LKARI", "HEAD", "EOL"]]),
        "Active Line": iter([[None], [None], ["L.SKU", "Item Category"], ["NU9999SL01", "SUPERHEAD"]]),
    })
    assert a["stores"] == {"nirala": {"groups": [{"dg": "TI-GSMRT", "norm": 35, "merch": 26, "have": 21,
                                                  "fill": 0.6, "gap": 14}]}}
    assert a["skus"]["2656WM01"] == ["TI-LKARI", "HEAD", "EOL"] and a["skus"]["9999SL01"] == ["", "SUPERHEAD", ""]


def test_a_pending_order_from_before_is_checked_again(world, as_user, conn):  # noqa: F811
    """Orders uploaded before the new and restock labels get them the next time they are opened."""
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    assert upload(mgr, "mall", "sales", sale("NU1805NM01", 4)).status_code == 200
    oid = post_proposal(mgr, proposal([("NU1805NM01", "TI", 1, 9045, 0), ("TH1782756", "BR", 1, 15999, 1)])).get_json()["id"]
    doc = json.loads(conn.execute("SELECT doc FROM stock_orders WHERE id=?", (oid,)).fetchone()[0])
    for c in doc["compare"]:                       # as the old checks stored it
        c.pop("notes", None)
        c.pop("history", None)
        if c["sku"] == "TH1782756":
            c["flags"] = ["No sale at either store in 90 days"]
    doc.pop("checks")
    conn.execute("UPDATE stock_orders SET doc=? WHERE id=?", (json.dumps(doc), oid))
    conn.commit()
    d = owner.get(f"/stock/api/orders/{oid}").get_json()["order"]
    th = next(c for c in d["compare"] if c["sku"] == "TH1782756")
    assert th["history"] == "new" and th["flags"] == [] and th["notes"][0].startswith("New to this store")
    assert json.loads(conn.execute("SELECT doc FROM stock_orders WHERE id=?", (oid,)).fetchone()[0])["checks"] == 13


def test_history_on_every_line_and_end_of_life():
    """A sale just outside the 90 days still shows in the line's history, and a design Titan is
    discontinuing (EOL) is flagged on the manager's line and left out of the app's pick unless proven."""
    L = lines_of(("E1", "ED", 1, 10000, 1), ("E2", "ED", 1, 10000, 0))
    ctx = ctx_for(sales_here=sale("E1", 1, day="2026-08-01") + sale("A1", 1),
                  sales_other=sale("E1", 1, day="2026-11-10") + sale("E2", 2),
                  skus={"E1": ["TI-EDGE", "TAIL", "EOL"], "E2": ["TI-EDGE", "TAIL", "EOL"]})
    picks, facts, _ = O.shortlist(L, ctx, 1_000_000)
    rows = {r["sku"]: r for r in O.compare(L, picks, facts, ctx)}
    e1 = rows["E1"]
    assert (e1["s90"], e1["o90"], e1["total_here"], e1["last_here"]) == (0, 1, 1, "2026-08-01")
    assert e1["history"] == "restock" and e1["status"] == "EOL"   # judged on this store alone
    assert e1["flags"] == ["Titan: end of life (being discontinued)"]
    assert "E2" not in rows                       # EOL and not a proven seller here: the app leaves it


def test_already_on_order_names_the_order(world, as_user, conn):  # noqa: F811
    """The flag says which open orders hold the pieces, by proposal date, and drops them once received."""
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    raw = proposal([("NU1805NM01", "TI", 2, 9045, 1), ("TH1782756", "BR", 1, 15999, 1)])
    first = post_proposal(mgr, raw).get_json()["id"]
    owner.post(f"/stock/api/orders/{first}", json={"action": "approve", "mode": "manager"})
    second = post_proposal(mgr, raw.replace(b",20261205,", b",20261212,").replace(b"260255358", b"260255999")).get_json()["id"]

    def line(oid):
        d = owner.get(f"/stock/api/orders/{oid}").get_json()["order"]
        return next(c for c in d["compare"] if c["sku"] == "NU1805NM01")
    c = line(second)
    assert "Already on order (1)" in c["flags"]
    assert c["on_orders"] == [{"id": first, "date": "2026-12-05", "sent": None, "ordered": 1, "received": 0,
                               "left": 1, "received_on": None}]

    # Both open: a third proposal lists the two orders, oldest first, with the day the first was sent.
    mgr.post(f"/stock/api/orders/{first}", json={"action": "sent"})
    owner.post(f"/stock/api/orders/{second}", json={"action": "approve", "mode": "manager"})
    third = post_proposal(mgr, raw.replace(b",20261205,", b",20261219,").replace(b"260255358", b"260256000")).get_json()["id"]
    refs = line(third)["on_orders"]
    assert [(r["id"], r["date"], r["left"]) for r in refs] == [(first, "2026-12-05", 1), (second, "2026-12-12", 1)]
    assert refs[0]["sent"] and refs[1]["sent"] is None


def test_on_order_follows_what_was_received(world, as_user, conn):  # noqa: F811
    """A waiting order is brought up to date as another order's pieces come in."""
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    raw = proposal([("NU1805NM01", "TI", 2, 9045, 2), ("TH1782756", "BR", 1, 15999, 1)])
    first = post_proposal(mgr, raw).get_json()["id"]
    owner.post(f"/stock/api/orders/{first}", json={"action": "approve", "mode": "manager"})
    mgr.post(f"/stock/api/orders/{first}", json={"action": "sent"})
    second = post_proposal(mgr, raw.replace(b",20261205,", b",20261212,").replace(b"260255358", b"260255999")).get_json()["id"]

    def line():
        d = owner.get(f"/stock/api/orders/{second}").get_json()["order"]
        return next(c for c in d["compare"] if c["sku"] == "NU1805NM01")

    def state(c):
        return [(r["ordered"], r["received"], r["left"]) for r in c["on_orders"]]
    assert state(line()) == [(2, 0, 2)] and "Already on order (2)" in line()["flags"]
    mgr.post(f"/stock/api/orders/{first}", json={"action": "receive", "lines": {"0": 1}})
    assert state(line()) == [(2, 1, 1)] and "Already on order (1)" in line()["flags"]
    # All in: no longer on order, but the receipt still shows.
    mgr.post(f"/stock/api/orders/{first}", json={"action": "receive", "lines": {"0": 2}})
    assert state(line()) == [(2, 2, 0)] and not any(f.startswith("Already on order") for f in line()["flags"])


def test_a_line_never_supplied_is_not_shown_as_received(world, as_user, conn):  # noqa: F811
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    raw = proposal([("NU1805NM01", "TI", 2, 9045, 1)])
    first = post_proposal(mgr, raw).get_json()["id"]
    owner.post(f"/stock/api/orders/{first}", json={"action": "approve", "mode": "manager"})
    mgr.post(f"/stock/api/orders/{first}", json={"action": "sent"})
    mgr.post(f"/stock/api/orders/{first}", json={"action": "close"})
    second = post_proposal(mgr, raw.replace(b",20261205,", b",20261212,").replace(b"260255358", b"260255999")).get_json()["id"]
    c = owner.get(f"/stock/api/orders/{second}").get_json()["order"]["compare"][0]
    assert c["on_orders"] == [] and not any("on order" in f for f in c["flags"])


def test_dashboard_shows_picks_by_brand(world, as_user, conn, now):  # noqa: F811
    from datetime import datetime
    now.set(datetime(2026, 12, 6, 12, 0))
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    upload(mgr, "mall", "sales", sale("NU1805NM01", 4))
    upload(mgr, "mall", "stock", [stock("NM9999SL01", 3)])
    raw = proposal([("NU1805NM01", "TI", 1, 9045, 0), ("NU2656WM01", "TI", 2, 3185, 2),
                    ("TH1782756", "BR", 1, 15999, 1), ("NU2653NC01", "ED", 1, 26995, 1)])
    oid = post_proposal(mgr, raw).get_json()["id"]
    got = owner.get("/stock/api/picks").get_json()
    b = {x["brand"]: x for x in got["orders"][0]["brands"]}
    assert (b["TITAN"]["manager"], b["TOMMY HILFIGER"]["manager"], b["EDGE"]["manager"]) == (2, 1, 1)
    assert b["TITAN"]["app"] == 1 and sum(x["ordered"] for x in b.values()) == 0

    idx = {c["sku"]: c["i"] for c in owner.get(f"/stock/api/orders/{oid}").get_json()["order"]["compare"]}
    r = owner.post(f"/stock/api/orders/{oid}", json={"action": "approve", "mode": "custom", "lines": {
        str(idx["NU2656WM01"]): 2, str(idx["NU2653NC01"]): 1, str(idx["NU1805NM01"]): 1}})
    assert r.status_code == 200, r.get_json()
    brands = owner.get(f"/stock/api/orders/{oid}").get_json()["order"]["brands"]
    assert [(x["brand"], x["ordered"]) for x in brands] == [("TITAN", 3), ("EDGE", 1), ("TOMMY HILFIGER", 0)]
    assert brands[1]["ordered_cost"] == round(26995 * 0.74, 2)
    # each login sees only its own stores
    assert as_user(world["nirala_mgr"]).get("/stock/api/picks").get_json()["orders"] == []
    assert as_user(world["cro"]).get("/stock/api/picks").status_code in (302, 403, 404)


def test_titan_automatics_are_a_brand_of_their_own(world, as_user, conn, now):  # noqa: F811
    from datetime import datetime

    from stock import service as svc
    from stock.alignment import automatics
    now.set(datetime(2026, 12, 6, 12, 0))
    al = {"date": "2026-12-01", "stores": {}, "pieces": True, "skus": {
        "10076BM03": ["TI-AUTO", "HEAD", ""], "90110NL01": ["TI-AUTO", "HEAD", ""],
        "1805NM01": ["TI-GCLSQ", "HEAD", ""], "5000QM01": ["TI-AUTO", "", ""], "5000QM02": ["TI-GCLSQ", "", ""]}}
    is_auto = automatics(al)
    assert is_auto("10076BM03") and is_auto("NU90110NL02")          # not listed yet: goes by its case number
    assert not is_auto("NU1805NM01") and not is_auto("5000WL09") and not is_auto("7777QM01")
    assert is_auto("7777QM01", "TI-AUTO") and not automatics(None)("10076BM03")

    svc.kv_set(conn, "alignment", al)
    conn.commit()
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    raw = proposal([("10076BM03", "TI", 1, 51995, 1), ("NU90110NL02", "TI", 1, 21975, 1), ("NU1805NM01", "TI", 1, 9045, 1)])
    oid = post_proposal(mgr, raw).get_json()["id"]
    assert owner.post(f"/stock/api/orders/{oid}", json={"action": "approve", "mode": "manager"}).status_code == 200
    o = owner.get(f"/stock/api/orders/{oid}").get_json()["order"]
    assert [(b["brand"], b["ordered"]) for b in o["brands"]] == [("TITAN AUTOMATIC", 2), ("TITAN", 1)]
    assert [(b["brand"], b["manager"]) for b in owner.get("/stock/api/picks").get_json()["orders"][0]["brands"]] \
        == [("TITAN AUTOMATIC", 2), ("TITAN", 1)]
    assert {c["sku"]: c["brand_name"] for c in o["compare"]}["NU90110NL02"] == "TITAN AUTOMATIC"


def test_owner_recalls_an_order_they_sent_back(world, as_user, conn):  # noqa: F811
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    raw = proposal([("NU1805NM01", "TI", 1, 9045, 1)])
    oid = post_proposal(mgr, raw).get_json()["id"]
    url = f"/stock/api/orders/{oid}"
    assert owner.post(url, json={"action": "recall"}).status_code == 409             # not sent back
    assert owner.post(url, json={"action": "return", "note": "Fewer Titans"}).status_code == 200
    assert owner.get(url).get_json()["order"]["can_recall"] and not mgr.get(url).get_json()["order"]["can_recall"]
    assert mgr.post(url, json={"action": "recall"}).status_code == 403
    assert as_user(world["omkar"]).post(url, json={"action": "recall"}).status_code == 403

    assert owner.post(url, json={"action": "recall"}).status_code == 200
    o = owner.get(url).get_json()["order"]
    assert o["status"] == "pending" and o["can_decide"] and not o["can_recall"] and o["decision"] is None
    assert [e["what"] for e in o["events"]][-2:] == ["Sent back to the manager", "Recalled, waiting for approval again"]
    assert o["events"][-2]["note"] == "Fewer Titans"

    # the manager already uploaded it again: say so, and recall only when told to
    owner.post(url, json={"action": "return", "note": "Again"})
    new = post_proposal(mgr, raw).get_json()["id"]
    assert owner.get(url).get_json()["order"]["newer"]["id"] == new
    r = owner.post(url, json={"action": "recall"})
    assert r.status_code == 409 and r.get_json()["newer"]["id"] == new
    owner.post(f"/stock/api/orders/{new}", json={"action": "cancel"})
    assert owner.get(url).get_json()["order"]["newer"] is None                       # cancelled ones don't count
    new = post_proposal(mgr, raw).get_json()["id"]
    assert owner.post(url, json={"action": "recall", "anyway": True}).status_code == 200
    assert owner.post(url, json={"action": "approve", "mode": "manager"}).status_code == 200
