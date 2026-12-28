"""The Stock section (Titan stock health inside the portal): who sees what,
uploads, incentive schemes, the email import and the one-off scheme copy."""

import base64
import io
import json

import openpyxl
import pytest

from stock import parse as P
from stock import service as svc

STOCK_ROWS = [{"sku": "NM1234SL01", "desc": "Old watch", "brand": "TITAN", "qty": 2, "ucp": 10000, "value": 20000},
              {"sku": "90123AP02", "desc": "New watch", "brand": "FASTRACK", "qty": 1, "ucp": 2995, "value": 2995}]
AGE_ROWS = [{"sku": "1234SL01", "site": 2, "transit": 0, "shelf_age": 400, "status": "Slow Seller", "best_buy": "NORMAL"},
               {"sku": "90123AP02", "site": 1, "transit": 0, "shelf_age": 20, "status": "Fast Seller", "best_buy": "NORMAL"}]
SALES_ROWS = [{"sku": "NM1234SL01", "date": "2026-11-08", "type": "INV", "brand": "TITAN", "brand_code": "TN",
               "cro": "Ram", "qty": 1, "mrp": 10000, "net": 9500},
              {"sku": "90123AP02", "date": "2026-11-09", "type": "INV", "brand": "FASTRACK", "brand_code": "FT",
               "cro": "Ziya", "qty": 1, "mrp": 2995, "net": 2995}]


@pytest.fixture
def world(make):
    for s in ("mall", "nirala", "school"):
        make.store(s)
    return {
        "owner": make.user("owner", "owner"),
        "mall_mgr": make.user("imran", "manager", "mall", 3, covers=("mall",)),
        "nirala_mgr": make.user("tabassum", "manager", "nirala", 10, covers=("nirala",)),
        "school_mgr": make.user("head", "manager", "school", 5, covers=("school",)),
        "omkar": make.user("omkar", "admin", covers=("mall", "nirala")),
        "accountant": make.user("accountant", "admin"),
        "cro": make.user("saif", "cro", "mall", 4),
    }


def upload(c, store, kind, rows, **extra):
    return c.post("/stock/api/upload", json={"store": store, "kind": kind, "rows": rows, "filename": f"{kind}.xlsx",
                                             "reportDate": "2026-12-01", **extra})


def fill(c, conn):
    for store in ("mall", "nirala"):
        assert upload(c, store, "stock", STOCK_ROWS).status_code == 200
        assert upload(c, store, "sales", SALES_ROWS).status_code == 200
    # Shelf ages come from the weekly alignment report: the Mall's rows, as of the closing stock's date
    svc.kv_set(conn, "alignment", {"date": "2026-12-01", "stores": {"mall": {"groups": [], "rows": AGE_ROWS}}, "skus": {}})
    conn.commit()


# ---- who sees what ---------------------------------------------------------------

def test_titan_stores_per_role(world, conn):
    users = {k: conn.execute("SELECT * FROM users WHERE id=?", (v,)).fetchone() for k, v in world.items()}
    assert svc.titan_stores(users["owner"], conn) == ["nirala", "mall", "fastrack"]
    assert svc.titan_stores(users["mall_mgr"], conn) == ["mall", "fastrack"]       # Mall runs Fastrack too
    assert svc.titan_stores(users["nirala_mgr"], conn) == ["nirala"]
    assert svc.titan_stores(users["school_mgr"], conn) == []
    assert svc.titan_stores(users["omkar"], conn) == ["nirala", "mall", "fastrack"]
    assert svc.titan_stores(users["accountant"], conn) == ["nirala", "mall", "fastrack"]   # no stores ticked = all
    assert svc.titan_stores(users["cro"], conn) == []


