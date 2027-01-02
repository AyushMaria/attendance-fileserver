"""Arrivals the daily check missed: a file dated the same as the last, and the stock-history check."""

import json

from stock import order_service as OS
from stock import service as S
from tests.test_orders import post_proposal, proposal, sale, stock
from tests.test_stock import upload, world  # noqa: F401  (world is a fixture)

BASE = [stock("NM9999SL01", 3)]


def order(owner, mgr, lines, sent, conn, n=1):
    raw = proposal(lines).replace(b"260255358", b"26025%04d" % n)
    oid = post_proposal(mgr, raw).get_json()["id"]
    owner.post(f"/stock/api/orders/{oid}", json={"action": "approve", "mode": "manager"})
    mgr.post(f"/stock/api/orders/{oid}", json={"action": "sent"})
    o = OS._load(conn, oid)
    o["doc"]["sent"]["at"] = f"{sent}T07:30:00.000Z"
    OS._save(conn, o)
    conn.commit()
    return oid


def get(c, oid):
    return c.get(f"/stock/api/orders/{oid}").get_json()["order"]


def test_a_second_file_with_the_same_date_is_checked(world, as_user, conn):  # noqa: F811
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    upload(mgr, "mall", "stock", BASE, reportDate="2026-12-23")
    oid = order(owner, mgr, [("NU1805NM01", "TI", 1, 9045, 1)], "2026-12-22", conn)
    upload(mgr, "mall", "stock", BASE, reportDate="2026-12-24")
    upload(mgr, "mall", "stock", BASE + [stock("NU1805NM01", 1)], reportDate="2026-12-24")
    assert get(mgr, oid)["status"] == "received"
    upload(mgr, "mall", "stock", BASE + [stock("NU1805NM01", 1)], reportDate="2026-12-24")       # sent again
    assert not mgr.get("/stock/api/orders").get_json()["arrivals"]


def missed(world, as_user, conn):  # noqa: F811
    """What the old check left behind: the history has the pieces, the orders don't."""
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    first = order(owner, mgr, [("NU1805NM01", "TI", 2, 9045, 1), ("NU2656WM01", "TI", 1, 9045, 1),
                               ("NU1111NM01", "TI", 1, 9045, 1)], "2026-12-22", conn, 1)
    second = order(owner, mgr, [("NU1805NM01", "TI", 1, 9045, 1), ("NU7777NM01", "TI", 1, 9045, 1)], "2026-12-24", conn, 2)
    for day, q in {"2026-12-21": {"1111NM01": 1}, "2026-12-23": {"1111NM01": 1},
                   "2026-12-24": {"1111NM01": 1, "1805NM01": 1},
                   "2026-12-26": {"1111NM01": 1, "1805NM01": 2}, "2026-12-27": {"1111NM01": 1, "1805NM01": 2}}.items():
        conn.execute("INSERT INTO stock_snapshots (store, day, doc) VALUES ('mall',?,?)", (day, json.dumps(q)))
    # The other design came on the 23rd and sold on the 25th, between two files.
    S.save_report(conn, "mall", "sales", {"rows": sale("NU2656WM01", 1, "2026-12-25")})
    conn.commit()
    return owner, mgr, first, second


def test_pieces_in_the_history_are_offered_not_applied(world, as_user, conn):  # noqa: F811
    owner, mgr, first, second = missed(world, as_user, conn)
    a, b = get(owner, first), get(owner, second)
    assert {(x["sku"], x["qty"], x["on"]) for x in a["seen"]} == {("NU1805NM01", 1, "2026-12-24"), ("NU2656WM01", 1, "2026-12-26")}
    # The second piece goes to the later order; one already in store, and one never seen, aren't offered.
    assert [(x["sku"], x["qty"]) for x in b["seen"]] == [("NU1805NM01", 1)]
    assert a["received_pcs"] == 0 and b["received_pcs"] == 0
    assert {o["id"]: o["seen_pcs"] for o in owner.get("/stock/api/orders").get_json()["orders"]} == {first: 2, second: 1}


def test_confirming_marks_only_the_ticked_ones(world, as_user, conn):  # noqa: F811
    owner, mgr, first, second = missed(world, as_user, conn)
    S.kv_set(conn, "arrivals", [{"id": "x", "store": "mall", "sku": "NU1805NM01", "date": "2026-12-24", "qty": 1,
                                 "status": "open", "hint": ""}])
    conn.commit()
    url = f"/stock/api/orders/{first}"
    assert as_user(world["omkar"]).post(url, json={"action": "receive_seen", "lines": [0]}).status_code == 403
    assert owner.post(url, json={"action": "receive_seen", "lines": [2]}).status_code == 400       # not one that was seen
    assert owner.post(url, json={"action": "receive_seen", "lines": [0]}).status_code == 200
    a = get(owner, first)
    assert a["received_pcs"] == 1 and [x["sku"] for x in a["seen"]] == ["NU2656WM01"]
    assert S.kv_get(conn, "arrivals")[0]["status"] == "matched"
    assert [(x["sku"], x["qty"]) for x in get(owner, second)["seen"]] == [("NU1805NM01", 1)]        # still only one more


def test_pieces_that_look_arrived_are_not_on_order(world, as_user, conn):  # noqa: F811
    owner, mgr, first, second = missed(world, as_user, conn)
    total, _ = OS.on_order(conn, "mall")
    # Everything that showed up is off the list; what was never seen is still coming.
    assert total == {"1111NM01": 1, "7777NM01": 1}
    new = post_proposal(mgr, proposal([("NU2656WM01", "TI", 1, 9045, 1), ("NU7777NM01", "TI", 1, 9045, 1)])).get_json()["id"]
    rows = {c["sku"]: c for c in get(owner, new)["compare"]}
    c = rows["NU2656WM01"]
    assert c["on_order"] == 0 and not any("on order" in f for f in c["flags"])
    ref = c["on_orders"][0]
    assert (ref["id"], ref["left"], ref["seen"], ref["seen_on"]) == (first, 1, 1, "2026-12-26")
    w = rows["NU7777NM01"]
    assert any("Already on order (1)" in f for f in w["flags"]) and "seen" not in w["on_orders"][0]

    # Confirming it turns the same line into "Received", without opening a new order.
    line = next(x["i"] for x in get(owner, first)["seen"] if x["sku"] == "NU2656WM01")
    owner.post(f"/stock/api/orders/{first}", json={"action": "receive_seen", "lines": [line]})
    ref = next(c for c in get(owner, new)["compare"] if c["sku"] == "NU2656WM01")["on_orders"][0]
    assert ref["left"] == 0 and ref["received_on"] == "2026-12-26" and "seen" not in ref
