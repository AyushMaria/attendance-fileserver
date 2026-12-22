"""Display norms on the stock dashboard, from the weekly alignment report."""

from stock import service as S
from stock.alignment import build
from tests.test_ages import BUF_HEAD
from tests.test_stock import world  # noqa: F401  (a fixture)


def report():
    a = build({"Alignment": iter([["Store Code", "Display Group", "Display Norms", "SAS + SIT Count"],
                                  ["WTLMW", "TI-GREGL", 10, 8], ["WTLMW", "TI-LRAGA", 12, 5],
                                  ["WTLMW", "TI-GEDGE", 4, 6], ["WTLMW", "TI-NONE", 0, 3],
                                  ["WTAMW", "TI-GREGL", 9, 1]]),
               "Buffers": iter([BUF_HEAD,
                                ["WTLMW", "NU2608WM01", "TI-LRAGA", "TAIL", "No Stock", 0, 0, 0, "NORMAL", 1],
                                ["WTLMW", "NU2606WM06", "TI-LRAGA", "SUPERHEAD", "No Stock", 0, 0, 0, "NORMAL", 1],
                                ["WTLMW", "NU2600WM01", "TI-LRAGA", "HEAD", "Fast Seller", 1, 0, 9, "NORMAL", 1],
                                ["WTLMW", "NU2601WM01", "TI-LRAGA", "HEAD", "No Stock", 0, 1, 0, "NORMAL", 1],
                                ["WTLMW", "NU2602WM01", "TI-LRAGA", "HEAD", "No Stock", 0, 0, 0, "NORMAL", 0],
                                ["WTLMW", "NU2603WM01", "TI-LRAGA", "HEAD", "EOL", 0, 0, 0, "NORMAL", 1]])})
    a["date"] = "2026-12-01"
    return a


def test_norms_on_the_dashboard(world, as_user, conn):  # noqa: F811
    S.kv_set(conn, "alignment", report())
    conn.commit()
    norms = {n["store"]: n for n in as_user(world["owner"]).get("/stock/api/data").get_json()["norms"]}
    n = norms["Titan Nirala"]
    # A group over its norm doesn't hide another's gap, and a group with no norm is left out.
    assert (n["norm"], n["filled"], n["short"], n["below"]) == (26, 17, 9, 2)
    assert [(g["dg"], g["short"]) for g in n["groups"]] == [("TI-LRAGA", 7), ("TI-GREGL", 2), ("TI-GEDGE", 0)]
    # Missing: has a buffer, none in store or on the way, not discontinued; Titan's best ranks first.
    assert [m["sku"] for m in n["groups"][0]["missing"]] == ["NU2606WM06", "NU2608WM01"]
    assert norms["Titan Mall"]["short"] == 8


def test_no_report_and_store_limits(world, as_user, conn):  # noqa: F811
    assert as_user(world["owner"]).get("/stock/api/data").get_json()["norms"] == []
    S.kv_set(conn, "alignment", report())
    conn.commit()
    norms = lambda who: [n["store"] for n in as_user(world[who]).get("/stock/api/data").get_json()["norms"]]  # noqa: E731
    assert norms("nirala_mgr") == ["Titan Nirala"]
    assert norms("mall_mgr") == ["Titan Mall"]