def test_menu_and_pages(world, as_user):
    for who in ("owner", "mall_mgr", "nirala_mgr", "omkar"):
        c = as_user(world[who])
        assert ">Stock</a>" in c.get("/").data.decode(), who
        assert c.get("/stock").status_code == 200, who
        assert c.get("/stock/incentives").status_code == 200, who
    for who in ("school_mgr", "cro"):
        c = as_user(world[who])
        assert ">Stock</a>" not in c.get("/").data.decode(), who
        for path in ("/stock", "/stock/upload", "/stock/incentives", "/stock/api/data", "/stock/api/incentives"):
            assert c.get(path).status_code == 404, (who, path)
    assert as_user(world["owner"]).get("/stock/upload").status_code == 200
    assert as_user(world["mall_mgr"]).get("/stock/upload").status_code == 200
    assert as_user(world["omkar"]).get("/stock/upload").status_code == 404           # view only


def test_upload_page_lists_only_own_stores(world, as_user):
    page = as_user(world["mall_mgr"]).get("/stock/upload").data.decode()
    assert "Titan Mall" in page and "Fastrack Store" in page and "Titan Nirala" not in page


def test_uploads_respect_stores(world, as_user, conn):
    mgr = as_user(world["mall_mgr"])
    assert upload(mgr, "mall", "stock", STOCK_ROWS).status_code == 200
    assert upload(mgr, "fastrack", "stock", STOCK_ROWS[:1]).status_code == 200
    assert upload(mgr, "nirala", "stock", STOCK_ROWS).status_code == 403
    assert upload(as_user(world["omkar"]), "mall", "stock", STOCK_ROWS).status_code == 403
    assert upload(mgr, "mall", "stock", STOCK_ROWS, storeCode="WTLMW").status_code == 400   # Nirala's file
    assert upload(mgr, "mall", "stock", []).status_code == 400
    doc = svc.read_report(conn, "mall", "stock")
    assert doc["by"] == "manager" and doc["by_user"] == "Imran" and len(doc["rows"]) == 2
    assert conn.execute("SELECT action, target FROM audit_log WHERE action='stock.upload' ORDER BY id DESC").fetchone()[:] \
        == ("stock.upload", "fastrack:stock")


def test_dashboard_shows_each_login_its_stores(world, as_user, conn):
    fill(as_user(world["owner"]), conn)
    d = as_user(world["mall_mgr"]).get("/stock/api/data").get_json()
    assert {r["store"] for r in d["stock"]} == {"Titan Mall"}
    assert {f["store"] for f in d["files"]} == {"Titan Mall", "Fastrack Store"}
    assert d["me"]["can_upload"] and not d["me"]["is_owner"]
    old = next(r for r in d["stock"] if r["sku"] == "NM1234SL01")
    assert old["shelf_age"] == 400 and old["bucket"] == "12+ M" and old["status"] == "Slow Seller"
    full = as_user(world["owner"]).get("/stock/api/data").get_json()
    assert {r["store"] for r in full["stock"]} == {"Titan Mall", "Titan Nirala"}
    view = as_user(world["omkar"]).get("/stock/api/data").get_json()
    assert view["me"]["role"] == "admin" and not view["me"]["can_upload"]


def test_only_owner_removes_and_sees_import_log(world, as_user, conn):
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    fill(owner, conn)
    assert mgr.delete("/stock/api/upload?store=mall&kind=stock").status_code == 403
    assert mgr.get("/stock/api/imports").status_code == 404
    assert owner.delete("/stock/api/upload?store=mall&kind=stock").get_json() == {"ok": True, "removed": 1}
    assert svc.read_report(conn, "mall", "stock") is None
    assert owner.get("/stock/api/imports").get_json()["ok"]


# ---- incentives ------------------------------------------------------------------

SCHEME = {"name": "Old stock push", "kind": "ageing", "status": "active", "stores": ["mall", "nirala"],
          "start": "2026-11-01", "end": "2026-11-30",
          "rules": {"watches": "filtered", "min_days": 180, "brands": [], "skus": "", "titan": []},
          "payout": {"mode": "slab", "slabs": [{"from": 0, "amount": 100}, {"from": 5000, "amount": 300}],
                     "percent": 0, "flat": 0, "top_bonus": 500}}


