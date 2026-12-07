"""Round C of the website changes: home names, the approvals list, Stores tabs, staff names, month shading."""

from datetime import datetime


def test_home_names_who_is_late_and_not_in(app, make, as_user, now):
    make.store("mall", start="10:00", grace=10, close="21:00")
    owner = make.user("boss", "owner")
    make.emp("mall", 101, "Aditi")
    make.emp("mall", 102, "Rahul")
    make.punch("mall", 101, "2026-10-07 10:40:00")
    now.set(datetime(2026, 10, 7, 12, 0))
    body = as_user(owner).get("/").data.decode()
    assert "<b>Late:</b> Aditi" in body and "<b>Not in yet:</b> Rahul" in body


def test_approvals_show_recent_lateness(app, make, as_user, conn, now):
    make.store("mall", start="10:00", grace=10, close="21:00")
    owner = make.user("boss", "owner")
    make.emp("mall", 101, "Aditi")
    for d in ("01", "02", "03"):
        make.punch("mall", 101, f"2026-10-{d} 10:45:00")
        make.punch("mall", 101, f"2026-10-{d} 19:00:00")
    make.leave("mall", 101, "2026-10-20", "2026-10-20", status="pending")
    now.set(datetime(2026, 10, 7, 12, 0))
    body = as_user(owner).get("/approvals").data.decode()
    assert 'class="qrow"' in body and "Last 30 days: 3 late" in body


def test_stores_page_tabs_and_setting_lines(app, make, as_user):
    make.store("mall")
    owner = make.user("boss", "owner")
    body = as_user(owner).get("/stores").data.decode()
    assert 'id="storetabs"' in body and 'class="sname">Hours' in body and "No sync key yet." in body


def test_staff_names_show_the_device_name(app, make, as_user, conn):
    make.store("mall")
    owner = make.user("boss", "owner")
    make.emp("mall", 101, "Aditi")
    conn.execute("UPDATE employees SET name='Aditi Sharma', name_locked=1, device_name='ADITI' WHERE user_id='101'")
    conn.commit()
    body = as_user(owner).get("/stores/mall/names").data.decode()
    assert "Name on the device" in body and "ADITI" in body


def test_month_shades_today(app, make, as_user, now):
    make.store("mall")
    owner = make.user("boss", "owner")
    make.emp("mall", 101, "Aditi")
    make.punch("mall", 101, "2026-10-07 09:00:00")
    now.set(datetime(2026, 10, 7, 12, 0))
    body = as_user(owner).get("/calendar/mall/2026-10").data.decode()
    assert 'class="tdy ' in body and "Key to the colours" in body
