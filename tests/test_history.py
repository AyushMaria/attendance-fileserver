"""Stock history (days on the shelf from daily closing stock) and how past orders sold."""

import json
from datetime import date

from stock import history, results
from stock import orders as O
from tests.test_orders import ctx_for, lines_of, post_proposal, proposal, sale, stock
from tests.test_stock import upload, world  # noqa: F401


def snaps(*days):
    return [(date.fromisoformat(d), q) for d, q in days]


def test_speed_counts_only_days_on_the_shelf():
    s = snaps(("2026-09-01", {"A1": 1}), ("2026-09-11", {}), ("2026-10-15", {"A1": 2}))
    sales = [{"sku": "A1", "date": "2026-09-05", "qty": 1}, {"sku": "A1", "date": "2026-10-20", "qty": 1}]
    sp, covered = history.speed(s, sales, until=date(2026, 10, 24))
    # On the shelf 1-10 Sep (1 pc) and 15-24 Oct (2 pcs); 21 Sep - 14 Oct is a gap in reports, not counted.
    assert sp["A1"]["days_in"] == 20 and sp["A1"]["piece_days"] == 30 and sp["A1"]["sold"] == 2
    assert covered == 31          # 1 Sep - 21 Sep (10-day carry), 15 - 24 Oct


def test_measured_shelf_days_replace_the_estimate():
    L = lines_of(("A1", "TI", 1, 10000, 1))
    ctx = ctx_for(sales_here=sale("A1", 3, day="2026-11-20"))
    est = O.describe(L[0], ctx)
    assert est["shelf_kind"] == "est"
    ctx["speed"] = {"A1": {"days_in": 60, "piece_days": 90.0, "sold": 3.0}}
    f = O.describe(L[0], ctx)
    assert (f["shelf_kind"], f["shelf_days"], f["shelf_rate90"]) == ("measured", 30, 4.5)
    ctx["speed"] = {"A1": {"days_in": 45, "piece_days": 45.0, "sold": 0.0}}
    assert O.describe(L[0], ctx)["shelf_kind"] == "none"


def test_results_match_sales_to_ordered_pieces():
    o = {"doc": {"arrived": {"0": [["2026-10-01", 2]]},
                 "lines": [{"i": 0, "sku": "NU1843SL02"}],
                 "compare": [{"i": 0, "manager": 2, "app": 1}]}}
    s = snaps(("2026-09-25", {"1843SL02": 1}))                     # one piece already in the store
    sales = [{"sku": "1843SL02", "date": "2026-10-05", "qty": 1},     # sells the old piece first
             {"sku": "NR1843SL02", "date": "2026-10-21", "qty": 1}]   # then one of ours, 20 days in
    lines = results.order_results(o, sales, s, date(2026, 12, 15))
    assert lines[0]["who"] == "both" and lines[0]["sold_days"] == [20] and lines[0]["waiting_days"] == [75]
    sm = results.summarize(lines)
    assert sm["all"] == {"pcs": 2.0, "sold": 1, "fast": 1, "median": 20, "stale": 1, "fast_share": 0.5}


def test_closing_stock_is_kept_as_history(world, as_user, conn):  # noqa: F811
    mgr = as_user(world["mall_mgr"])
    assert upload(mgr, "mall", "stock", [stock("NM1111SL01", 2)], reportDate="2026-12-01").status_code == 200
    assert upload(mgr, "mall", "stock", [stock("NM1111SL01", 1)], reportDate="2026-12-02").status_code == 200
    rows = conn.execute("SELECT day, doc FROM stock_snapshots WHERE store='mall' ORDER BY day").fetchall()
    assert [(r["day"], json.loads(r["doc"])) for r in rows] == [("2026-12-01", {"1111SL01": 2.0}), ("2026-12-02", {"1111SL01": 1.0})]
