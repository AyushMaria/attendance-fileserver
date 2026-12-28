"""The upload record: which days' reports are missing. Shaped like Mall and Fastrack in Dec 2026."""

import json
from datetime import date, datetime

from stock import coverage as C
from stock import service as S
from tests.test_stock import upload, world  # noqa: F401  (world is a fixture)

NOW = datetime(2026, 12, 28, 14, 0)


def log(conn, actor, day, target, name="", at="07:00:00", **det):
    conn.execute("INSERT INTO audit_log (at, actor, action, target, details) VALUES (?,?,?,?,?)",
                 (f"2026-12-{day:02d}T{at}Z", actor, "stock.upload", target, json.dumps({"rows": 5, "file": name, **det})))


def seed(conn, imran):
    for d in (*range(10, 15), *range(16, 29)):                      # none on the 15th
        name = "202612111344_Closing Stock.xlsx" if d == 14 else ("202612221413_Closing Stock.xlsx" if d == 22 else "x.xlsx")
        log(conn, imran, d, "mall:stock", name)
        log(conn, imran, d, "mall:sales", "202612221414_CRO.xlsx" if d == 22 else "x.xlsx")
    for d in (14, 16, 21, 23):
        log(conn, imran, d, "fastrack:stock")
    log(conn, imran, 22, "fastrack:stock", "202612221412_Closing Stock.xlsx")
    log(conn, imran, 14, "fastrack:sales")
    log(conn, imran, 22, "fastrack:stock", "202612221413_Closing Stock.xlsx", at="08:47:00")      # Mall's own export
    log(conn, imran, 22, "fastrack:sales", "202612221414_CRO.xlsx", at="08:47:00")
    conn.execute("INSERT INTO stock_snapshots (store, day, doc) VALUES ('fastrack','2026-12-20','{}')")
    sales = lambda days: {"rows": [{"sku": "A", "date": f"2026-12-{d:02d}", "qty": 1} for d in days]}  # noqa: E731
    S.save_report(conn, "mall", "sales", sales([*range(13, 22), *range(23, 28)]))                 # not the 22nd
    S.save_report(conn, "fastrack", "sales", sales([14, 21]))
    conn.commit()


def states(rec, store, kind):
    return {r["day"].day: r["cells"][(store, kind)]["state"] for r in rec["days"] if (store, kind) in r["cells"]}


def test_the_record_finds_missed_old_late_and_wrong_files(world, conn, app):  # noqa: F811
    seed(conn, world["mall_mgr"])
    with app.app_context():
        rec = C.record(conn, ["mall", "fastrack"], NOW, 15)
    m, ms = states(rec, "mall", "stock"), states(rec, "mall", "sales")
    assert m[14] == "old" and m[15] == "missing" and m[22] == "ok" and m[28] == "ok"
    assert ms[22] == "missing" and ms[14] == "ok" and ms[27] == "ok" and ms[28] == "none"
    f, fs = states(rec, "fastrack", "stock"), states(rec, "fastrack", "sales")
    assert f[20] == "late" and f[22] == "wrong" and f[18] == "missing" and f[28] == "due"
    assert fs[21] == "wrong" and fs[23] == "missing" and fs[27] == "due" and fs[14] == "ok"
    wrong = next(b for b in rec["missing"] if b["state"] == "wrong" and b["kind"] == "stock")
    assert wrong["copy_name"] == "Titan Mall" and wrong["day"] == date(2026, 12, 22)


def test_a_catch_up_sales_file_clears_the_days_it_covers(world, conn, app):  # noqa: F811
    seed(conn, world["mall_mgr"])
    log(conn, world["mall_mgr"], 28, "fastrack:sales", at="08:00:00", covers="2026-12-12 to 2026-12-27")
    conn.commit()
    with app.app_context():
        fs = states(C.record(conn, ["fastrack"], NOW, 15), "fastrack", "sales")
    assert not set(fs.values()) & {"missing", "wrong", "due"}


def test_pages_access_and_marking(world, as_user, conn, now):  # noqa: F811
    now.set(NOW)
    seed(conn, world["mall_mgr"])
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    page = owner.get("/stock/record").get_data(as_text=True)
    assert "Upload record" in page and "15 Dec" in page and "Titan Mall's file" in page and "Usually uploaded by" in page
    mine = mgr.get("/stock/record").get_data(as_text=True)
    assert "Titan Mall" in mine and "Titan Nirala" not in mine and "Usually uploaded by" not in mine
    assert as_user(world["cro"]).get("/stock/record").status_code == 404
    assert "missing in the last 7 days" in owner.get("/stock").get_data(as_text=True)
    f = {"store": "mall", "kind": "stock", "day": "2026-12-15", "note": "Closed"}
    assert mgr.post("/stock/record", data=f).status_code == 404
    assert owner.post("/stock/record", data=f).status_code == 302
    assert states(C.record(conn, ["mall"], NOW, 15), "mall", "stock")[15] == "excused"
    owner.post("/stock/record", data={**f, "undo": "1"})
    assert states(C.record(conn, ["mall"], NOW, 15), "mall", "stock")[15] == "missing"
    # Uploads now log the days they cover.
    upload(mgr, "mall", "stock", [{"sku": "NU1", "qty": 1, "ucp": 1, "value": 1}], reportDate="2026-12-27")
    assert json.loads(conn.execute("SELECT details FROM audit_log WHERE action='stock.upload' ORDER BY id DESC").fetchone()[0])["covers"] == "2026-12-27"


def test_a_missed_day_says_whether_the_uploader_was_at_work(world, conn, app, make):  # noqa: F811
    seed(conn, world["mall_mgr"])
    make.emp("mall", 3, "Imran")
    make.punch("mall", 3, "2026-12-15 10:00:00")
    make.punch("mall", 4, "2026-12-23 10:00:00")            # the store was open; Imran didn't come
    with app.app_context():
        rec = C.record(conn, ["mall"], NOW, 15, attendance=True)
    att = {(b["day"].day, b["kind"]): (b["who"], b["att"]) for b in rec["missing"]}
    assert att[(15, "stock")][1] == "at work"
    assert att[(22, "sales")][1] == "absent"             # due on the 23rd