def test_schemes(world, as_user, conn):
    owner, mgr = as_user(world["owner"]), as_user(world["mall_mgr"])
    fill(owner, conn)
    assert mgr.post("/stock/api/incentives", json={"action": "save", "scheme": SCHEME}).status_code == 403
    r = owner.post("/stock/api/incentives", json={"action": "save", "scheme": SCHEME}).get_json()
    s = r["scheme"]
    assert s["snapshot"]["skus"]["mall"] == ["NM1234SL01"]        # 400 days on the shelf at Mall
    draft = owner.post("/stock/api/incentives", json={"action": "save", "scheme": {**SCHEME, "name": "Secret", "status": "draft"}})
    assert draft.status_code == 200
    seen = mgr.get("/stock/api/incentives").get_json()
    names = [x["name"] for x in seen["schemes"]]
    assert "Old stock push" in names and "Secret" not in names    # drafts are owner-only
    push = next(x for x in seen["schemes"] if x["name"] == "Old stock push")
    assert [st["id"] for st in push["results"]["stores"]] == ["mall"]
    board = push["results"]["stores"][0]["leaderboard"]
    assert board[0]["cro"] == "Ram" and board[0]["payout"] == 300 and board[0]["bonus"] == 500
    assert owner.post("/stock/api/incentives", json={"action": "delete", "id": s["id"]}).get_json() == {"ok": True}


def test_copy_schemes_from_old_site(world, conn):
    owner = conn.execute("SELECT * FROM users WHERE id=?", (world["owner"],)).fetchone()
    mgr = conn.execute("SELECT * FROM users WHERE id=?", (world["mall_mgr"],)).fetchone()
    old = [{**SCHEME, "id": "s-1", "results": {"stores": []}}, {**SCHEME, "id": "s-2", "name": "Draft", "status": "draft"}]
    ok = lambda code: (200, {"me": {"role": "owner"}, "schemes": old})                          # noqa: E731
    assert svc.copy_old_schemes(mgr, conn, "x", ok)[1] == 403
    assert svc.copy_old_schemes(owner, conn, "", ok)[1] == 400
    assert svc.copy_old_schemes(owner, conn, "bad", lambda c: (403, None))[0]["error"].startswith("The old site didn't")
    manager_code = svc.copy_old_schemes(owner, conn, "m", lambda c: (200, {"me": {"role": "manager"}, "schemes": []}))
    assert "owner code" in manager_code[0]["error"]
    body, status = svc.copy_old_schemes(owner, conn, "good", ok)
    assert status == 200 and body["copied"] == 2
    saved = svc.load_schemes(conn)
    assert [s["id"] for s in saved] == ["s-1", "s-2"] and "results" not in saved[0]


# ---- the email import --------------------------------------------------------------

