"""The Stock section: Titan stock health inside the attendance portal.

Pages: /stock (dashboard), /stock/upload, /stock/record (missing uploads), /stock/incentives, /stock/orders.
The pages fetch their data from /stock/api/... as JSON, with the signed-in
session (and the CSRF token for changes). Who may see what is in stock/service.py."""

import functools

from flask import Blueprint, Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, url_for

import auth
import clock
import db
from stock import coverage, transfers
from stock import order_service as osvc
from stock import service as svc
from stock.compute import STORES

bp = Blueprint("stock", __name__, url_prefix="/stock")


@bp.app_context_processor
def stock_menu():
    def stock_visible():
        user = g.get("user")
        return bool(user) and svc.can_see(user, db.get_db())
    return {"stock_visible": stock_visible}


def stock_access(view):
    @functools.wraps(view)
    @auth.login_required
    def wrapped(*args, **kwargs):
        if not svc.can_see(g.user, db.get_db()):
            abort(404)
        return view(*args, **kwargs)
    return wrapped


def reply(result, audit=None):
    body, status = result
    if audit and status == 200:
        conn = db.get_db()
        db.audit(conn, g.user["id"], audit[0], audit[1], audit[2] if len(audit) > 2 else None, auth.client_ip())
    db.get_db().commit()
    return jsonify(body), status


# ---- pages ------------------------------------------------------------------------

@bp.get("")
@stock_access
def dashboard():
    conn = db.get_db()
    m = svc.me(g.user, conn)
    gaps = coverage.record(conn, m["stores"], clock.now_local(), 7)["missing"]
    return render_template("stock/dashboard.html", stk=m, pending=osvc.pending_info(g.user, conn), gaps=gaps)


@bp.get("/record")
@stock_access
def record_page():
    """Which days' reports are missing, for the stores this person sees."""
    conn = db.get_db()
    m = svc.me(g.user, conn)
    people = m["role"] in ("owner", "admin")         # who missed it, and whether they were at work
    days = _days(request.args.get("days"))
    return render_template("stock/record.html", stk=m, days=days, people=people,
                           rec=coverage.record(conn, m["stores"], clock.now_local(), days, attendance=people))


def _days(text):
    return int(text) if text in ("7", "14", "31", "62") else 14


@bp.post("/record")
@stock_access
def record_mark():
    if g.user["role"] != "owner":
        abort(404)
    conn = db.get_db()
    err = coverage.mark(g.user, conn, request.form)
    conn.commit()
    flash(err or ("Undone." if request.form.get("undo") else "Marked as not needed."), "error" if err else "ok")
    return redirect(url_for("stock.record_page", days=_days(request.args.get("days"))))


@bp.get("/upload")
@stock_access
def upload_page():
    m = svc.me(g.user, db.get_db())
    if not m["can_upload"]:
        abort(404)
    stores = [s for s in STORES if s["id"] in m["stores"]]
    return render_template("stock/upload.html", stk=m, stores=stores,
                           codes={s["code"]: {"id": s["id"], "name": s["name"]} for s in stores if s["code"]})


@bp.get("/incentives")
@stock_access
def incentives_page():
    return render_template("stock/incentives.html", stk=svc.me(g.user, db.get_db()))


# ---- data ---------------------------------------------------------------------------

@bp.get("/api/data")
@stock_access
def api_data():
    return jsonify(svc.dashboard(g.user, db.get_db()))


@bp.get("/api/picks")
@stock_access
def api_picks():
    return jsonify(osvc.picks(g.user, db.get_db()))


@bp.get("/api/imports")
@stock_access
def api_imports():
    if g.user["role"] != "owner":
        abort(404)
    conn = db.get_db()
    return jsonify({"ok": True, "log": svc.kv_get(conn, "import_log", []),
                    "has_key": bool(svc.kv_get(conn, "import_key_hash"))})


@bp.post("/api/import-key")
@stock_access
def api_import_key():
    if g.user["role"] != "owner":
        abort(404)
    conn = db.get_db()
    key = svc.new_import_key(conn)
    db.audit(conn, g.user["id"], "stock.import_key", "", None, auth.client_ip())
    conn.commit()
    # shown once, to the owner, never stored or logged
    return jsonify({"ok": True, "key": key})


@bp.post("/api/upload")
@stock_access
def api_upload():
    body = request.get_json(silent=True)
    res = svc.upload(g.user, db.get_db(), body)
    b = res[0]
    return reply(res, ("stock.upload", f"{(body or {}).get('store')}:{(body or {}).get('kind')}",
                       {"rows": b.get("rows"), "file": (body or {}).get("filename", "")[:80],
                        "covers": str((body or {}).get("reportDate") or "")[:40]}))


@bp.get("/api/upload")
@stock_access
def api_upload_status():
    return reply(svc.upload_status(g.user, db.get_db(), request.args.get("store")))


