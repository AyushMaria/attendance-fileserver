"""Shelf ages on the dashboard come from the weekly alignment report (a store's buffer report only if
newer), moved on by the days since the report; the old buffer report still parses if uploaded."""

from stock import parse as P
from stock import service as S
from stock.alignment import build as build_alignment
from tests.test_stock import upload, world, xlsx_bytes  # noqa: F401  (world is a fixture)

BUF_HEAD = ["Stock Location", "SKU", "DG", "Item Category", "Product Status", "Inventory at Site",
            "Inventory at Transit", "Shelf Age", "EOSS-BEST BUY", "Buffer Size"]


def alignment(rows, date="2026-12-01"):
    a = build_alignment({"Alignment": iter([["Store Code", "Display Group", "Display Norms", "SAS + SIT Count"],
                                            ["WTAMW", "TI-GREGL", 10, 8]]),
                         "Buffers": iter([BUF_HEAD] + rows)})
    a["date"] = date
    a["uploaded_at"] = "2026-12-01T05:00:00.000Z"
    a["by"] = "Owner"
    return a


def test_alignment_rows_feed_the_dashboard_with_ages_moved_on():
    a = alignment([["WTAMW", "NU1830KL02", "TI-GREGL", "HEAD", "Fast Seller", 2, 0, 200, "NORMAL", 2],
                   ["WTLMW", "NU1830KL02", "TI-GREGL", "HEAD", "Very Fast Seller", 1, 0, 10, "NORMAL", 1],
                   ["WXXXW", "NU1830KL02", "TI-GREGL", "HEAD", "Fast Seller", 1, 0, 10, "NORMAL", 1]])
    assert {k: len(v.get("rows", [])) for k, v in a["stores"].items()} == {"mall": 1, "nirala": 1}
    reports = {"mall": {"stock": {"reportDate": "2026-12-04", "rows": [
        {"sku": "NM1830KL02", "desc": "Regalia", "brand": "TITAN", "qty": 2, "ucp": 20000, "value": 40000}]}}}
    d = S.compute(S.with_alignment_ages(reports, a))
    row = d["stock"][0]
    assert row["shelf_age"] == 203 and row["status"] == "Fast Seller"      # 200 days on 1 Dec, 3 days later
    assert row["transfer"] and row["to_store"] == "Titan Nirala"             # over 180 days here, fast at Nirala
    assert {f["kind"] for f in d["files"] if f["store"] == "Titan Mall"} == {"stock", "alignment", "sales"}


def test_a_newer_buffer_report_still_wins():
    a = alignment([["WTAMW", "NU1830KL02", "TI-GREGL", "HEAD", "Fast Seller", 2, 0, 200, "NORMAL", 2]])
    reports = {"mall": {"stock": {"reportDate": "2026-12-04", "rows": [
        {"sku": "NU1830KL02", "desc": "x", "brand": "TITAN", "qty": 1, "ucp": 1, "value": 1}]},
        "buffer": {"reportDate": "2026-12-03", "rows": [{"sku": "NU1830KL02", "site": 1, "transit": 0,
                                                        "shelf_age": 5, "status": "Slow Seller"}]}}}
    d = S.compute(S.with_alignment_ages(reports, a))
    assert d["stock"][0]["shelf_age"] == 5 and d["stock"][0]["status"] == "Slow Seller"


def test_dashboard_uses_the_uploaded_alignment_report(world, as_user, conn):  # noqa: F811
    owner = as_user(world["owner"])
    S.kv_set(conn, "alignment", alignment([["WTAMW", "NU1830KL02", "TI-GREGL", "HEAD", "Fast Seller", 1, 0, 40, "NORMAL", 1]]))
    conn.commit()
    upload(owner, "mall", "stock", [{"sku": "NU1830KL02", "desc": "x", "brand": "TITAN", "qty": 1, "ucp": 1, "value": 1}],
           reportDate="2026-12-02")
    d = owner.get("/stock/api/data").get_json()
    assert [r["shelf_age"] for r in d["stock"]] == [41]
    assert owner.get("/stock/reorder").status_code == 404                   # the old re-order page is gone


def test_buffer_report_still_parses():
    head = ["Buffer Size", "Stock Location", "SKU", "SKU Description", "Inventory at Transit", "Inventory at Site",
            "Replenishment Time", "Price Band", "Brand", "PMR Status", "EOSS-BEST BUY", "Validity_State",
            "Product Status", "Shelf Age", "Sale Rate"]
    row = [3, "WTAMW", "NU1830KL02", "Edge black", 1, 2, 3, "Above 10000", "ED", "ACTIVE", "NORMAL", "Valid",
           "Very Fast Seller", "1,017.00", 0.22]
    r = P.parse(xlsx_bytes([head, row]))
    assert r["kind"] == "buffer" and r["storeCode"] == "WTAMW" and r["rows"][0]["shelf_age"] == 1017