def xlsx_bytes(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Titan closing stock"])
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


STOCK_FILE = [["STORE CODE", "DATE", "ITEMNUMBER", "ITEMDESCRIPTION", "BRAND", "QTY", "UCP", "TOTALUCP"],
              ["WTAMW", 46357, "NM1234SL01", "Old watch", "TITAN", 2, 10000, 20000],
              ["WTAMW", 46357, "90123AP02", "New watch", "FASTRACK", 1, 2995, 2995]]


def send(client, key, data, filename="closing.xlsx", sender="Mall <wtamw@titan.co.in>", date="2026-12-02T05:00:00.000Z"):
    return client.post("/api/import", headers={"x-import-key": key},
                       json={"filename": filename, "from": sender, "date": date, "messageId": "m1",
                             "data": base64.b64encode(data).decode()})


def test_email_import(world, app, conn):
    c = app.test_client()
    assert send(c, "nothing", xlsx_bytes(STOCK_FILE)).status_code == 403          # no key made yet
    key = svc.new_import_key(conn)
    conn.commit()
    assert send(c, "wrong", xlsx_bytes(STOCK_FILE)).status_code == 403
    r = send(c, key, xlsx_bytes(STOCK_FILE)).get_json()
    assert r["status"] == "saved" and r["store"] == "Titan Mall" and r["rows"] == 2 and r["report_date"] == "2026-12-01"
    doc = svc.read_report(conn, "mall", "stock")
    assert doc["by"] == "gmail" and doc["rows"][0] == {"sku": "NM1234SL01", "desc": "Old watch", "brand": "TITAN",
                                                      "qty": 2, "ucp": 10000, "value": 20000}
    assert send(c, key, xlsx_bytes(STOCK_FILE)).get_json()["status"] == "unchanged"
    changed = [STOCK_FILE[0], STOCK_FILE[1]]
    assert send(c, key, xlsx_bytes(changed), date="2026-12-01T05:00:00.000Z").get_json()["reason"] \
        == "An older email than the report already loaded."
    assert "another store's mailbox" in send(c, key, xlsx_bytes(STOCK_FILE), sender="wtlmww@titan.co.in").get_json()["reason"]
    assert send(c, key, b"hello", filename="notes.txt").get_json()["status"] == "skipped"
    assert send(c, key, b"not,a,report\n1,2,3", filename="x.csv").get_json()["status"] == "skipped"
    log = svc.kv_get(conn, "import_log")
    assert len(log) == 6 and log[0]["filename"] == "x.csv"


def test_email_import_works_with_csrf_on(world, tmp_path, now):
    from app import create_app
    import db as dbm
    a = create_app({"TESTING": True, "DB_PATH": str(tmp_path / "c.db"), "SECRET_KEY": "s",
                    "SESSION_COOKIE_SECURE": False, "ROSTER_DIR": tmp_path / "none"})
    c2 = dbm.connect(a.config["DB_PATH"])
    key = svc.new_import_key(c2)
    c2.commit()
    assert send(a.test_client(), key, xlsx_bytes(STOCK_FILE)).get_json()["status"] == "saved"


def test_changes_need_the_csrf_token(world, tmp_path, now):
    from app import create_app
    import db as dbm
    a = create_app({"TESTING": True, "DB_PATH": str(tmp_path / "d.db"), "SECRET_KEY": "s",
                    "SESSION_COOKIE_SECURE": False, "ROSTER_DIR": tmp_path / "none"})
    c2 = dbm.connect(a.config["DB_PATH"])
    uid = c2.execute("INSERT INTO users (username, display_name, password_hash, role, created_at, password_changed_at) "
                     "VALUES ('o','O','x','owner','x','x')").lastrowid
    c2.commit()
    client = a.test_client()
    with client.session_transaction() as s:
        s["uid"], s["sv"] = uid, 1
    assert upload(client, "mall", "stock", STOCK_ROWS).status_code == 400            # no token: refused
    page = client.get("/stock/upload").data.decode()
    token = page.split('name="csrf-token" content="')[1].split('"')[0]
    r = client.post("/stock/api/upload", headers={"X-CSRFToken": token},
                    json={"store": "mall", "kind": "stock", "rows": STOCK_ROWS})
    assert r.status_code == 200


# ---- reading report files on the server ----------------------------------------------

def test_parse_xlsx_and_csv():
    r = P.parse(xlsx_bytes(STOCK_FILE))
    assert r["kind"] == "stock" and r["storeCode"] == "WTAMW" and r["reportDate"] == "2026-12-01" and len(r["rows"]) == 2
    csv = ("STORE CODE,INVDATE,ITEMNUMBER,BRAND,BRANDNAME,CRO NAME,CUSTOMER NAME,QTY,UCP,NETAMOUNT\n"
           "WTLMW,05-11-2026,NM1234SL01,TN,TITAN,Ram,Secret,1,\"10,000\",9500\n").encode()
    s = P.parse(csv)
    assert s["kind"] == "sales" and s["storeCode"] == "WTLMW"
    assert s["rows"] == [{"sku": "NM1234SL01", "date": "2026-11-05", "type": "INV", "brand": "TITAN", "brand_code": "TN",
                          "cro": "Ram", "qty": 1.0, "mrp": 10000.0, "net": 9500.0}]
    assert "Secret" not in json.dumps(s)                                             # customers never kept
    assert P.parse(b"random text")["error"]


# ---- CRO sales history ----------------------------------------------------------------

def _sale(sku, day, qty=1):
    return {"sku": sku, "date": day, "type": "INV", "brand": "TITAN", "brand_code": "TI", "cro": "Ram",
            "qty": qty, "mrp": 1000, "net": 1000}


def test_sales_build_up_a_history(world, as_user, conn):
    mgr = as_user(world["mall_mgr"])
    history = [_sale("A1", "2025-04-02"), _sale("A2", "2026-11-30"), _sale("A3", "2026-12-07")]
    r = mgr.post("/stock/api/upload", json={"store": "mall", "kind": "sales", "rows": history, "filename": "h.xlsx"}).get_json()
    assert r["history"] == {"from": "2025-04-02", "to": "2026-12-07", "file_from": "2025-04-02", "file_to": "2026-12-07"}
    # The next day's file adds its day and keeps the rest
    r = mgr.post("/stock/api/upload", json={"store": "mall", "kind": "sales", "rows": [_sale("B1", "2026-12-08")],
                                            "filename": "d.xlsx"}).get_json()
    assert r["rows"] == 1 and r["history"]["from"] == "2025-04-02" and r["history"]["to"] == "2026-12-08"
    # Re-sending a day replaces that day, never doubles it
    mgr.post("/stock/api/upload", json={"store": "mall", "kind": "sales", "rows": [_sale("B1", "2026-12-08", 2)],
                                        "filename": "d2.xlsx"})
    rows = svc.read_report(conn, "mall", "sales")["rows"]
    assert sorted((x["sku"], x["date"], x["qty"]) for x in rows) == [
        ("A1", "2025-04-02", 1), ("A2", "2026-11-30", 1), ("A3", "2026-12-07", 1), ("B1", "2026-12-08", 2)]
    assert svc.read_report(conn, "mall", "sales")["reportDate"] == "2025-04-02 to 2026-12-08"


def test_sales_history_trims_past_25_months():
    from stock.reports import merge_sales
    rows, h = merge_sales([_sale("OLD", "2024-01-01"), _sale("A1", "2025-06-01")], [_sale("B1", "2026-12-08")])
    assert [r["sku"] for r in rows] == ["A1", "B1"] and h["from"] == "2025-06-01"


def test_another_stores_file_is_refused_for_fastrack_too(world, as_user, conn):
    mgr = as_user(world["mall_mgr"])
    assert upload(mgr, "mall", "stock", STOCK_ROWS, storeCode="WTAMW").status_code == 200
    r = upload(mgr, "fastrack", "stock", STOCK_ROWS, storeCode="WTAMW")
    assert r.status_code == 400 and "Titan Mall's file" in r.get_json()["error"]
    # The same file with no store code in it is recognised by its contents.
    assert "same file" in upload(mgr, "fastrack", "stock", STOCK_ROWS).get_json()["error"]
    assert conn.execute("SELECT COUNT(*) FROM stock_reports WHERE store='fastrack'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE target='fastrack:stock'").fetchone()[0] == 0
    # Fastrack's own file, under its own code, still goes in.
    own = [{**STOCK_ROWS[0], "qty": 9}]
    assert upload(mgr, "fastrack", "stock", own, storeCode="FTAMW").status_code == 200
    assert '"WTAMW"' in mgr.get("/stock/upload").get_data(as_text=True)
