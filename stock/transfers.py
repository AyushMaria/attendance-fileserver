"""What each store can ask another store for, and what it can send, with a picture of each design.

A piece can be spared when it has been on that shelf over 6 months (the dashboard's "Move to the other
store" list, taken as it is), or when the store holds more than its own Titan buffer. It is offered to
a store where the design sells well and which is under its buffer, or has none at all. "later" lists
old pieces that sell well at the other store, which already has enough.

Pictures are added by staff, one at a time or many at once named by model number: one JPEG per design,
shared by every store, kept beside the database."""

import os
import re
from pathlib import Path

import db

from .compute import FAST, STORES, _n, _qty_index, _room, _rows, age_index, find, is_watch, keys
from .compute import compute

MAX_PHOTO = 1_500_000
KEY = re.compile(r"[A-Z0-9][A-Z0-9._-]{2,39}")


def suggestions(reports):
    """[{key, sku, desc, brand, from, to, qty, days, why, there, buffer, status, when}], best sellers first."""
    ids = {s["name"]: s["id"] for s in STORES}
    out, taken, old = {}, {}, set()

    def add(r, src, dst, qty, when, why, days, have, transit, buf, status):
        k = keys(r["sku"])[0]
        x = out.setdefault((src, dst, k, when), {
            "key": k, "sku": r["sku"], "desc": r.get("desc") or "", "brand": r.get("brand") or "", "from": src, "to": dst,
            "qty": 0, "when": when, "why": why, "days": days, "have": have, "transit": transit, "buffer": buf, "status": status})
        x["qty"] += qty

    for r in compute(reports)["stock"]:
        if not r["transfer"]:
            continue
        src, dst, k = ids[r["store"]], ids[r["to_store"]], keys(r["sku"])[0]
        old.add((src, k))
        send = r["move_qty"]
        args = (r["shelf_age"], r["other_store_qty"], r["other_store_transit"], r["other_store_buffer"], r["other_store_status"])
        if send > 0:
            taken[(dst, k)] = taken.get((dst, k), 0) + send
            add(r, src, dst, send, "now", "old", *args)
        else:
            add(r, src, dst, r["qty"], "later", "old", *args)

    idx = {s["id"]: age_index(_rows(reports, s["id"], "ages")) for s in STORES}
    on_hand = {s["id"]: _qty_index(_rows(reports, s["id"], "stock")) for s in STORES}
    for s in STORES:
        done = set()
        for r in _rows(reports, s["id"], "stock") or []:
            k = keys(r.get("sku"))[0]
            if k in done or (s["id"], k) in old:
                continue
            done.add(k)
            mine = find(idx[s["id"]], r.get("sku"))
            buf = _n(mine.get("buffer")) if mine else 0
            spare = on_hand[s["id"]].get(k, 0) - buf if buf > 0 else 0
            for o in STORES:
                if spare <= 0:
                    break
                if o["id"] == s["id"]:
                    continue
                ob = find(idx[o["id"]], r.get("sku"))
                if not ob or ob.get("status") not in FAST:
                    continue
                have, transit, obuf, _, room = _room(o["id"], ob, r.get("sku"), on_hand, {})
                send = min(spare, room - taken.get((o["id"], k), 0))
                if send > 0:
                    taken[(o["id"], k)] = taken.get((o["id"], k), 0) + send
                    spare -= send
                    add(r, s["id"], o["id"], send, "now", "extra", mine.get("shelf_age"), have, transit, obuf, ob.get("status"))
    rank = ["Very Fast Seller", "Fast Seller", "Medium Seller"]
    return sorted(out.values(), key=lambda x: (rank.index(x["status"]), -(x["days"] or 0), x["key"]))


