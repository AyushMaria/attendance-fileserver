"""The Stock section: Titan stock health inside the attendance portal.

Pages: /stock (dashboard), /stock/upload, /stock/incentives, /stock/reorder.
The pages fetch their data from /stock/api/... as JSON, with the signed-in
session (and the CSRF token for changes). Who may see what is in stock/service.py."""

import functools

from flask import Blueprint, abort, g, jsonify, render_template, request

import auth
import db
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
    return render_template("stock/dashboard.html", stk=svc.me(g.user, db.get_db()))


@bp.get("/upload")
@stock_access
def upload_page():
    m = svc.me(g.user, db.get_db())
    if not m["can_upload"]:
        abort(404)
    stores = [s for s in STORES if s["id"] in m["stores"]]
    return render_template("stock/upload.html", stk=m, stores=stores)


@bp.get("/reorder")
@stock_access
def reorder_page():
    return render_template("stock/reorder.html", stk=svc.me(g.user, db.get_db()))


@bp.get("/api/reorder")
@stock_access
def api_reorder():
    return jsonify(svc.reorder(g.user, db.get_db()))


@bp.get("/incentives")
@stock_access
def incentives_page():
    return render_template("stock/incentives.html", stk=svc.me(g.user, db.get_db()))


# ---- data ---------------------------------------------------------------------------

@bp.get("/api/data")
@stock_access
def api_data():
    return jsonify(svc.dashboard(g.user, db.get_db()))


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
                       {"rows": b.get("rows"), "file": (body or {}).get("filename", "")[:80]}))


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
