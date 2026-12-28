"""Watch pictures from Titan's sites, with the sites faked."""

import pytest

from stock import photo_import as P
from stock import service as S
from tests.test_stock import world  # noqa: F401  (world is a fixture)
from tests.test_transfers import JPG, seed

ROBOTS = b"User-agent: *\nDisallow: /search?*\nDisallow: /cart*\n"
T = "https://www.titan.co.in"
PAGE = T + "/product/titan-blue-watch-for-men-%s.html"
IMG = T + "/dw/image/v2/X/images/Titan/Catalog/%s_1.jpg"


def site(extra=None, asked=None):
    urls = "".join(f"<url><loc>{PAGE % m}</loc></url>" for m in ("1111nm01", "2222nm01", "7777nm01"))
    web = {T + "/robots.txt": ROBOTS, T + "/sitemap-product.xml": f"<urlset>{urls}</urlset>".encode(),
           PAGE % "1111nm01": f'<img src="{IMG % "9999NM09"}?sw=115"><meta property="og:image" content="{IMG % "1111NM01"}?sw=800&amp;sh=800">'.encode(),
           PAGE % "2222nm01": f'<img src="{IMG % "8888NM01"}">'.encode(),               # only another model's picture
           IMG % "1111NM01" + "?sw=600&sh=600": JPG, "https://www.fastrack.in/robots.txt": ROBOTS, **(extra or {})}

    def fetch(url, limit, accept="*/*"):
        P._check(url)
        if asked is not None:
            asked.append(url)
        r = web.get(url)
        if isinstance(r, Exception):
            raise r
        return r
    return fetch


@pytest.fixture
def ready(world, as_user, conn, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(P, "PAUSE", 0)
    seed(as_user, world, conn)
    return app.config["DB_PATH"]


def test_it_fills_in_the_missing_pictures(ready, world, as_user, conn, app, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(P, "fetch", site(asked=asked))
    with app.app_context():
        assert set(P.wanted(conn)) == {"1111NM01", "2222NM01", "3333NM01"}
        assert P._claim(conn) and not P._claim(conn)              # one run at a time
        P.run(ready)
        assert P.status(conn) == {"running": False, "error": None}
        assert P.wanted(conn) == {}                               # the two not found aren't asked for again yet
        assert not P.start(app, conn)
    assert not any("search" in u or "7777" in u for u in asked)   # only what's needed, never the search page
    c = as_user(world["nirala_mgr"])
    assert c.get("/stock/transfers/photo/1111NM01").data == JPG
    assert c.get("/stock/transfers/photo/2222NM01").status_code == 404
    assert c.get("/stock/transfers/photos").get_json() == {"photos": {"1111NM01": 1}, "running": False}


def test_a_staff_photo_is_never_replaced(ready, world, as_user, conn, app, monkeypatch):  # noqa: F811
    from stock.transfers import store_photo
    monkeypatch.setattr(P, "fetch", site())
    mine = JPG[:4] + b"mine" + JPG[-2:]
    m = as_user(world["mall_mgr"])
    assert m.post("/stock/transfers/photo/1111NM01", data=mine, content_type="image/jpeg").status_code == 200
    with app.app_context():
        assert "1111NM01" not in P.wanted(conn)
        assert store_photo(conn, ready, "1111NM01", JPG, None, "titan") is False
    assert m.get("/stock/transfers/photo/1111NM01").data == mine
    assert conn.execute("SELECT source FROM stock_photos").fetchone()[0] == "staff"


def test_a_refusal_stops_it_and_it_rests(ready, world, as_user, conn, app, monkeypatch):  # noqa: F811
    asked = []
    no = P.Refused("www.titan.co.in answered 403")
    monkeypatch.setattr(P, "fetch", site({PAGE % "2222nm01": no}, asked))
    with app.app_context():
        assert P._claim(conn)
        P.run(ready)
        assert "403" in P.status(conn)["error"] and not P._claim(conn)
        assert "2222NM01" in P.wanted(conn)                        # not counted as missing: tried again later
    assert PAGE % "1111nm01" not in asked                           # it stopped there
    assert "answered 403" in as_user(world["owner"]).get("/stock/transfers").get_data(as_text=True)
    assert "answered 403" not in as_user(world["mall_mgr"]).get("/stock/transfers").get_data(as_text=True)


def test_robots_and_other_sites(ready, conn, app, monkeypatch):
    monkeypatch.setattr(P, "fetch", site({T + "/robots.txt": b"User-agent: *\nDisallow: /product/\n"}))
    assert P.find_pages({"1111NM01"}) == {}
    for bad in ("http://www.titan.co.in/x", "https://evil.example/x", "https://www.titan.co.in:8443/x", "https://169.254.169.254/"):
        with pytest.raises(P.Refused):
            P._check(bad)
