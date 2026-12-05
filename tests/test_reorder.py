"""Re-order suggestions: grouping rules, quantities, the parser's buffer fields, and who sees what."""

from datetime import date, timedelta

import pytest

from stock import parse as P
from stock import reorder as R
from tests.test_stock import upload, world, xlsx_bytes  # noqa: F401  (world is a fixture)


def buf(sku, buffer, site=0, transit=0, status="Fast Seller", validity="Valid", brand="TI", sale_rate=0.0):
    return {"sku": sku, "site": site, "transit": transit, "shelf_age": 10, "status": status, "best_buy": "NORMAL",
            "pmr": "ACTIVE", "sale_rate": sale_rate, "buffer": buffer, "validity": validity, "desc": "Watch",
            "brand": brand, "band": "Above 10000", "replen": 3}


def sales(sku, n, day="2026-11-20", brand="TITAN", code="TI", mrp=10000):
    """n single-piece sales on n days running back from `day` (so they never look like a bulk order)."""
    end = date.fromisoformat(day)
    return [{"sku": sku, "date": (end - timedelta(days=i)).isoformat(), "type": "INV", "brand": brand,
             "brand_code": code, "cro": "Ram", "qty": 1, "mrp": mrp, "net": mrp} for i in range(n)]


def run(buffer_rows, sales_rows=(), stock_rows=()):
    rep = {"mall": {"buffer": {"rows": list(buffer_rows)}, "sales": {"rows": list(sales_rows)},
                    "stock": {"rows": list(stock_rows)}}}
    out = R.suggest(rep, ["mall"])
    return {i["sku"]: i for i in out["items"]}, out


def test_groups_and_quantities():
    items, out = run(
        [buf("A1", 1, validity="Expired Invalid"),            # sells, lapsed buffer -> ask Titan
         buf("B1", 2, site=1, validity="Valid"),              # sells 6 a month, buffer 2 -> bigger buffer
         buf("C1", 2, site=1, validity="Valid", status="Very Slow Seller"),   # short, valid -> Titan sends
         buf("D1", 1, validity="Expired Invalid", status="Very Slow Seller"), # short, not selling -> don't chase
         buf("E1", 1, site=1, validity="Valid"),              # at buffer, sold once -> nothing
         buf("F1", 1, validity="Newly Invalid", status="Fast Seller")],       # Titan rates it, sold once here -> ask
        sales("A1", 3, "2026-11-25") + sales("B1", 6, "2026-11-20") + sales("E1", 1) + sales("F1", 1)
        + sales("C1", 0) + [{"sku": "Z9", "date": "2026-11-30", "type": "INV", "brand": "TITAN", "brand_code": "TI",
                             "cro": "Ram", "qty": 1, "mrp": 100, "net": 100}])
    assert items["A1"]["group"] == "request" and items["A1"]["suggest"] == 3      # a month of sales
    assert items["B1"]["group"] == "raise" and items["B1"]["suggest"] == 5        # 6 a month - 1 in store
    assert items["C1"]["group"] == "auto" and items["C1"]["suggest"] == 1         # Titan's gap
    assert items["D1"]["group"] == "skip"
    assert "E1" not in items
    assert items["F1"]["group"] == "request" and items["F1"]["suggest"] == 1
    assert out["stores"][0]["sales_through"] == "2026-11-30"
    order = [i["group"] for i in out["items"]]
    assert order == sorted(order, key=["request", "raise", "auto", "skip"].index)


def test_titan_sale_rate_only_without_sales():
    with_sales, _ = run([buf("A1", 1, validity="Expired Invalid", sale_rate=0.3)], sales("A1", 1))
    assert with_sales["A1"]["suggest"] == 1                     # own sales: 1 a month, not Titan's 9
    no_sales, _ = run([buf("A1", 1, validity="Expired Invalid", sale_rate=0.3)])
    assert no_sales["A1"]["group"] == "request" and no_sales["A1"]["suggest"] == 9


