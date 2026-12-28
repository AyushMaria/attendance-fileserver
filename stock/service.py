"""Storage, permissions and the request handling behind the Stock pages.

Who sees what (attendance roles):
  Owner    every Titan store; uploads, removes reports, edits incentive schemes,
           sees the email-import log.
  Manager  the Titan stores of their attendance stores (Mall covers Titan Mall
           and the Fastrack store; Nirala covers Titan Nirala); uploads, views.
  Admin    the same stores, from their ticked stores; view only.
  CRO      no access.
"""

import hashlib
import hmac
import json
import secrets
import urllib.request
from datetime import date, datetime, timezone

import auth
from .compute import KINDS, STORES, compute, is_watch, store as titan_store
from .alignment import repair
from .norms import display_norms
from .incentives import DEFAULT_SCHEMES, KINDS as SCHEME_KINDS, STATUSES, TITAN_FLAGS, clean_scheme, evaluate, take_snapshot
from .incentives import now_iso
from .parse import parse as parse_file
from .reports import MAX_ROWS, merge_sales, rows_hash, slim

# Attendance store -> the Titan stores it runs.
TITAN_FOR = {"mall": ["mall", "fastrack"], "nirala": ["nirala"]}
OLD_SITE = "https://titan-stock-health.vercel.app"
LOG_SIZE = 100


# ---- who may do what ------------------------------------------------------------

def titan_stores(user, conn):
    if user is None or user["role"] == "cro":
        return []
    if user["role"] == "owner":
        return [s["id"] for s in STORES]
    mine = set()
    for st in auth.stores_for(user, conn):
        mine.update(TITAN_FOR.get(st, []))
    return [s["id"] for s in STORES if s["id"] in mine]


def me(user, conn):
    stores = titan_stores(user, conn)
    role = user["role"]
    label = {"owner": "Owner", "manager": "Manager", "admin": "View only"}.get(role, role)
    return {"role": role, "label": f"{user['display_name']} ({label})" if role != "owner" else "Owner",
            "stores": stores, "can_upload": role in ("owner", "manager") and bool(stores),
            "is_owner": role == "owner"}


def can_see(user, conn):
    return bool(titan_stores(user, conn))


def can_upload(user, conn, store_id):
    return user["role"] in ("owner", "manager") and store_id in titan_stores(user, conn)


# ---- storage ---------------------------------------------------------------------

def read_report(conn, store_id, kind):
    row = conn.execute("SELECT doc FROM stock_reports WHERE store=? AND kind=?", (store_id, kind)).fetchone()
    return json.loads(row["doc"]) if row else None


def read_all(conn):
    out = {}
    for row in conn.execute("SELECT store, kind, doc FROM stock_reports"):
        if row["kind"] in KINDS:        # old buffer reports, if any are still stored, are ignored
            out.setdefault(row["store"], {})[row["kind"]] = json.loads(row["doc"])
    return out


def load_reports(conn):
    """Every store's reports, with shelf ages from the weekly alignment report added as "ages"."""
    return with_alignment_ages(read_all(conn), load_alignment(conn))


def save_report(conn, store_id, kind, doc):
    conn.execute("INSERT INTO stock_reports (store, kind, doc) VALUES (?,?,?) "
                 "ON CONFLICT(store, kind) DO UPDATE SET doc=excluded.doc",
                 (store_id, kind, json.dumps(doc, ensure_ascii=False, separators=(",", ":"))))


