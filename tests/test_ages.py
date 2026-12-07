"""Shelf ages on the dashboard come from the weekly alignment report, moved on by the days since the
report. Titan's buffer report is no longer used: uploading one says so."""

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


def test_dashboard_uses_the_uploaded_alignment_report(world, as_user, conn):  # noqa: F811
    owner = as_user(world["owner"])
    S.kv_set(conn, "alignment", alignment([["WTAMW", "NU1830KL02", "TI-GREGL", "HEAD", "Fast Seller", 1, 0, 40, "NORMAL", 1]]))
    conn.commit()
    upload(owner, "mall", "stock", [{"sku": "NU1830KL02", "desc": "x", "brand": "TITAN", "qty": 1, "ucp": 1, "value": 1}],
           reportDate="2026-12-02")
    d = owner.get("/stock/api/data").get_json()
    assert [r["shelf_age"] for r in d["stock"]] == [41]
    assert owner.get("/stock/reorder").status_code == 404                   # the old re-order page is gone


def test_buffer_report_is_turned_away(world, as_user):  # noqa: F811
    head = ["Buffer Size", "Stock Location", "SKU", "SKU Description", "Inventory at Transit", "Inventory at Site",
            "Product Status", "Shelf Age"]
    r = P.parse(xlsx_bytes([head, [3, "WTAMW", "NU1830KL02", "Edge black", 1, 2, "Very Fast Seller", 1017]]))
    assert "no longer uses" in r["error"]
    rows = [{"sku": "A1", "site": 1, "transit": 0, "shelf_age": 5, "status": "Fast Seller"}]
    assert upload(as_user(world["owner"]), "mall", "buffer", rows).status_code == 400


def _mall_old(qty):
    return {"stock": {"reportDate": "2026-12-01", "rows": [
        {"sku": "NM1830KL02", "desc": "Regalia", "brand": "TITAN", "qty": qty, "ucp": 20000, "value": 20000 * qty}]}}


def test_move_now_when_the_other_store_is_below_its_buffer():
    # Nirala's buffer is 2, it has none in stock and 1 on the way: send 1 of the Mall's 3 old pieces.
    a = alignment([["WTAMW", "NU1830KL02", "TI-GREGL", "HEAD", "Slow Seller", 3, 0, 300, "NORMAL", 1],
                   ["WTLMW", "NU1830KL02", "TI-GREGL", "HEAD", "Fast Seller", 0, 1, 0, "NORMAL", 2]])
    reports = {"mall": _mall_old(3), "nirala": {"stock": {"reportDate": "2026-12-01", "rows": [
        {"sku": "NU9999SL01", "desc": "other", "brand": "TITAN", "qty": 1, "ucp": 1, "value": 1}]}}}
    row = next(r for r in S.compute(S.with_alignment_ages(reports, a))["stock"] if r["store"] == "Titan Mall")
    assert row["transfer"] and row["to_store"] == "Titan Nirala"
    assert (row["other_store_qty"], row["other_store_transit"], row["other_store_buffer"]) == (0, 1, 2)
    assert row["move"] == "now" and row["move_qty"] == 1


def test_move_later_when_the_other_store_already_holds_its_buffer():
    a = alignment([["WTAMW", "NU1830KL02", "TI-GREGL", "HEAD", "Slow Seller", 1, 0, 300, "NORMAL", 1],
                   ["WTLMW", "NU1830KL02", "TI-GREGL", "HEAD", "Fast Seller", 0, 0, 20, "NORMAL", 2]])
    # The closing stock (newer than the alignment report) shows Nirala now has 2.
    reports = {"mall": _mall_old(1), "nirala": {"stock": {"reportDate": "2026-12-01", "rows": [
        {"sku": "NT1830KL02", "desc": "Regalia", "brand": "TITAN", "qty": 2, "ucp": 1, "value": 2}]}}}
    row = next(r for r in S.compute(S.with_alignment_ages(reports, a))["stock"] if r["store"] == "Titan Mall")
    assert row["transfer"] and row["other_store_qty"] == 2 and row["other_store_buffer"] == 2
    assert row["move"] == "later" and row["move_qty"] == 0


def test_no_buffer_moves_only_when_the_other_store_has_none():
    a = alignment([["WTAMW", "NU1830KL02", "TI-GREGL", "HEAD", "Slow Seller", 2, 0, 300, "NORMAL", 1],
                   ["WTLMW", "NU1830KL02", "TI-GREGL", "HEAD", "Medium Seller", 0, 0, 0, "NORMAL", 0]])
    row = S.compute(S.with_alignment_ages({"mall": _mall_old(2)}, a))["stock"][0]
    assert row["other_store_qty"] == 0 and row["move"] == "now" and row["move_qty"] == 1
