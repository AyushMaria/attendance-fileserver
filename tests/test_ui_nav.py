"""Round B of the website changes: the phone More menu, the hidden empty Archive, Stock tabs and Activity."""

import os


def test_more_menu_and_archive_only_when_it_has_files(app, make, as_user):
    make.store("mall")
    owner = make.user("boss", "owner")
    c = as_user(owner)
    body = c.get("/").data.decode()
    assert 'class="moremenu"' in body and "Sign out" in body
    assert "/archive" not in body                                 # nothing archived yet
    folder = os.path.join(app.config["STORAGE_DIR"], "mall")
    os.makedirs(folder, exist_ok=True)
    open(os.path.join(folder, "report.xlsx"), "wb").close()
    assert "/archive" in c.get("/").data.decode()


def test_stock_pages_have_tabs(app, make, as_user):
    make.store("mall")
    owner = make.user("boss", "owner")
    body = as_user(owner).get("/stock/orders").data.decode()
    assert 'class="stabs"' in body and ">Incentives</a>" in body and "← Stock dashboard" not in body


def test_activity_reads_as_sentences(app, make, as_user, conn):
    make.store("mall")
    owner = make.user("boss", "owner")
    make.emp("mall", 101, "Aditi")
    cro = make.user("aditi", "cro", "mall", 101)
    c = as_user(cro)
    c.post("/leave", data={"from": "2026-10-20", "to": "2026-10-21", "reason": "wedding"})
    lid = conn.execute("SELECT id FROM leaves").fetchone()[0]
    o = as_user(owner)
    r = o.post(f"/approvals/{lid}/decide", data={"decision": "approve", "comment": ""})
    assert r.status_code == 302
    body = o.get("/audit").data.decode()
    assert "aditi asked for leave for Aditi (Tue 20 Oct – Wed 21 Oct)" in body
    assert "boss approved Aditi&#39;s leave" in body
