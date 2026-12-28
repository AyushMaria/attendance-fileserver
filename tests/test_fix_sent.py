"""Orders emailed on the approval day but never, or later, marked as sent."""

import json

from stock import fix_sent
from stock import order_service as OS
from stock import service as S
from tests.test_orders import post_proposal, proposal
from tests.test_stock import world  # noqa: F401  (a fixture)


def approved(owner, mgr, n, at, sent=None, conn=None):
    raw = proposal([("NU1805NM01", "TI", 2, 9045, 2), ("TH1782756", "BR", 1, 15999, 1)])
    oid = post_proposal(mgr, raw.replace(b"260255358", b"26025%04d" % n)).get_json()["id"]
    owner.post(f"/stock/api/orders/{oid}", json={"action": "approve", "mode": "manager"})
    if sent:
        mgr.post(f"/stock/api/orders/{oid}", json={"action": "sent"})
    o = OS._load(conn, oid)
    o["doc"]["decision"]["at"] = at
    if sent:
        o["doc"]["sent"]["at"] = sent
    OS._save(conn, o)
    conn.commit()
    return oid


def test_dates_and_arrivals_are_put_right_once(world, as_user, conn):  # noqa: F811
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    never = approved(owner, mgr, 1, "2026-12-10T19:00:00.000Z", conn=conn)          # 11 Dec in India
    late = approved(owner, mgr, 2, "2026-12-12T06:00:00.000Z", "2026-12-20T06:00:00.000Z", conn)
    fine = approved(owner, mgr, 3, "2026-12-14T05:00:00.000Z", "2026-12-14T15:00:00.000Z", conn)
    today = approved(owner, mgr, 4, "2026-12-28T05:00:00.000Z", conn=conn)
    a = {"store": "mall", "sku": "NU1805NM01", "status": "open", "hint": ""}
    S.kv_set(conn, "arrivals", [
        {**a, "id": "a", "date": "2026-12-15", "qty": 3}, {**a, "id": "b", "date": "2026-12-11", "qty": 1},
        {**a, "id": "c", "date": "2026-12-16", "qty": 1, "hint": "Likely a transfer from Titan Nirala"},
        {**a, "id": "d", "date": "2026-12-16", "qty": 1, "store": "nirala"}])
    conn.commit()
    before = [tuple(r) for r in conn.execute("SELECT id, status, doc FROM stock_orders")]
    real, OS._today = OS._today, lambda: "2026-12-28"
    try:
        report = fix_sent.run(conn)                                      # the listing changes nothing
        assert len(report) == 4 and before == [tuple(r) for r in conn.execute("SELECT id, status, doc FROM stock_orders")]
        fix_sent.run(conn, apply=True)
        assert fix_sent.run(conn, apply=True) == []
    finally:
        OS._today = real
    o = {i: OS._load(conn, i) for i in (never, late, fine, today)}
    assert o[never]["status"] == "in_transit" and o[never]["doc"]["sent"]["at"] == "2026-12-10T19:00:00.000Z"
    assert o[late]["doc"]["sent"]["at"] == "2026-12-12T06:00:00.000Z"
    assert o[late]["doc"]["sent"]["marked_at"] == "2026-12-20T06:00:00.000Z"
    assert o[fine]["doc"]["sent"]["at"] == "2026-12-14T15:00:00.000Z" and o[today]["status"] == "approved"
    # Three pieces came on the 15th: two for the older order, one for the next. Not the one that came
    # on the approval day, the likely transfer, or the other store's.
    assert o[never]["doc"]["received"] == {"0": 2} and o[never]["doc"]["arrived"] == {"0": [["2026-12-15", 2]]}
    assert o[late]["doc"]["received"] == {"0": 1}
    left = {x["id"]: (x["status"], x["qty"]) for x in S.kv_get(conn, "arrivals")}
    assert left == {"a": ("matched", 0), "b": ("open", 1), "c": ("open", 1), "d": ("open", 1)}
    assert "Sent date corrected" in json.dumps(o[never]["doc"]["events"])