def kv_get(conn, key, fallback=None):
    row = conn.execute("SELECT value FROM stock_kv WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else fallback


def kv_set(conn, key, value):
    conn.execute("INSERT INTO stock_kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, ensure_ascii=False)))


def load_alignment(conn):
    return repair(kv_get(conn, "alignment"))


def load_schemes(conn):
    return kv_get(conn, "schemes") or DEFAULT_SCHEMES


def append_log(conn, entry):
    kv_set(conn, "import_log", ([entry] + kv_get(conn, "import_log", []))[:LOG_SIZE])


# ---- dashboard -------------------------------------------------------------------

def with_alignment_ages(reports, alignment):
    """Add each store's rows from the weekly alignment report (shelf age, Titan's seller rating,
    stock in store and on the way) as "ages". Ages are moved on by the days between the alignment
    report and the closing stock, so they don't go stale during the week."""
    stores = (alignment or {}).get("stores") or {}
    al_date = (alignment or {}).get("date")
    out = dict(reports)
    for sid, a in stores.items():
        rows = a.get("rows")
        if not rows or not al_date:
            continue
        rep = dict(out.get(sid) or {})
        stock_date = str(((rep.get("stock") or {}).get("reportDate")) or "")[:10]
        try:
            shift = max((date.fromisoformat(stock_date) - date.fromisoformat(al_date)).days, 0) if stock_date else 0
        except ValueError:
            shift = 0
        aged = [{**r, "shelf_age": (r["shelf_age"] + shift) if r.get("shelf_age") is not None else None} for r in rows]
        rep["ages"] = {"rows": aged, "reportDate": al_date, "uploaded_at": alignment.get("uploaded_at"),
                       "by": alignment.get("by"), "filename": alignment.get("filename")}
        out[sid] = rep
    return out


def dashboard(user, conn):
    m = me(user, conn)
    # Every store feeds the transfer suggestions, so compute on everything, then show each login only its stores.
    d = compute(load_reports(conn))
    names = {s["name"] for s in STORES if s["id"] in m["stores"]}
    return {**d, "stock": [r for r in d["stock"] if r["store"] in names],
            "sales": [r for r in d["sales"] if r["store"] in names],
            "files": [f for f in d["files"] if f["store"] in names],
            "matched": {k: v for k, v in d["matched"].items() if k in names},
            "norms": display_norms(load_alignment(conn),
                                   [(s["id"], s["name"]) for s in STORES if s["id"] in m["stores"]]), "me": m}


# ---- uploads from the browser ------------------------------------------------------

def upload(user, conn, body):
    body = body if isinstance(body, dict) else {}
    store_id, kind, rows = body.get("store"), body.get("kind"), body.get("rows")
    s = titan_store(store_id)
    if not s or kind not in KINDS:
        return {"error": "Pick a store and a report."}, 400
    if not can_upload(user, conn, store_id):
        return {"error": "You can't upload for that store."}, 403
    if not isinstance(rows, list) or not rows:
        return {"error": "The file has no rows."}, 400
    if len(rows) > MAX_ROWS:
        return {"error": "The file is too large."}, 400
    sc = str(body.get("storeCode") or "").upper()
    theirs = next((x for x in STORES if x["code"] and x["code"] == sc and x["id"] != store_id), None)
    if theirs:                      # also when this store's own code isn't on record (Fastrack)
        return {"error": f"This is {theirs['name']}'s file ({sc}), not {s['name']}'s. Nothing was saved."}, 400
    if s["code"] and sc and sc != s["code"]:
        return {"error": f"This report is for store {sc}, not {s['name']} ({s['code']})."}, 400
    doc = {"kind": kind, "store": store_id, "storeCode": sc, "filename": str(body.get("filename") or "")[:120],
           "reportDate": str(body.get("reportDate") or "")[:40], "uploaded_at": now_iso(),
           "by": "owner" if user["role"] == "owner" else "manager", "by_user": user["display_name"],
           "rows": slim(kind, rows)}
    file_rows = len(doc["rows"])
    doc["file_hash"] = rows_hash(doc["rows"])
    if not sc and user["role"] != "owner":       # no store code in the file: is it another store's latest?
        for x in STORES:
            if x["id"] != store_id and (read_report(conn, x["id"], kind) or {}).get("file_hash") == doc["file_hash"]:
                return {"error": f"This is the same file already uploaded for {x['name']}, so it wasn't saved for {s['name']}."}, 400
    if kind == "sales":
        _add_to_history(conn, store_id, doc)
    doc["hash"] = rows_hash(doc["rows"])
    save_report(conn, store_id, kind, doc)
    if kind == "stock":
        from .order_service import track_stock
        track_stock(conn, store_id, doc)
    return {"ok": True, "store": s["name"], "kind": kind, "rows": file_rows, "reportDate": doc["reportDate"],
            "uploaded_at": doc["uploaded_at"], "history": doc.get("history")}, 200


def _add_to_history(conn, store_id, doc):
    """CRO sales build up: the new file replaces the days it covers and keeps every other day."""
    prev = read_report(conn, store_id, "sales") or {}
    doc["rows"], h = merge_sales(prev.get("rows"), doc["rows"])
    doc["history"] = h
    doc["reportDate"] = f"{h['from']} to {h['to']}" if h["from"] else doc.get("reportDate", "")


def upload_status(user, conn, store_id):
    if not titan_store(store_id) or store_id not in titan_stores(user, conn):
        return {"error": "Unknown store."}, 404
    out = {}
    for k in KINDS:
        d = read_report(conn, store_id, k)
        out[k] = {"uploaded_at": d.get("uploaded_at"), "reportDate": d.get("reportDate"), "rows": len(d.get("rows") or []),
                  "filename": d.get("filename")} if d else None
    return {"ok": True, "files": out}, 200


def remove(user, conn, store_id, kind):
    if user["role"] != "owner":
        return {"error": "Only the owner can remove reports."}, 403
    if not titan_store(store_id) or kind not in KINDS:
        return {"error": "Unknown report."}, 400
    n = conn.execute("DELETE FROM stock_reports WHERE store=? AND kind=?", (store_id, kind)).rowcount
    return {"ok": True, "removed": n}, 200


# ---- incentives --------------------------------------------------------------------

def incentives(user, conn):
    m = me(user, conn)
    schemes, reports = load_schemes(conn), load_reports(conn)
    visible = [s for s in schemes if any(i in m["stores"] for i in s["stores"])
               and (m["is_owner"] or s.get("status") != "draft")]
    brands = set()
    for sid in m["stores"]:
        for r in ((reports.get(sid) or {}).get("stock") or {}).get("rows") or []:
            if r.get("brand") and is_watch("", r["brand"]):
                brands.add(r["brand"])
    return {"me": m, "stores": [{"id": s["id"], "name": s["name"]} for s in STORES if s["id"] in m["stores"]],
            "options": {"kinds": SCHEME_KINDS, "statuses": STATUSES, "titan": TITAN_FLAGS, "brands": sorted(brands)},
            "schemes": [{**s, "results": evaluate(s, reports, m["stores"])} for s in visible]}


def save_scheme(user, conn, body):
    if user["role"] != "owner":
        return {"error": "Only the owner can change schemes."}, 403
    body = body if isinstance(body, dict) else {}
    schemes = load_schemes(conn)
    if body.get("action") == "delete":
        nxt = [s for s in schemes if s["id"] != body.get("id")]
        if len(nxt) == len(schemes):
            return {"error": "That scheme was not found."}, 404
        kv_set(conn, "schemes", nxt)
        return {"ok": True}, 200
    if body.get("action") == "save":
        sent = body.get("scheme") if isinstance(body.get("scheme"), dict) else {}
        prev = next((s for s in schemes if s["id"] == sent.get("id")), None)
        s, err = clean_scheme(sent, prev)
        if err:
            return {"error": err}, 400
        # Freeze the old-stock list when the rule is new or changed, or when the owner asks to refresh it.
        changed = not prev or (prev.get("rules") or {}).get("min_days") != s["rules"]["min_days"] \
            or ",".join(prev.get("stores") or []) != ",".join(s["stores"])
        if not s["rules"]["min_days"]:
            s["snapshot"] = None
        elif changed or body.get("refresh_snapshot") or not s["snapshot"]:
            s["snapshot"] = take_snapshot(s, load_reports(conn))
        nxt = [s if x["id"] == s["id"] else x for x in schemes] if prev else [s] + schemes
        kv_set(conn, "schemes", nxt)
        return {"ok": True, "scheme": s}, 200
    return {"error": "Unknown action."}, 400


def copy_old_schemes(user, conn, code, fetch=None):
    """One-off: bring the schemes over from the old Vercel site, with its owner code."""
    if user["role"] != "owner":
        return {"error": "Only the owner can do this."}, 403
    code = str(code or "").strip()
    if not code:
        return {"error": "Type the old site's owner code."}, 400
    fetch = fetch or _fetch_old
    try:
        status, data = fetch(code)
    except Exception:  # noqa: BLE001
        return {"error": "Couldn't reach the old site. Try again in a minute."}, 502
    if status == 403:
        return {"error": "The old site didn't accept that code."}, 400
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("schemes"), list):
        return {"error": "The old site sent something unexpected."}, 502
    if (data.get("me") or {}).get("role") != "owner":
        return {"error": "That's a manager code. Use the owner code, so drafts come across too."}, 400
    schemes = []
    for s in data["schemes"]:
        if isinstance(s, dict) and s.get("id"):
            s = {k: v for k, v in s.items() if k != "results"}
            schemes.append(s)
    kv_set(conn, "schemes", schemes)
    return {"ok": True, "copied": len(schemes), "names": [s.get("name") for s in schemes]}, 200


def _fetch_old(code):
    req = urllib.request.Request(OLD_SITE + "/api/incentives", headers={"x-code": code, "user-agent": "attendance-portal"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, None


# ---- the email import (Gmail Apps Script) -----------------------------------------------

def _hash(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_import_key(conn):
    """Makes a fresh key for the Apps Script and stores only its hash. Shown once."""
    key = secrets.token_urlsafe(24)
    kv_set(conn, "import_key_hash", _hash(key))
    return key


def import_key_ok(conn, key):
    stored = kv_get(conn, "import_key_hash")
    return bool(stored and key) and hmac.compare_digest(stored, _hash(key))


# Each store's Titan mailbox. The part before @ starts with the store code (wtlmww@ is Titan Nirala).
SENDERS = {"WTLMW": "nirala", "WTAMW": "mall", "FTAMW": "fastrack"}


def store_from_sender(sender):
    import re
    m = re.search(r"([A-Z0-9._%+-]+)@TITAN\.CO\.IN", str(sender or "").upper())
    if not m:
        return None
    hit = next((c for c in SENDERS if m.group(1).startswith(c)), None)
    return SENDERS[hit] if hit else None


def _date(s):
    """An email date as a UTC timestamp, or None."""
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.timestamp() if d.tzinfo else d.replace(tzinfo=timezone.utc).timestamp()


def email_import(conn, body):
    import base64
    import re
    body = body if isinstance(body, dict) else {}
    filename = str(body.get("filename") or "")
    sender = str(body.get("from") or "")
    email_date = str(body.get("date") or "")[:40]
    message_id = str(body.get("messageId") or "")[:40]

    def done(status, **extra):
        entry = {"at": now_iso(), "filename": filename[:120], "from": sender[:120], "email_date": email_date,
                 "messageId": message_id, "status": status, **extra}
        append_log(conn, entry)
        return {"ok": status in ("saved", "unchanged"), **entry}, 200

    if not re.search(r"\.(xlsx|xls|csv)$", filename, re.I):
        return done("skipped", reason="Not an Excel or CSV file.")
    try:
        parsed = parse_file(base64.b64decode(str(body.get("data") or "")))
    except Exception:  # noqa: BLE001 - an unreadable file is skipped, not an error
        parsed = {"error": "Could not open the file."}
    if parsed.get("error"):
        return done("skipped", reason=parsed["error"] if "buffer report" in parsed["error"] else "Not a report this site knows (closing stock or CRO-wise sales).")
    kind, rows = parsed["kind"], parsed["rows"]
    store_code = str(parsed.get("storeCode") or "").upper()
    if not rows:
        return done("skipped", kind=kind, reason="The file has no rows.")
    if len(rows) > MAX_ROWS:
        return done("skipped", kind=kind, reason="The file is too large.")

    # The report's own store code wins; the sender's mailbox is the fallback.
    by_code = next((s for s in STORES if s["code"] and s["code"] == store_code), None)
    by_sender = store_from_sender(sender)
    store_id = by_code["id"] if by_code else by_sender
    if not store_id:
        return done("skipped", kind=kind, store_code=store_code, reason="Could not tell which store this is for.")
    if by_code and by_sender and by_code["id"] != by_sender:
        return done("skipped", kind=kind, store=store_id, store_code=store_code,
                    reason=f"The file is for {by_code['name']} but came from another store's mailbox.")
    s = titan_store(store_id)

    slim_rows = slim(kind, rows)
    h = rows_hash(slim_rows)
    prev = read_report(conn, store_id, kind)
    if prev and (prev.get("file_hash") or prev.get("hash") or rows_hash(prev.get("rows") or [])) == h:
        return done("unchanged", kind=kind, store=s["name"], rows=len(slim_rows), reason="Same data as the report already loaded.")
    # Never let an older email replace a report that came from a newer one.
    prev_date = _date(((prev or {}).get("source") or {}).get("email_date"))
    this_date = _date(email_date)
    if prev_date and this_date and this_date < prev_date:
        return done("skipped", kind=kind, store=s["name"], reason="An older email than the report already loaded.")

    doc = {"kind": kind, "store": store_id, "storeCode": store_code, "filename": filename[:120],
           "reportDate": str(parsed.get("reportDate") or (f"emailed {email_date[:10]}" if email_date else ""))[:40],
           "uploaded_at": now_iso(), "by": "gmail",
           "source": {"from": sender[:120], "email_date": email_date, "messageId": message_id},
           "file_hash": h, "rows": slim_rows}
    if kind == "sales":
        _add_to_history(conn, store_id, doc)
    doc["hash"] = rows_hash(doc["rows"])
    save_report(conn, store_id, kind, doc)
    if kind == "stock":
        from .order_service import track_stock
        track_stock(conn, store_id, doc)
    return done("saved", kind=kind, store=s["name"], rows=len(slim_rows), report_date=doc["reportDate"])