def test_selling_but_not_on_titans_list_and_in_transit():
    items, _ = run([buf("A1", 2, transit=2, validity="Expired Invalid")],
                   sales("NU5555SL01", 4) + sales("A1", 4),
                   [{"sku": "NU5555SL01", "desc": "New one", "brand": "TITAN", "qty": 1, "ucp": 5000, "value": 5000}])
    x = items["5555SL01"]
    assert x["group"] == "request" and x["suggest"] == 3 and x["value"] == 15000 and x["brand"] == "TITAN"
    assert items["A1"]["suggest"] == 2                          # 4 a month - 2 on the way


def test_matches_titans_batch_prefix_and_values_from_stock():
    items, _ = run([buf("1234SL01", 1, validity="Newly Invalid")], sales("NU1234SL01", 2),
                   [{"sku": "NM1234SL01", "desc": "Old", "brand": "TITAN", "qty": 2, "ucp": 8000, "value": 16000}])
    assert items["1234SL01"]["sold30"] == 2 and items["1234SL01"]["mrp"] == 8000


def test_old_buffer_reports_ask_for_a_fresh_one():
    rep = {"mall": {"buffer": {"rows": [{"sku": "A1", "site": 0, "transit": 0, "shelf_age": 1, "status": "Fast Seller"}]}}}
    out = R.suggest(rep, ["mall"])
    assert out["stores"][0]["has_buffer"] and not out["stores"][0]["has_fields"] and out["items"] == []


def test_parser_keeps_buffer_size_and_validity():
    head = ["Buffer Size", "Stock Location", "SKU", "SKU Description", "Inventory at Transit", "Inventory at Site",
            "Replenishment Time", "Price Band", "Brand", "PMR Status", "EOSS-BEST BUY", "Validity_State",
            "Product Status", "Shelf Age", "Sale Rate"]
    row = [3, "WTAMW", "NU1830KL02", "Edge black", 1, 2, 3, "Above 10000", "ED", "ACTIVE", "NORMAL", "Valid",
           "Very Fast Seller", "1,017.00", 0.22]
    r = P.parse(xlsx_bytes([head, row]))
    assert r["kind"] == "buffer" and r["storeCode"] == "WTAMW"
    x = r["rows"][0]
    assert (x["buffer"], x["validity"], x["brand"], x["band"], x["replen"], x["shelf_age"]) == \
        (3, "Valid", "ED", "Above 10000", 3, 1017)


def test_who_sees_reorder(world, as_user):  # noqa: F811
    owner = as_user(world["owner"])
    assert upload(owner, "mall", "buffer", [buf("A1", 1, validity="Expired Invalid")]).status_code == 200
    assert upload(owner, "nirala", "buffer", [buf("N1", 1, validity="Expired Invalid")]).status_code == 200
    full = owner.get("/stock/api/reorder").get_json()
    assert {s["id"] for s in full["stores"]} == {"mall", "nirala", "fastrack"}
    mgr = as_user(world["nirala_mgr"]).get("/stock/api/reorder").get_json()
    assert [s["id"] for s in mgr["stores"]] == ["nirala"] and {i["store"] for i in mgr["items"]} <= {"Titan Nirala"}
    assert as_user(world["nirala_mgr"]).get("/stock/reorder").status_code == 200
    assert as_user(world["cro"]).get("/stock/reorder").status_code == 404
    assert as_user(world["cro"]).get("/stock/api/reorder").status_code == 404


def test_one_day_bulk_order_is_left_out():
    bulk = [dict(r, qty=30) for r in sales("NB7777PP01", 1, "2026-11-28")] + sales("NB7777PP01", 1, "2026-11-01")
    items, _ = run([buf("A1", 1, validity="Expired Invalid")],
                   bulk + sales("NB8888PP01", 1, "2026-11-28") * 1 + [dict(r, qty=20) for r in sales("NB8888PP01", 1, "2026-11-29")]
                   + [dict(r, qty=10) for r in sales("A1", 1, "2026-11-29")] + sales("A1", 2, "2026-11-10"))
    assert "7777PP01" not in items and "8888PP01" not in items       # one bulk order, no steady sales
    assert items["A1"]["suggest"] == 2 and "bulk" in items["A1"]["reason"] and items["A1"]["sold30"] == 12
