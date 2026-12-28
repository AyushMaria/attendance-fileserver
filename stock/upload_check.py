"""Temporary, read-only: prints which days each store's reports cover, to the server log."""


def at_startup(path, since="2026-12-12"):
    import json

    import db
    from . import service as S
    conn = db.connect(path)
    try:
        for r in conn.execute("SELECT store, day, length(doc) n FROM stock_snapshots WHERE day>=? ORDER BY store, day", (since,)):
            print(f"upload-check stock {r['store']} {r['day']} {r['n']}", flush=True)
        for st in ("mall", "fastrack", "nirala"):
            doc = S.read_report(conn, st, "sales") or {}
            days = {}
            for x in doc.get("rows") or []:
                d = str(x.get("date") or "")[:10]
                if d >= since:
                    days[d] = days.get(d, 0) + 1
            print(f"upload-check sales {st} uploaded {doc.get('uploaded_at')} covers {doc.get('reportDate')} "
                  f"history {json.dumps(doc.get('history'))[:300]} days {json.dumps(dict(sorted(days.items())))}", flush=True)
        for r in conn.execute("SELECT a.*, u.display_name who FROM audit_log a LEFT JOIN users u ON u.id=a.actor "
                              "WHERE a.action LIKE 'stock.%' AND a.at>='2026-12-12' ORDER BY a.id"):
            r = dict(r)
            if "upload" in r["action"] or "import" in r["action"]:
                r.pop("ip", None)
                print("upload-check audit " + json.dumps(r)[:330], flush=True)
    except Exception as e:  # noqa: BLE001 - never stop the site starting
        print(f"upload-check failed: {e!r}", flush=True)
    finally:
        conn.close()
