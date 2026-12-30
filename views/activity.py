"""The Activity page in plain sentences ("rahul approved Neha's leave"), grouped by day."""

from datetime import timedelta

import clock
from attendance import CODE_LABELS, WEEKDAY_NAMES

KIND_WORDS = {"stock": "closing stock", "sales": "CRO sales", "alignment": "alignment report"}


class Names:
    """Looks up store and staff names once per page."""

    def __init__(self, conn):
        self.conn = conn
        self.stores = {r["store"]: r["display_name"] or r["store"]
                       for r in conn.execute("SELECT store, display_name FROM stores")}
        self.people = {(r["store"], str(r["user_id"])): r["name"]
                       for r in conn.execute("SELECT store, user_id, name FROM employees")}
        self._leaves = {}

    def store(self, s):
        return self.stores.get(s, s or "")

    def person(self, store, user_id):
        name = self.people.get((store, str(user_id)))
        return name or f"#{user_id}" + (f" at {self.store(store)}" if store else "")

    def leave(self, target, d):
        """(store, user_id, from, to) for a 'leave:<id>' target."""
        if d.get("store") and d.get("user_id"):
            return d["store"], d["user_id"], d.get("from"), d.get("to")
        lid = (target or "").partition(":")[2]
        if lid not in self._leaves:
            row = self.conn.execute("SELECT store, user_id, start_date, end_date FROM leaves WHERE id=?",
                                    (lid,)).fetchone() if lid.isdigit() else None
            self._leaves[lid] = tuple(row) if row else ("", "", None, None)
        return self._leaves[lid]


def isodate_text(value):
    from datetime import date
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    text = f"{d:%a} {d.day} {d:%b}"
    return text if d.year == clock.today().year else f"{text} {d.year}"


def _dates(a, b):
    if not a:
        return ""
    return isodate_text(a) if not b or a == b else f"{isodate_text(a)} – {isodate_text(b)}"


def _poss(name):
    return name + ("'" if name.endswith("s") else "'s")


