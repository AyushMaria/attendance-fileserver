"""Fetches pictures for the watches on the Transfers page from Titan's own sites.

Titan and Fastrack publish a sitemap of their product pages, whose addresses end in the model number,
and each page names its picture file after the model. So: sitemap -> that model's page -> its first
picture, saved like one taken by staff. A staff photo is never replaced.

It keeps to what the sites allow (robots.txt, checked on every run; their search pages are off limits),
says who it is, waits between requests, and stops for some hours if a site refuses or fails."""

import html
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timedelta, timezone

import db

from .compute import keys

SITES = ("https://www.titan.co.in", "https://www.fastrack.in")
HOSTS = {urllib.parse.urlsplit(s).hostname for s in SITES}
AGENT = "WatchStorePortal/1.0 (Titan franchise stock portal; product pictures)"
JOB, MISSES = "photo_job", "photo_misses"
PAUSE = 2.5               # seconds between requests
PER_RUN = 300
RETRY_MISS_DAYS = 14
STALE = timedelta(minutes=3)     # a run that hasn't said anything for this long has died
REST = timedelta(hours=6)        # after a refusal or failure
PRODUCT = re.compile(r"<loc>\s*(https://[^<\s]+/product/[^<\s]*?-([a-z0-9]+)\.html)\s*</loc>", re.I)


class Refused(Exception):
    """The site said no, or can't be reached."""


class _SameSite(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check(url):
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or u.hostname not in HOSTS or u.port not in (None, 443):
        raise Refused(f"not a Titan address: {u.hostname}")


def fetch(url, limit, accept="*/*"):
    """The body at a Titan address; None when there's no such page."""
    _check(url)
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": accept})
    try:
        with urllib.request.build_opener(_SameSite).open(req, timeout=25) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return None
        raise Refused(f"{urllib.parse.urlsplit(url).hostname} answered {e.code}") from None
    except OSError as e:
        raise Refused(f"{urllib.parse.urlsplit(url).hostname}: {e}") from None
    return data if len(data) <= limit else None


def _robots(site):
    rp = urllib.robotparser.RobotFileParser()
    rp.parse((fetch(site + "/robots.txt", 200_000) or b"").decode("utf-8", "replace").splitlines())
    return rp


def find_pages(names):
    """{model: product page} for the models wanted, from the sites' product sitemaps."""
    out, refused = {}, []
    for site in SITES:
        try:
            rp = _robots(site)
            time.sleep(PAUSE)
            if not rp.can_fetch(AGENT, site + "/sitemap-product.xml"):
                continue
            xml = (fetch(site + "/sitemap-product.xml", 20_000_000) or b"").decode("utf-8", "replace")
        except Refused as e:
            refused.append(str(e))
            continue
        for url, model in PRODUCT.findall(xml):
            model, url = model.upper(), html.unescape(url)
            if model in names and model not in out and rp.can_fetch(AGENT, url):
                out[model] = url
        time.sleep(PAUSE)
    if len(refused) == len(SITES):
        raise Refused("; ".join(refused))
    return out


def picture(page_url, models):
    """The first picture of this model on its page. Its file must be named after the model."""
    page = (fetch(page_url, 6_000_000) or b"").decode("utf-8", "replace")
    names = "|".join(re.escape(m) for m in models)
    m = re.search(r"https://[^\"'\s<>\\]+/(?:%s)_1\.jpe?g" % names, html.unescape(page), re.I)
    if not m:
        return None
    time.sleep(PAUSE)
    data = fetch(m.group(0) + "?sw=600&sh=600", 1_500_000, "image/jpeg")
    return data if data and data[:3] == b"\xff\xd8\xff" else None


def _now():
    return datetime.now(timezone.utc)


def _ago(iso):
    try:
        return _now() - datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return timedelta(days=999)


def wanted(conn):
    """{key: [names to look for]} for Transfers watches with no picture, not looked for lately."""
    from . import service as svc
    from .transfers import suggestions
    have = {r["key"] for r in conn.execute("SELECT key FROM stock_photos")}
    misses = svc.kv_get(conn, MISSES) or {}
    out = {}
    for x in sorted(suggestions(svc.load_reports(conn)), key=lambda x: x["when"] != "now"):
        if x["key"] not in have and _ago(misses.get(x["key"])) > timedelta(days=RETRY_MISS_DAYS):
            out[x["key"]] = keys(x["sku"])
    return out


def status(conn):
    """{running, error} for the page."""
    from . import service as svc
    job = svc.kv_get(conn, JOB) or {}
    return {"running": job.get("state") == "running" and _ago(job.get("at")) < STALE, "error": job.get("error")}


def _claim(conn):
    """True when this worker may start a run: none is going and no site has just refused."""
    from . import service as svc
    conn.execute("BEGIN IMMEDIATE")
    job = svc.kv_get(conn, JOB) or {}
    busy = job.get("state") == "running" and _ago(job.get("at")) < STALE
    resting = job.get("error") and _ago(job.get("at")) < REST
    if busy or resting:
        conn.rollback()
        return False
    svc.kv_set(conn, JOB, {"state": "running", "at": _now().isoformat()})
    conn.commit()
    return True


def run(path):
    """One pass over the missing pictures. Call only after _claim."""
    from . import service as svc
    from .transfers import store_photo
    conn = db.connect(path)
    got = missed = 0
    error = None

    def note(state):
        svc.kv_set(conn, JOB, {"state": state, "at": _now().isoformat(), "error": error, "got": got, "missed": missed})
        conn.commit()
    try:
        todo = dict(list(wanted(conn).items())[:PER_RUN])
        pages = find_pages({n for names in todo.values() for n in names}) if todo else {}
        for key, names in todo.items():
            page = next((pages[n] for n in names if n in pages), None)
            data = None
            if page:
                time.sleep(PAUSE)
                data = picture(page, names)
            if data and store_photo(conn, path, key, data, None, "titan"):
                got += 1
            elif not data:
                missed += 1
                misses = svc.kv_get(conn, MISSES) or {}
                misses[key] = _now().isoformat()
                svc.kv_set(conn, MISSES, misses)
            note("running")
    except Refused as e:
        error = str(e)[:200]
    except Exception as e:  # noqa: BLE001 - runs unattended: record it, never take the site down
        conn.rollback()
        error = f"{type(e).__name__}: {e}"[:200]
    try:
        note("done")
        print(f"watch pictures: {got} saved, {missed} not on Titan's sites" + (f"; stopped: {error}" if error else ""), flush=True)
    finally:
        conn.close()


def start(app, conn):
    """Starts a run in the background if any picture is missing. Returns at once."""
    if not app.config.get("PHOTO_IMPORT") or not wanted(conn) or not _claim(conn):
        return False
    threading.Thread(target=run, args=(app.config["DB_PATH"],), name="watch-pictures", daemon=True).start()
    return True
