"""Round A of the website changes: error pages, store names, the day view's pencil and 'still in'."""

from datetime import datetime


def test_not_found_uses_the_site_layout(app, make, as_user):
    make.store("mall")
    owner = make.user("boss", "owner")
    r = as_user(owner).get("/no-such-page")
    body = r.data.decode()
    assert r.status_code == 404 and "Page not found" in body and "Go to the home page" in body
    assert 'class="top"' in body                                    # the site's own header
    api = as_user(owner).get("/stock/api/no-such-thing")
    assert api.status_code == 404 and api.is_json


def test_store_names_not_ids_on_approvals(app, make, as_user, conn):
    make.store("mall")
    conn.execute("UPDATE stores SET display_name='Titan Mall' WHERE store='mall'")
    conn.commit()
    owner = make.user("boss", "owner")
    make.emp("mall", 101, "Aditi")
    body = as_user(owner).get("/approvals").data.decode()
    assert "Titan Mall · 101 Aditi" in body and "mall · 101" not in body


def test_day_view_says_still_in_before_closing(app, make, as_user, now):
    make.store("mall", close="21:00")
    owner = make.user("boss", "owner")
    make.emp("mall", 101, "Aditi")
    make.punch("mall", 101, "2026-10-07 09:30:00")
    now.set(datetime(2026, 10, 7, 12, 0))
    body = as_user(owner).get("/day/mall/2026-10-07").data.decode()
    assert "still in" in body and "no check-out" not in body.split("Timeline")[1].split("legend")[0]
    assert "Correct this day" in body                               # the pencil, not a word
    now.set(datetime(2026, 10, 7, 22, 0))
    assert "· no check-out" in as_user(owner).get("/day/mall/2026-10-07").data.decode()