def describe(r, d, n):
    """One plain sentence for an activity row. Falls back to the raw action."""
    a, t = r["action"], r["target"] or ""
    who = r["username"] or ""
    if a == "login.ok":
        return f"{who} signed in"
    if a == "login.fail":
        return f"Wrong password for {t}" if t else "A sign-in failed"
    if a == "login.locked":
        return f"{t} was locked out after too many wrong passwords"
    if a == "login.inactive":
        return f"{t} tried to sign in, but the account is deactivated"
    if a == "logout":
        return f"{who} signed out"
    if a == "password.change":
        return f"{who} changed their password"
    if a == "signout.all":
        return f"{who} signed out on every device"
    if a == "owner.bootstrap":
        return f"The first Owner account, {t}, was set up"
    if a == "sync":
        new = d.get("new")
        return f"{n.store(t)} synced" + (f": {new} new punch{'es' if new != 1 else ''}" if new is not None else "")
    if a == "sync.refused":
        return "A store PC tried to sync with a wrong key"
    if a.startswith("leave.") and t.startswith("leave:"):
        store, uid, frm, to = n.leave(t, d)
        p, when = n.person(store, uid), _dates(frm, to)
        half = f", {d['half']} half" if d.get("half") else ""
        span = f" ({when}{half})" if when else ""
        verb = a.split(".", 1)[1]
        if verb == "request":
            return f"{who} asked for leave for {p}{span}"
        if verb == "record":
            return f"{who} recorded leave for {p}{span}"
        if verb in ("approve", "reject", "approved", "rejected"):
            return f"{who} {verb.rstrip('d')}d {_poss(p)} leave{span}"
        if verb == "cancel":
            return f"{who} cancelled {_poss(p)} leave request{span}"
        if verb == "withdraw":
            return f"{who} withdrew {_poss(p)} leave{span}"
        if verb == "revoke":
            return f"{who} cancelled {_poss(p)} approved leave{span}"
    if a == "leave.tally":
        return f"{who} updated the leave balances at {n.store(t)}"
    if a in ("day.mark", "day.clear", "weekly_off.set", "person.hide", "person.show") or a.startswith("comp."):
        parts = t.split(":")
        store, uid = (parts + ["", ""])[:2]
        day = parts[2] if len(parts) > 2 else ""
        p = n.person(store, uid) if uid else t
        if a == "day.mark":
            return f"{who} marked {p} as {CODE_LABELS.get(d.get('code'), d.get('code', '')).lower()}" + (f" on {_dates(day, None)}" if day else "")
        if a == "day.clear":
            return f"{who} undid the correction for {p}" + (f" on {_dates(day, None)}" if day else "")
        if a == "weekly_off.set":
            days = ", ".join(WEEKDAY_NAMES[x] for x in sorted(d.get("weekdays") or [])) or "no day"
            return f"{who} set {_poss(p)} weekly off to {days}" + (f" from {_dates(d.get('from'), None)}" if d.get("from") else "")
        if a == "person.hide":
            return f"{who or 'The system'} hid {p} from the calendars"
        if a == "person.show":
            return f"{who} showed {p} on the calendars again"
        kind = a.split(".", 1)[1]
        verb = {"grant": "granted", "cancel": "cancelled"}.get(kind, kind)
        return f"{who} {verb} a comp-off for {p}" + (f" (worked {_dates(day, None)})" if day else "")
    if a in ("holiday.add", "holiday.remove"):
        verb, prep = ("added", "to") if a == "holiday.add" else ("removed", "from")
        return f"{who} {verb} the holiday {d.get('name', '')} ({_dates(d.get('from'), d.get('to'))}) {prep} {_poss(n.store(t))} calendar"
    if a.startswith("store.") or a in ("shift.add", "shift.edit", "shift.delete", "staff.names", "roster.apply"):
        s = n.store(t)
        return {
            "store.add": f"{who} added the store {s}",
            "store.edit": f"{who} changed {_poss(s)} settings",
            "store.policy": f"{who} changed {_poss(s)} leave and late rules",
            "store.half_days": f"{who} changed {_poss(s)} half-day rule",
            "store.key.new": f"{who} made a new sync key for {s}",
            "store.key.revoke": f"{who} switched off {_poss(s)} sync key",
            "shift.add": f"{who} added the {d.get('name', '')} shift at {s}".replace("the  shift", "a shift"),
            "shift.edit": f"{who} changed the {d.get('name', '')} shift at {s}".replace("the  shift", "a shift"),
            "shift.delete": f"{who} removed the {d.get('name', '')} shift at {s}".replace("the  shift", "a shift"),
            "staff.names": f"{who} renamed staff at {s}",
            "roster.apply": f"The staff list for {s} was loaded",
        }.get(a, f"{who} changed {_poss(s)} settings")
    if a == "salary.set":
        store, _, uid = t.partition(":")
        amt = d.get("amount")
        from datetime import date as _date
        try:
            frm = _date.fromisoformat((d.get("from") or "") + "-01").strftime("%b %Y")
        except ValueError:
            frm = d.get("from") or ""
        return f"{who} set {_poss(n.person(store, uid))} salary" + (f" to ₹{amt:,.0f}" if isinstance(amt, (int, float)) else "") + (f" from {frm}" if frm else "")
    if a == "settings.comp":
        return f"{who} changed the comp-off rules"
    if a == "user.create":
        return f"{who} created the account {t}"
    if a == "user.bulk_create":
        return f"{who} created {d.get('created', 'several')} accounts at once"
    if a == "user.edit":
        return f"{who} changed the account {t}"
    if a == "user.reset_password":
        return f"{who} reset {_poss(t)} password"
    if a.startswith("user."):
        verb = {"deactivate": "deactivated", "activate": "reactivated", "delete": "deleted",
                "unlock": "unlocked"}.get(a.split(".", 1)[1], a.split(".", 1)[1])
        return f"{who} {verb} the account {t}"
    if a == "backup.download":
        return f"{who} downloaded a backup"
    if a == "stock.upload":
        store, _, kind = t.partition(":")
        return f"{who} uploaded the {KIND_WORDS.get(kind, kind)} report for {n.store(store) or store}"
    if a == "stock.photo":
        return f"{who} added a picture of {t}"
    if a == "stock.upload_mark":
        store, _, rest = t.partition(":")
        kind, _, day = rest.partition(":")
        what = f"the {KIND_WORDS.get(kind, kind)} report for {n.store(store) or store} on {day}"
        return f"{who} took back that {what} wasn't needed" if d.get("undo") else f"{who} marked {what} as not needed"
    if a == "stock.remove":
        store, _, kind = t.partition(":")
        return f"{who} removed the {KIND_WORDS.get(kind, kind)} report for {n.store(store) or store}"
    if a == "stock.alignment.upload":
        return f"{who} uploaded the weekly alignment report" + (f" ({_dates(t, None)})" if t else "")
    if a == "stock.order.upload":
        return f"{who} uploaded a watch order"
    if a == "stock.order.settings":
        return f"{who} changed the watch order settings"
    if a == "stock.arrival.reviewed":
        return f"{who} reviewed a stock arrival"
    if a == "stock.import_key":
        return f"{who} made a new email import key"
    if a == "stock.schemes.copied":
        return f"{who} copied {d.get('count', '')} incentive schemes".replace("  ", " ")
    if a == "demo.seed":
        return "Sample data was loaded"
    return f"{who or 'The system'} · {a}" + (f" {t}" if t else "")


def day_label(day):
    today = clock.today()
    if day == today:
        return "Today"
    if day == today - timedelta(days=1):
        return "Yesterday"
    return f"{day:%a} {day.day} {day:%b}" + ("" if day.year == today.year else f" {day.year}")
