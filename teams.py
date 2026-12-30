"""
Teams: separate shops that share one attendance device.

The Mall device is used by three shops (Titan + Fastrack, Helios and Mia by
Tanishq). A team only splits what the attendance pages show. Punches, leave,
payroll and logins still belong to the store.

employees.team holds the team's key. '' means nobody has placed that person
yet (a new joiner): they are listed under "Not placed yet" until the Owner
picks a team on Stores > staff names.
"""

import db

TEAMS = {
    "mall": [("titan", "Titan + Fastrack"), ("helios", "Helios"), ("mia", "Mia by Tanishq")],
}
UNPLACED = ("none", "Not placed yet")

# Who works where, as the Owner listed them on 30 Dec 2026. Everyone else at
# the store then goes to the first team. Applied once; after that the staff
# names page decides.
FIRST_PLACING = {
    "mall": {"helios": ["Ziya", "Rizwan", "Wajed"], "mia": ["Shivani", "Grisha", "Faizan"]},
}


def for_store(store):
    return TEAMS.get(store, [])


def key_of(store, person):
    key = person["team"]
    return key if key in dict(for_store(store)) else UNPLACED[0]


def in_use(store, people):
    """[(key, name)] of the teams to show, or [] when the store isn't split."""
    keys = {key_of(store, p) for p in people}
    if not for_store(store) or keys <= {UNPLACED[0]}:
        return []
    return [t for t in for_store(store) + [UNPLACED] if t[0] in keys]


def place_first(conn, log=print):
    """Put the staff in their teams, once per store. Safe for both server processes at once."""
    for store, wanted in FIRST_PLACING.items():
        setting = f"teams:{store}"
        conn.execute("BEGIN IMMEDIATE")
        try:
            people = conn.execute("SELECT user_id, name FROM employees WHERE store=? AND hidden=0",
                                  (store,)).fetchall()
            if not people or conn.execute("SELECT 1 FROM settings WHERE key=?", (setting,)).fetchone():
                conn.rollback()
                continue
            placed, unsure = {}, []
            for team, names in wanted.items():
                for name in names:
                    hits = [p["user_id"] for p in people if name.lower() in (p["name"] or "").lower().split()]
                    if len(hits) == 1:
                        placed[hits[0]] = team
                    else:
                        unsure.append(f"{name} ({len(hits)} matches)")
            first = for_store(store)[0][0]
            for p in people:
                conn.execute("UPDATE employees SET team=? WHERE store=? AND user_id=?",
                             (placed.get(p["user_id"], first), store, p["user_id"]))
            db.set_setting(conn, setting, "placed")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        log(f"teams: {store}: {len(placed)} placed by name, {len(people) - len(placed)} in {first}; "
            f"not placed by name: {', '.join(unsure) or 'none'}")
