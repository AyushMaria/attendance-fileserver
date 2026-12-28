"""
Attendance website: live calendars, logins, leave and weekly offs.

Each store PC sends its device's staff list and punches to /api/sync every
30 minutes; everything else is worked out from those when a page is opened.

Railway variables:
    DB_PATH                    /data/.internal/attendance.db
    SECRET_KEY                 signs the sign-in cookie (keep it secret)
    STORAGE_DIR                /data - the old Excel reports, shown read-only on /archive
    REPORT_TZ                  stores' timezone (default Asia/Kolkata)
    BOOTSTRAP_OWNER_USERNAME   } creates the first Owner when there are no
    BOOTSTRAP_OWNER_PASSWORD   } accounts; delete both once you've signed in
"""

import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, g
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

import clock
import db

csrf = CSRFProtect()


def create_app(overrides=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "").strip(),
        DB_PATH=db.default_db_path(),
        STORAGE_DIR=os.environ.get("STORAGE_DIR", str(Path(__file__).parent / "uploads")),
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        WTF_CSRF_TIME_LIMIT=None,          # the token lives as long as the session
        PHOTO_IMPORT=os.environ.get("PHOTO_IMPORT", "1") == "1",   # watch pictures from Titan's sites
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,   # Titan sales reports can be large
        BOOTSTRAP_OWNER_USERNAME=os.environ.get("BOOTSTRAP_OWNER_USERNAME", "").strip(),
        BOOTSTRAP_OWNER_PASSWORD=os.environ.get("BOOTSTRAP_OWNER_PASSWORD", ""),
        DEMO_DATA=os.environ.get("DEMO_DATA", "") == "1",
    )
    if overrides:
        app.config.update(overrides)
    if not app.config["SECRET_KEY"]:
        # Both server processes must sign cookies with the same key, and it
        # must survive restarts, so without SECRET_KEY one is kept in a file
        # beside the database.
        app.config["SECRET_KEY"] = stored_secret(Path(app.config["DB_PATH"]).parent / "secret_key")

    # Railway serves https in front of the app; trust its forwarded headers
    # (one hop) so the app sees https, the real host and the visitor's IP.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    csrf.init_app(app)
    app.teardown_appcontext(db.close_db)

    from auth import bp as auth_bp, load_user, require_own_password
    from views.api import bp as api_bp
    from views.main import bp as main_bp
    from views.leave import bp as leave_bp
    from views.admin import bp as admin_bp
    from views.stock import bp as stock_bp
    from views.payroll import bp as payroll_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(leave_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(stock_bp)
    app.register_blueprint(payroll_bp)
    csrf.exempt(api_bp)                    # the sync key, no cookies
    app.before_request(load_user)
    app.before_request(require_own_password)

    register_template_helpers(app)
    register_error_pages(app)

    db.init_db(app.config["DB_PATH"])
    conn = db.connect(app.config["DB_PATH"])
    try:
        import auth
        auth.bootstrap_owner(conn, app.config["BOOTSTRAP_OWNER_USERNAME"],
                             app.config["BOOTSTRAP_OWNER_PASSWORD"])
        if app.config["DEMO_DATA"]:
            import demo
            demo.seed(conn)
        import roster
        roster.apply_all(conn, app.config.get("ROSTER_DIR", roster.ROSTER_DIR))
    finally:
        conn.close()
    return app


def stored_secret(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_hex(32))
    # the other process may have created it an instant ago; wait for content
    for _ in range(50):
        value = path.read_text().strip()
        if value:
            return value
        import time
        time.sleep(0.05)
    raise RuntimeError(f"Could not read the secret key from {path}")


ERRORS = {
    400: ("Something in that request wasn't right", "Go back and try again."),
    403: ("You don't have access to this page", "If you think you should, ask the Owner."),
    404: ("Page not found", "The link may be old, or the address mistyped."),
    405: ("That didn't work", "Go back and try again."),
    413: ("That file is too large", "Try a smaller file."),
    500: ("Something went wrong on our side", "Try again in a minute. If it keeps happening, tell the Owner."),
}


def register_error_pages(app):
    """Error pages in the site's own layout, with a way back; JSON for the API and the page scripts."""
    from flask import jsonify, render_template, request
    from flask_wtf.csrf import CSRFError
    from werkzeug.exceptions import HTTPException

    def page(code, title=None, text=None):
        t, x = ERRORS.get(code, ERRORS[500] if code >= 500 else ERRORS[400])
        title, text = title or t, text or x
        if request.path.startswith("/api/") or "/api/" in request.path or request.is_json:
            return jsonify({"error": title}), code
        try:
            return render_template("error.html", code=code, title=title, text=text), code
        except Exception:  # noqa: BLE001  (the database itself may be what failed)
            return (f"<!doctype html><title>{title}</title><p>{title}. {text}</p><p><a href='/'>Home</a></p>", code)

    @app.errorhandler(CSRFError)
    def csrf_failed(e):
        return page(400, "This page was open too long", "Go back, reload the page and try again.")

    @app.errorhandler(HTTPException)
    def http_error(e):
        if e.code is None or e.code < 400:    # redirects pass through untouched
            return e
        return page(e.code)

    @app.errorhandler(500)
    def server_error(e):
        return page(500)


def indian(n):
    """1234567 -> '12,34,567'"""
    s, neg = str(abs(int(n))), n < 0
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if neg else "") + s


