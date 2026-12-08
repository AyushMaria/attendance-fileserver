"""Shelf age at the last sale, from the weekly shelf ages in Titan's reports."""

from stock import shelf
from stock import orders as O
from tests.test_orders import ctx_for, lines_of, sale


def test_age_at_sale_from_weekly_shelf_ages():
    log = {}
    shelf.record(log, "nirala", "2026-08-01", [{"sku": "NU1843SL02", "site": 1, "shelf_age": 40}])   # arrived 22 Jun
    shelf.record(log, "nirala", "2026-08-08", [{"sku": "NU1843SL02", "site": 1, "shelf_age": 47}])   # the same piece
    shelf.record(log, "nirala", "2026-10-01", [{"sku": "NR1843SL02", "site": 1, "shelf_age": 10}])   # a new one, 21 Sep
    entries = log["nirala"]["1843SL02"]
    assert len(entries) == 2
    assert shelf.age_at_sale(entries, "2026-09-04") == 74       # sold the June piece
    assert shelf.age_at_sale(entries, "2026-10-20") == 29       # sold the September piece
    assert shelf.age_at_sale(entries, "2026-06-01") is None     # before any report saw one
    shelf.record(log, "nirala", "2026-10-08", [{"sku": "NU9999", "site": 0, "shelf_age": 5}])        # not in store
    assert "9999" not in log["nirala"] and "NU9999" not in log["nirala"]


def test_order_line_carries_age_at_last_sale():
    L = lines_of(("NU1843SL02", "ED", 1, 10000, 1))
    log = {}
    shelf.record(log, "mall", "2026-08-01", [{"sku": "NU1843SL02", "site": 1, "shelf_age": 40}])
    ctx = ctx_for(sales_here=sale("1843SL02", 1, day="2026-09-04") + sale("A1", 1))
    ctx["shelf_log"] = log["mall"]
    picks, facts, _ = O.shortlist(L, ctx, 1_000_000)
    row = O.compare(L, picks, facts, ctx)[0]
    assert row["last_here"] == "2026-09-04" and row["age_at_sale"] == 74


def test_log_starts_from_stored_reports(app, conn):
    from stock import service as svc
    svc.kv_set(conn, "alignment", {"date": "2026-12-01", "stores": {"nirala": {"groups": [], "rows": [
        {"sku": "NU1843SL02", "site": 1, "shelf_age": 30}]}}, "skus": {}})
    log = shelf.ensure(conn, svc)
    assert log["nirala"]["1843SL02"][0][2] == "2026-11-01"
    assert svc.kv_get(conn, "shelf_log") == log
