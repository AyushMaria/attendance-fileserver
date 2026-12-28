"""Transfers: what a store can ask for and send, who sees what, and the pictures."""

from stock import service as S
from stock.transfers import suggestions
from tests.test_ages import alignment
from tests.test_stock import upload, world  # noqa: F401  (world is a fixture)

JPG = b"\xff\xd8\xff\xe0" + b"x" * 50 + b"\xff\xd9"


def item(sku, qty):
    return {"sku": sku, "desc": "Watch " + sku, "brand": "TITAN", "qty": qty, "ucp": 1000, "value": 1000 * qty}


def seed(as_user, world, conn):  # noqa: F811
    A = lambda st, sku, status, site, transit, age, buf: [st, sku, "TI", "HEAD", status, site, transit, age, "NORMAL", buf]  # noqa: E731
    S.kv_set(conn, "alignment", alignment([
        A("WTAMW", "NU1111NM01", "Slow Seller", 1, 0, 300, 1), A("WTLMW", "NU1111NM01", "Fast Seller", 0, 0, 0, 1),        # old at Mall
        A("WTAMW", "NU2222NM01", "Fast Seller", 3, 0, 20, 1), A("WTLMW", "NU2222NM01", "Very Fast Seller", 0, 1, 5, 2),    # 2 extra at Mall, 1 needed
        A("WTLMW", "NU3333NM01", "Slow Seller", 1, 0, 400, 1), A("WTAMW", "NU3333NM01", "Medium Seller", 2, 0, 9, 2),      # Mall has enough
        A("WTLMW", "NU4444NM01", "Medium Seller", 2, 0, 30, 1), A("WTAMW", "NU4444NM01", "Slow Seller", 0, 0, 0, 1),       # doesn't sell at Mall
        A("WTLMW", "NU5555NM01", "Medium Seller", 1, 0, 30, 1), A("WTAMW", "NU5555NM01", "Fast Seller", 0, 0, 0, 1),       # Nirala has none to spare
    ]))
    conn.commit()
    o = as_user(world["owner"])
    assert upload(o, "mall", "stock", [item("NU1111NM01", 1), item("NU2222NM01", 3), item("NU3333NM01", 2)], reportDate="2026-12-02").status_code == 200
    assert upload(o, "nirala", "stock", [item("NU3333NM01", 1), item("NU4444NM01", 2), item("NU5555NM01", 1)], reportDate="2026-12-02").status_code == 200
    return o


def test_what_is_suggested(world, as_user, conn, app):  # noqa: F811
    seed(as_user, world, conn)
    with app.app_context():
        got = {(x["key"], x["from"], x["to"], x["qty"], x["when"], x["why"]) for x in suggestions(S.load_reports(conn))}
    assert got == {("1111NM01", "mall", "nirala", 1, "now", "old"), ("2222NM01", "mall", "nirala", 1, "now", "extra"),
                   ("3333NM01", "nirala", "mall", 1, "later", "old")}


def test_each_manager_sees_both_directions(world, as_user, conn):  # noqa: F811
    seed(as_user, world, conn)
    mall = as_user(world["mall_mgr"]).get("/stock/transfers").get_data(as_text=True)
    ask, send = mall.split('id="send"')
    assert "NU2222NM01" in send and "NU1111NM01" in send and "to Titan Nirala" in send
    assert "Nothing to ask for" in ask and "NU3333NM01" in ask                 # kept for later
    nir = as_user(world["nirala_mgr"]).get("/stock/transfers?store=mall").get_data(as_text=True)      # not his store: his own shows
    assert "Titan Nirala can ask for" in nir and "from Titan Mall" in nir.split('id="send"')[0]
    assert "Titan Mall can ask for" not in nir
    assert "Very Fast Seller at Titan Nirala, which has 0 + 1 on the way (buffer 2)" in nir and "at , which" not in nir + mall
    assert as_user(world["cro"]).get("/stock/transfers").status_code == 404
    assert as_user(world["school_mgr"]).get("/stock/transfers").status_code == 404


def test_pictures(world, as_user, conn):  # noqa: F811
    seed(as_user, world, conn)
    mall, nir = as_user(world["mall_mgr"]), as_user(world["nirala_mgr"])
    url = "/stock/transfers/photo/1111NM01"
    post = lambda c, u, d: c.post(u, data=d, content_type="image/jpeg")  # noqa: E731
    assert nir.get(url).status_code == 404
    assert post(mall, url, JPG).get_json()["version"] == 1
    r = nir.get(url)                                                          # the other store sees it
    assert r.data == JPG and r.mimetype == "image/jpeg" and "private" in r.headers["Cache-Control"]
    assert "photo/1111NM01?v=1" in nir.get("/stock/transfers").get_data(as_text=True)
    assert post(mall, url, JPG).get_json()["version"] == 2
    assert post(mall, url, b"<svg onload=alert(1)>").status_code == 400
    assert post(mall, url, JPG[:4] + b"x" * 1_600_000 + JPG[-2:]).status_code == 400
    assert post(mall, "/stock/transfers/photo/9999ZZ01", JPG).status_code == 404       # not a watch in stock
    assert post(mall, "/stock/transfers/photo/..%2Fsecret_key", JPG).status_code == 404
    assert post(as_user(world["omkar"]), url, JPG).status_code == 403                  # view only
    assert as_user(world["cro"]).get(url).status_code == 404


def test_pictures_page(world, as_user, conn):  # noqa: F811
    seed(as_user, world, conn)
    upload(as_user(world["owner"]), "nirala", "stock", [item("NU3333NM01", 1), {**item("GIFTBOX01", 5), "brand": "PACKAGING"}], reportDate="2026-12-03")
    mall = as_user(world["mall_mgr"])
    mall.post("/stock/transfers/photo/1111NM01", data=JPG, content_type="image/jpeg")
    page = mall.get("/stock/pictures").get_data(as_text=True)
    assert "1 of 3 watches in stock have a picture" in page and "NU2222NM01" in page
    assert "search?q=2222NM01" in page and "search?q=1111NM01" not in page
    nir = as_user(world["nirala_mgr"]).get("/stock/pictures").get_data(as_text=True)
    assert "NU3333NM01" in nir and "NU2222NM01" not in nir and "GIFTBOX01" not in nir
    assert as_user(world["omkar"]).get("/stock/pictures").status_code == 404            # view only
    assert "/stock/pictures" in mall.get("/stock/transfers").get_data(as_text=True)