def page(user, conn, store_id):
    """The lists for one store this person sees, or None."""
    from . import service as svc
    m = svc.me(user, conn)
    if not m["stores"]:
        return None
    store_id = store_id if store_id in m["stores"] else m["stores"][0]
    names = {s["id"]: s["name"] for s in STORES}
    pics = {r["key"]: r["version"] for r in conn.execute("SELECT key, version FROM stock_photos")}
    items = [{**x, "from_name": names[x["from"]], "to_name": names[x["to"]], "photo": pics.get(x["key"])}
             for x in suggestions(svc.load_reports(conn)) if store_id in (x["from"], x["to"])]
    pick = lambda side, when: [x for x in items if x[side] == store_id and x["when"] == when]  # noqa: E731
    stock = svc.read_all(conn)
    return {"me": m, "store": store_id, "store_name": names[store_id],
            "stores": [{"id": s, "name": names[s]} for s in m["stores"]],
            "ask": pick("to", "now"), "send": pick("from", "now"),
            "ask_later": pick("to", "later"), "send_later": pick("from", "later"),
            "dates": [(names[s["id"]], str(((stock.get(s["id"]) or {}).get("stock") or {}).get("reportDate") or "")[:10])
                      for s in STORES if (stock.get(s["id"]) or {}).get("stock")],
            "rated": bool(svc.load_alignment(conn))}


# ---- pictures ---------------------------------------------------------------------------------

def pictures(user, conn, store_id=None):
    """Every watch design in the chosen stores' closing stock: which have a picture, and which don't."""
    from . import service as svc
    m = svc.me(user, conn)
    names = {s["id"]: s["name"] for s in STORES}
    chosen = [store_id] if store_id in m["stores"] else m["stores"]
    all_reports = svc.load_reports(conn)
    pics = {r["key"] for r in conn.execute("SELECT key FROM stock_photos")}
    move = {x["key"] for x in suggestions(all_reports) if x["when"] == "now"}
    found, known = {}, set()
    for s in m["stores"]:
        for r in _rows(all_reports, s, "stock") or []:
            k = clean_key(r.get("sku") or "")
            if not k or not is_watch(r.get("brand_code"), r.get("brand")):
                continue
            known.add(k)
            if s in chosen:
                x = found.setdefault(k, {"key": k, "sku": r.get("sku"), "desc": r.get("desc") or "", "brand": r.get("brand") or "",
                                         "stores": [], "move": k in move, "photo": k in pics})
                if names[s] not in x["stores"]:
                    x["stores"].append(names[s])
    missing = sorted((x for x in found.values() if not x["photo"]), key=lambda x: (not x["move"], x["brand"], x["key"]))
    return {"me": m, "store": store_id if store_id in m["stores"] else None, "total": len(found), "missing": missing,
            "stores": [{"id": s, "name": names[s]} for s in m["stores"]],
            "known": sorted(known), "have": sorted(known & pics)}

def _file(db_path, key):
    return Path(db_path).resolve().parent / "watch_photos" / f"{key}.jpg"


def clean_key(text):
    k = keys(text)[0]
    return k if KEY.fullmatch(k) and ".." not in k else None


def save_photo(user, conn, db_path, key, data):
    if user["role"] not in ("owner", "manager"):
        return {"error": "Only a manager or an owner can add pictures."}, 403
    k = clean_key(key)
    from . import service as svc
    known = {keys(r.get("sku"))[0] for s in STORES for r in _rows(svc.read_all(conn), s["id"], "stock") or []}
    if not k or k not in known:
        return {"error": "That watch isn't in any store's closing stock."}, 404
    if len(data) > MAX_PHOTO:
        return {"error": "The picture is too large."}, 400
    if not (data[:3] == b"\xff\xd8\xff" and data.rstrip(b"\0")[-2:] == b"\xff\xd9"):
        return {"error": "That isn't a JPEG picture."}, 400
    store_photo(conn, db_path, k, data, user["id"])
    db.audit(conn, user["id"], "stock.photo", k, {})
    conn.commit()
    v = conn.execute("SELECT version FROM stock_photos WHERE key=?", (k,)).fetchone()["version"]
    return {"ok": True, "key": k, "version": v}, 200


def store_photo(conn, db_path, key, data, by):
    from . import service as svc
    conn.execute("BEGIN IMMEDIATE") if not conn.in_transaction else None
    f = _file(db_path, key)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, f)
    conn.execute("INSERT INTO stock_photos (key, version, by_user, at, source) VALUES (?,1,?,?,?) ON CONFLICT(key) DO UPDATE "
                 "SET version=version+1, by_user=excluded.by_user, at=excluded.at, source=excluded.source",
                 (key, by, svc.now_iso(), "staff"))
    conn.commit()


def photo_path(db_path, key):
    k = clean_key(key)
    f = _file(db_path, k) if k else None
    return f if f and f.is_file() else None
