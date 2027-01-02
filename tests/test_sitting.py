"""How long pieces sat, followed through our own closing stock and sales files."""

from datetime import date, timedelta

from stock.history import sitting, sitting_note
from tests.test_orders import post_proposal, proposal, sale, stock
from tests.test_stock import upload, world  # noqa: F401  (world is a fixture)

D0 = date(2026, 12, 1)


def snaps(*days):
    """(day number, {key: pieces})"""
    return [(D0 + timedelta(days=n), q) for n, q in days]


def sold(n, q=1, sku="NU1805NM01"):
    return {"sku": sku, "date": (D0 + timedelta(days=n)).isoformat(), "qty": q}


def one(s, sales=(), last=None):
    got = sitting(s, list(sales), ["NU1805NM01"])["NU1805NM01"]
    return got, sitting_note(got, last)


K = "1805NM01"


def test_there_from_the_start_is_a_minimum():
    got, note = one(snaps((0, {K: 1}), (10, {K: 1}), (20, {K: 1})), last="2026-08-30")
    assert got["held"] == [{"from": "2026-12-01", "days": 20, "least": True}]
    assert note["head"] == "Sitting at least 20 days" and "1 Dec 2026" in note["text"] and "30 Aug 2026" in note["text"]


def test_arrived_then_sold():
    got, note = one(snaps((0, {}), (4, {K: 1}), (10, {K: 1}), (15, {})), [sold(14)])
    assert got["held"] == [] and got["sold"] == [{"on": "2026-12-15", "days": 10, "least": False}]
    assert note["head"] == "Sat 10 days before it sold"


def test_oldest_sells_first_and_a_new_piece_takes_its_place():
    got, note = one(snaps((0, {K: 1}), (5, {K: 2}), (9, {K: 2})), [sold(8)])
    assert got["sold"] == [{"on": "2026-12-09", "days": 8, "least": True}]
    assert [(h["from"], h["days"]) for h in got["held"]] == [("2026-12-06", 4), ("2026-12-10", 0)]
    assert note["head"] == "2 in store, oldest sitting 4 days"


def test_came_and_sold_between_two_files_and_returns():
    got, _ = one(snaps((0, {}), (5, {})), [sold(3)])
    assert got["sold"] == [{"on": "2026-12-04", "days": 0, "least": False}]
    got, _ = one(snaps((0, {K: 1}), (5, {}), (9, {K: 1})), [sold(4), sold(8, -1)])
    assert got["sold"] == [] and got["held"] == [{"from": "2026-12-01", "days": 9, "least": True}]


def test_left_without_a_sale_and_never_there():
    got, note = one(snaps((0, {}), (2, {K: 1}), (8, {})))
    assert got["left"] == {"on": "2026-12-09", "days": 6, "least": False}
    assert note["head"] == "Sat 6 days, then left without a sale"
    _, note = one(snaps((0, {}), (8, {})))
    assert note["tone"] == "unknown" and "Not in any closing stock since our records began, 1 Dec 2026" in note["text"]
    assert sitting([], [], ["X"]) == {} and sitting_note(None)["tone"] == "unknown"


def test_a_sale_newer_than_the_last_stock_file_counts():
    got, note = one(snaps((0, {}), (3, {K: 1})), [sold(6)])
    assert got["held"] == [] and note["head"] == "Sat 3 days before it sold"


def test_long_sitting_is_marked():
    _, note = one(snaps((0, {K: 1}), (95, {K: 1})))
    assert note["tone"] == "long" and note["days"] == 95


def test_shown_on_the_order(world, as_user, conn):  # noqa: F811
    mgr = as_user(world["mall_mgr"])
    upload(mgr, "mall", "sales", sale("NU1805NM01", 1, day="2026-08-30"))
    for day in ("2026-12-01", "2026-12-08"):
        assert upload(mgr, "mall", "stock", [stock("NU1805NM01", 1)], reportDate=day).status_code == 200
    oid = post_proposal(mgr, proposal([("NU1805NM01", "TI", 1, 9045, 1)])).get_json()["id"]
    o = as_user(world["owner"]).get(f"/stock/api/orders/{oid}").get_json()["order"]
    assert o["compare"][0]["sat"]["head"] == "Sitting at least 7 days"
