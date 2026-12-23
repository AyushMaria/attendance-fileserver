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


# The 15 Dec 2026 layout: no "SAS + SIT Count"; the total is measured against the norm, the plain
# "SAS + SIT" against the buffer.
NEW_HEAD = ["Store Code", "Display Group", "Key", "Display Norms", "Mercha0dise Count", "Total SAS",
            "Total SAS + SIT", "Total SAS + SIT Align%", "Total SAS + SIT+BP", "Buffer", "SAS + SIT",
            "Stock against Buffer", "SAS + SIT + SIP", "Stock against Buffer"]
NEW_ROW = ["WTLMW", "TI-LRAGA", "x", 10, 20, 5, 6, 0.6, 9, 12, 3, 0.25, 4, 0.3]
BUFS = [BUF_HEAD, ["WTLMW", "NU2600WM01", "TI-LRAGA", "HEAD", "Fast Seller", 4, 1, 9, "NORMAL", 1],
        ["WTLMW", "NU2601WM01", "TI-LRAGA", "HEAD", "Fast Seller", 1, 0, 9, "NORMAL", 1]]


def _group(a):
    return a["stores"]["nirala"]["groups"][0]


def test_new_layout_uses_titans_total():
    a = build({"Alignment": iter([[None], NEW_HEAD, NEW_ROW]), "Buffers": iter(BUFS)})
    assert (_group(a)["have"], _group(a)["gap"], _group(a)["fill"]) == (6, 4, 0.6)


def test_a_renamed_total_is_counted_from_the_items():
    head = [h.replace("Total SAS + SIT", "Whole stock") for h in NEW_HEAD]
    a = build({"Alignment": iter([[None], head, NEW_ROW]), "Buffers": iter(BUFS)})
    assert _group(a)["have"] == 6


def test_a_report_stored_with_zeros_is_repaired(world, as_user, conn):  # noqa: F811
    a = build({"Alignment": iter([[None], NEW_HEAD, NEW_ROW]), "Buffers": iter(BUFS)})
    a["date"] = "2026-12-15"
    del a["pieces"]
    _group(a).update(have=0, fill=0.0, gap=10)
    S.kv_set(conn, "alignment", a)
    conn.commit()
    n = as_user(world["owner"]).get("/stock/api/data").get_json()["norms"][0]
    assert (n["groups"][0]["have"], n["short"]) == (6, 4)


def test_changed_columns_are_refused_not_zeroed():
    import io

    import openpyxl

    from stock.alignment import parse_alignment

    def book(align, bufs):
        wb = openpyxl.Workbook()
        wb.active.title = "Alignment"
        for r in align:
            wb.active.append(r)
        ws = wb.create_sheet("Buffers")
        for r in bufs:
            ws.append(r)
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()

    assert "error" not in parse_alignment(book([NEW_HEAD, NEW_ROW], BUFS), "r 151226.xlsx")
    bad = [h.replace("Display Norms", "Norm") for h in NEW_HEAD]
    assert "display norms" in parse_alignment(book([bad, NEW_ROW], BUFS), "r 151226.xlsx")["error"]
    nobuf = [[h.replace("Buffer Size", "BS").replace("Inventory at Site", "Site") for h in BUF_HEAD]] + BUFS[1:]
    assert "Buffers sheet" in parse_alignment(book([NEW_HEAD, NEW_ROW], nobuf), "r 151226.xlsx")["error"]
