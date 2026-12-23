"""Display norms for the dashboard: how many watches Titan wants on show in each display group, and
how many the store has, from the weekly alignment report. Figures are the report's own (in store plus
on the way), as of its date, so they match what the ABM sees."""

from .alignment import TOP_RANKS
from .compute import keys

EOL = "EOL"


def _rank_order(rank):
    r = (rank or "").upper()
    return TOP_RANKS.index(r) if r in TOP_RANKS else len(TOP_RANKS)


def display_norms(alignment, stores):
    """stores: [(store_id, name)]. One entry per store that has display groups in the report."""
    al = alignment or {}
    skus = al.get("skus") or {}
    out = []
    for sid, name in stores:
        doc = (al.get("stores") or {}).get(sid) or {}
        groups = [g for g in doc.get("groups") or [] if g.get("norm")]
        if not groups:
            continue
        missing = {}
        for r in doc.get("rows") or []:
            if not r.get("buffer") or r["site"] + r["transit"] > 0:
                continue
            meta = skus.get(keys(r["sku"])[0]) or ["", "", ""]
            if EOL in ((r.get("status") or "").upper(), (meta[2] or "").upper()):
                continue
            missing.setdefault(r["dg"], []).append({"sku": r["sku"], "rank": meta[1]})
        rows = []
        for g in groups:
            short = max(g["norm"] - g["have"], 0)
            rows.append({"dg": g["dg"], "norm": g["norm"], "have": g["have"], "short": short,
                         "missing": sorted(missing.get(g["dg"], []), key=lambda m: (_rank_order(m["rank"]), m["sku"]))
                         if short else []})
        rows.sort(key=lambda g: (-g["short"], g["have"] / g["norm"], g["dg"]))
        out.append({"store": name, "date": al.get("date"), "norm": sum(g["norm"] for g in rows),
                    "filled": sum(min(g["have"], g["norm"]) for g in rows), "short": sum(g["short"] for g in rows),
                    "below": sum(1 for g in rows if g["short"]), "groups": rows})
    return out