def register_template_helpers(app):
    from attendance import CODE_LABELS, WEEKDAY_NAMES

    def localtime(value, fmt="%d %b %Y, %H:%M"):
        """A stored UTC time, shown in the stores' timezone."""
        if not value:
            return ""
        dt = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        local = dt.astimezone(clock.REPORT_TZ)
        return local.strftime(fmt)

    def ago(value):
        if not value:
            return "never"
        dt = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        mins = int((datetime.now(timezone.utc) - dt).total_seconds() // 60)
        if mins < 1:
            return "just now"
        if mins < 60:
            return f"{mins} min ago"
        if mins < 48 * 60:
            return f"{mins // 60} h ago"
        return f"{mins // (60 * 24)} days ago"

    def weekdays_label(days):
        if days is None:
            return "not set"
        if not days:
            return "none"
        return ", ".join(WEEKDAY_NAMES[d] for d in sorted(days))

    def isodate(value):
        """'2026-10-02' (or a date) -> 'Fri 2 Oct', with the year when it
        isn't this year."""
        if not value:
            return ""
        from datetime import date as _date
        d = _date.fromisoformat(value) if isinstance(value, str) else value
        text = f"{d:%a} {d.day} {d:%b}"
        return text if d.year == clock.today().year else f"{text} {d.year}"

    def storename(value):
        """'mall' -> 'Mall', from the Stores page."""
        names = g.get("_store_names")
        if names is None:
            names = {r["store"]: r["display_name"] or r["store"]
                     for r in db.get_db().execute("SELECT store, display_name FROM stores")}
            g._store_names = names
        return names.get(value, value) if value else value

    def inr(value):
        """1734500 -> '₹17.3 L', 25000000 -> '₹2.50 Cr', smaller amounts in full Indian style."""
        v = float(value or 0)
        if abs(v) >= 1e7:
            return f"₹{v / 1e7:.2f} Cr"
        if abs(v) >= 1e5:
            return f"₹{v / 1e5:.1f} L"
        return "₹" + indian(round(v))

    def storenames(value):
        """'mall, nirala' -> 'Mall, Nirala'"""
        return ", ".join(storename(s.strip()) for s in value.split(",")) if value else value

    app.jinja_env.filters["isodate"] = isodate
    app.jinja_env.filters["storename"] = storename
    app.jinja_env.filters["inr"] = inr
    app.jinja_env.filters["rupees"] = lambda v: "₹" + indian(round(float(v or 0)))
    app.jinja_env.filters["storenames"] = storenames
    app.jinja_env.filters["strftime_hm"] = lambda dt: dt.strftime("%H:%M")
    app.jinja_env.filters["localtime"] = localtime
    app.jinja_env.filters["ago"] = ago
    app.jinja_env.filters["weekdays"] = weekdays_label
    app.jinja_env.globals["CODE_LABELS"] = CODE_LABELS

    @app.context_processor
    def header_info():
        from views.common import header_context
        return header_context()


if os.environ.get("ATTENDANCE_NO_APP") != "1":
    app = create_app()
