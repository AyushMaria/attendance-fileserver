from datetime import datetime

import pytest

import teams

NAMES = {1: "Imran Shaikh", 2: "Ziya", 3: "rizwan khan", 4: "Wajed", 5: "Shivani", 6: "Grisha", 7: "Faizan", 8: "Omar"}


@pytest.fixture
def mall(make, conn, now):
    now.set(datetime(2026, 12, 30, 12, 0))
    make.store("mall")
    make.store("nirala")
    for uid, name in NAMES.items():
        make.emp("mall", uid, name)
    make.emp("nirala", 1, "Tabassum")
    for uid in (1, 2, 5):
        make.punch("mall", uid, f"2026-12-30 09:0{uid}:00")
    assert make.user("boss", "owner") == 1
    teams.place_first(conn, log=lambda *_: None)


def placed(conn):
    return {r["user_id"]: r["team"] for r in conn.execute("SELECT user_id, team FROM employees WHERE store='mall'")}


def test_first_placing_happens_once(mall, make, conn):
    assert placed(conn) == {"1": "titan", "2": "helios", "3": "helios", "4": "helios",
                            "5": "mia", "6": "mia", "7": "mia", "8": "titan"}
    conn.execute("UPDATE employees SET team='mia' WHERE store='mall' AND user_id='8'")
    conn.commit()
    make.emp("mall", 9, "Ziya")                    # a later joiner isn't placed by guesswork
    teams.place_first(conn, log=lambda *_: None)
    assert placed(conn)["8"] == "mia" and placed(conn)["9"] == ""


def test_name_shared_by_two_people_is_not_guessed(make, conn):
    make.store("mall")
    make.emp("mall", 1, "Faizan Ali")
    make.emp("mall", 2, "Faizan Khan")
    said = []
    teams.place_first(conn, log=said.append)
    assert set(placed(conn).values()) == {"titan"} and "Faizan (2 matches)" in said[0]


def test_month_is_split_and_can_show_one_shop(mall, as_user):
    c = as_user(1)
    page = c.get("/calendar/mall/2026-12").text
    assert page.index("Titan + Fastrack · 2") < page.index("Helios · 3") < page.index("Mia by Tanishq · 3")
    assert page.index("Omar") < page.index("Helios · 3") < page.index("Wajed") < page.index("Mia by Tanishq · 3")
    one = c.get("/calendar/mall/2026-12?team=helios").text
    assert "Wajed" in one and "Omar" not in one and "Shivani" not in one
    assert "/calendar/mall/2026-11?team=helios" in one


def test_day_is_split_and_can_show_one_shop(mall, as_user):
    c = as_user(1)
    page = c.get("/day/mall/2026-12-30").text
    assert page.count('class="teamhead"') == 3
    one = c.get("/day/mall/2026-12-30?team=mia").text
    assert "Shivani" in one and "Grisha" in one and "Ziya" not in one
    assert c.get("/day/mall/2026-12-30?team=nonsense").text.count('class="teamhead"') == 3
    assert c.get("/day/mall?d=2026-12-29&team=mia").location.endswith("team=mia")


def test_home_lists_each_shop(mall, as_user):
    page = as_user(1).get("/").text
    for name in ("Titan + Fastrack", "Helios", "Mia by Tanishq"):
        assert name in page
    assert "1 of 3 in" in page


def test_other_stores_are_not_split(mall, as_user):
    c = as_user(1)
    for path in ("/calendar/nirala/2026-12", "/day/nirala/2026-12-30"):
        page = c.get(path).text
        assert 'aria-label="Shop"' not in page and "Not placed yet" not in page
    assert 'name="team_1"' not in c.get("/stores/nirala/names").text


def test_new_joiner_shows_as_not_placed_until_the_owner_places_them(mall, make, conn, as_user):
    make.emp("mall", 9, "Newcomer")
    c = as_user(1)
    assert "Not placed yet · 1" in c.get("/calendar/mall/2026-12").text
    c.post("/stores/mall/names", data={"name_9": "Newcomer", "team_9": "helios", "team_8": "bogus"})
    assert placed(conn)["9"] == "helios" and placed(conn)["8"] == "titan"
    assert "Not placed yet" not in c.get("/calendar/mall/2026-12").text