@bp.delete("/api/upload")
@stock_access
def api_remove():
    store, kind = request.args.get("store"), request.args.get("kind")
    return reply(svc.remove(g.user, db.get_db(), store, kind), ("stock.remove", f"{store}:{kind}"))


@bp.get("/api/incentives")
@stock_access
def api_incentives():
    return jsonify(svc.incentives(g.user, db.get_db()))


@bp.post("/api/incentives")
@stock_access
def api_save_scheme():
    body = request.get_json(silent=True) or {}
    res = svc.save_scheme(g.user, db.get_db(), body)
    name = (body.get("scheme") or {}).get("name") if isinstance(body.get("scheme"), dict) else body.get("id")
    return reply(res, (f"stock.scheme.{body.get('action')}", str(name or "")[:80]))


@bp.post("/api/copy-schemes")
@stock_access
def api_copy_schemes():
    body = request.get_json(silent=True) or {}
    res = svc.copy_old_schemes(g.user, db.get_db(), body.get("code"))
    return reply(res, ("stock.schemes.copied", "", {"count": res[0].get("copied")}))


# ---- watch orders -------------------------------------------------------------------

@bp.get("/orders")
@stock_access
def orders_page():
    return render_template("stock/orders.html", stk=svc.me(g.user, db.get_db()))


@bp.get("/orders/<int:oid>")
@stock_access
def order_page(oid):
    return render_template("stock/order.html", stk=svc.me(g.user, db.get_db()), oid=oid)


@bp.get("/orders/<int:oid>/file")
@stock_access
def order_file(oid):
    text, name = osvc.order_file(g.user, db.get_db(), oid, request.args.get("only") == "1")
    if text is None:
        abort(404)
    return Response(text, mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@bp.get("/api/orders")
@stock_access
def api_orders():
    return jsonify(osvc.listing(g.user, db.get_db()))


@bp.post("/api/orders")
@stock_access
def api_order_upload():
    f = request.files.get("file")
    data = f.read() if f else b""
    res = osvc.create(g.user, db.get_db(), request.form.get("store") or None, f.filename if f else "", data)
    return reply(res, ("stock.order.upload", str(res[0].get("id") or ""), {"file": (f.filename if f else "")[:80]}))


@bp.get("/api/orders/<int:oid>")
@stock_access
def api_order(oid):
    return reply(osvc.detail(g.user, db.get_db(), oid))


@bp.post("/api/orders/<int:oid>")
@stock_access
def api_order_act(oid):
    body = request.get_json(silent=True) or {}
    return reply(osvc.act(g.user, db.get_db(), oid, body), (f"stock.order.{body.get('action')}", str(oid)))


@bp.post("/api/order-settings")
@stock_access
def api_order_settings():
    return reply(osvc.save_settings(g.user, db.get_db(), request.get_json(silent=True)), ("stock.order.settings", ""))


@bp.post("/api/alignment")
@stock_access
def api_alignment():
    f = request.files.get("file")
    res = osvc.upload_alignment(g.user, db.get_db(), f.filename if f else "", f.read() if f else b"")
    return reply(res, ("stock.alignment.upload", res[0].get("date") or ""))


@bp.post("/api/arrivals")
@stock_access
def api_arrivals():
    return reply(osvc.dismiss_arrival(g.user, db.get_db(), request.get_json(silent=True)), ("stock.arrival.reviewed", ""))


@bp.get("/transfers")
@stock_access
def transfers_page():
    """What a store can ask another for, and what it can send, with pictures."""
    p = transfers.page(g.user, db.get_db(), request.args.get("store"))
    if not p:
        abort(404)
    return render_template("stock/transfers.html", stk=p["me"], p=p, can_add=g.user["role"] in ("owner", "manager"))


@bp.get("/pictures")
@stock_access
def pictures_page():
    """Add many watch pictures at once, matched by model number, and see which watches have none."""
    if g.user["role"] not in ("owner", "manager"):
        abort(404)
    p = transfers.pictures(g.user, db.get_db(), request.args.get("store"))
    return render_template("stock/pictures.html", stk=p["me"], p=p)


@bp.get("/transfers/photo/<key>")
@stock_access
def photo(key):
    f = transfers.photo_path(current_app.config["DB_PATH"], key)
    if not f:
        abort(404)
    r = send_file(f, mimetype="image/jpeg", max_age=30 * 86400)
    r.headers["Cache-Control"] = "private, max-age=2592000"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


@bp.post("/transfers/photo/<key>")
@stock_access
def photo_save(key):
    if (request.content_length or 0) > transfers.MAX_PHOTO:
        return jsonify(error="The picture is too large."), 400
    body, status = transfers.save_photo(g.user, db.get_db(), current_app.config["DB_PATH"], key, request.get_data())
    return jsonify(body), status
