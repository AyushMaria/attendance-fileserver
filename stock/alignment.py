"""Nikhil's weekly West 2 merchandise alignment report (.xlsb, about 13 MB, the whole region).

Three sheets:
  Alignment    per store and display group: Titan's display norm (how many watches should be on
               show) and "Total SAS + SIT", the pieces in the store or on the way. Titan's own
               align % is that total over the norm. Its other "SAS + SIT" column is measured
               against the buffer, so it is not used.
  Buffers      every store's buffers, with each design's display group, Titan rank (Item Category),
               product status and shelf age. We keep a design -> (display group, rank, status) map
               for the region, and our stores' own rows, which give the dashboard its shelf ages.
  Active Line  every design Titan currently sells, with its rank.
Only our three stores' display groups are kept; the design map covers the whole region, because
a proposal can offer designs our stores have never carried."""

import io
import re
from datetime import date

from .compute import keys

STORE_BY_CODE = {"WTLMW": "nirala", "WTAMW": "mall", "FTAMW": "fastrack"}
TOP_RANKS = ("SUPERHEAD", "HEAD")


def _n(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def _s(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _key(h):
    return re.sub(r"[^A-Z0-9%+]", "", str(h or "").upper())


def _with_header(rows, must):
    """Find the header row (within the first 6) holding all `must` columns; yield dicts after it."""
    rows = iter(rows)
    for _ in range(6):
        try:
            head = next(rows)
        except StopIteration:
            return
        names = [_key(h) for h in head]
        if all(m in names for m in must):
            idx = {}
            for i, k in enumerate(names):
                idx.setdefault(k, i)
            for r in rows:
                yield idx, r
            return


def _get(idx, r, k):
    i = idx.get(k)
    return r[i] if i is not None and i < len(r) else None


def read_sheets(data):
    """{sheet name: iterator of row lists} for .xlsb or .xlsx, streamed."""
    if data[:4] != b"PK\x03\x04":
        raise ValueError("not an Excel file")
    import zipfile
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    if any(n.endswith(".bin") for n in names):
        from pyxlsb import open_workbook
        wb = open_workbook(io.BytesIO(data))

        def gen(name):
            with wb.get_sheet(name) as sh:
                for row in sh.rows():
                    yield [c.v for c in row]
        return {name: gen(name) for name in wb.sheets}
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    return {ws.title: (list(r) for r in ws.iter_rows(values_only=True)) for ws in wb.worksheets}


def report_date(filename, fallback=None):
    """'West2 Merchandise Alignment Report 011226.xlsb' -> 2026-12-01."""
    m = re.search(r"(\d{2})(\d{2})(\d{2})(?!\d)", str(filename or ""))
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), 2000 + int(m.group(3))
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            pass
    return fallback or date.today().isoformat()


def _set_have(g, have):
    norm = g["norm"]
    g.update(have=have, fill=round(min(have, norm) / norm, 3) if norm else None, gap=max(norm - have, 0))


def recount(doc):
    """Count a store's pieces in store and on the way per display group from its own item rows. This
    equals Titan's "Total SAS + SIT" for every group (checked on the 15 Dec 2026 report)."""
    rows = [r for r in doc.get("rows") or [] if r.get("dg")]
    if not rows:
        return False
    pcs = {}
    for r in rows:
        pcs[r["dg"]] = pcs.get(r["dg"], 0) + r["site"] + r["transit"]
    for g in doc.get("groups") or []:
        _set_have(g, pcs.get(g["dg"], 0))
    return True


def repair(al):
    """A report stored before Titan's total was read holds a design count, or zeros after Titan
    renamed that column: recount it so nobody has to upload it again."""
    if al and not al.get("pieces"):
        for doc in (al.get("stores") or {}).values():
            recount(doc)
        al["pieces"] = True
    return al


def build(sheet_rows):
    """sheet_rows: {name: iterable of row lists}. Returns {stores: {id: {groups}}, skus: {key: [dg, rank, status]}}."""
    by_name = {_key(n): rows for n, rows in sheet_rows.items()}
    stores, skus = {}, {}
    count_col = None

    align = by_name.get("ALIGNMENT")
    if align is not None:
        for idx, r in _with_header(align, ["STORECODE", "DISPLAYGROUP", "DISPLAYNORMS"]):
            sid = STORE_BY_CODE.get(_s(_get(idx, r, "STORECODE")).upper())
            if not sid:
                continue
            merch_col = next((k for k in idx if k.startswith("MERCHA")), None)
            norm = _n(_get(idx, r, "DISPLAYNORMS"))
            count_col = next((k for k in ("TOTALSAS+SIT", "SAS+SITCOUNT") if k in idx), None)
            have = _n(_get(idx, r, count_col)) if count_col else 0
            stores.setdefault(sid, {"groups": []})["groups"].append({
                "dg": _s(_get(idx, r, "DISPLAYGROUP")), "norm": norm,
                "merch": _n(_get(idx, r, merch_col)) if merch_col else 0,
                "have": have, "fill": round(min(have, norm) / norm, 3) if norm else None,
                "gap": max(norm - have, 0),
            })

    buf = by_name.get("BUFFERS")
    if buf is not None:
        for idx, r in _with_header(buf, ["SKU", "DG", "ITEMCATEGORY"]):
            sku = _s(_get(idx, r, "SKU"))
            if not sku:
                continue
            sid = STORE_BY_CODE.get(_s(_get(idx, r, "STOCKLOCATION")).upper())
            if sid:
                age = _get(idx, r, "SHELFAGE")
                stores.setdefault(sid, {"groups": []}).setdefault("rows", []).append({
                    "sku": sku, "site": _n(_get(idx, r, "INVENTORYATSITE")),
                    "transit": _n(_get(idx, r, "INVENTORYATTRANSIT")),
                    "shelf_age": _n(age) if age not in (None, "") else None,
                    "status": _s(_get(idx, r, "PRODUCTSTATUS")), "best_buy": _s(_get(idx, r, "EOSSBESTBUY")),
                    "buffer": _n(_get(idx, r, "BUFFERSIZE")), "dg": _s(_get(idx, r, "DG")),
                })
            k = keys(sku)[0]
            if k not in skus:
                skus[k] = [_s(_get(idx, r, "DG")), _s(_get(idx, r, "ITEMCATEGORY")), _s(_get(idx, r, "PRODUCTSTATUS"))]

    active = by_name.get("ACTIVELINE")
    if active is not None:
        for idx, r in _with_header(active, ["LSKU", "ITEMCATEGORY"]):
            sku = _s(_get(idx, r, "LSKU"))
            if not sku:
                continue
            k = keys(sku)[0]
            cat = _s(_get(idx, r, "ITEMCATEGORY"))
            if k in skus:
                if not skus[k][1]:
                    skus[k][1] = cat
            else:
                skus[k] = ["", cat, ""]
    if not count_col:   # the total has been renamed again: the item rows give the same figure
        for doc in stores.values():
            recount(doc)
    return {"stores": stores, "skus": skus, "pieces": True}


def parse_alignment(data, filename=""):
    try:
        sheets = read_sheets(data)
    except Exception:  # noqa: BLE001
        return {"error": "Couldn't open the file. Upload the alignment report as Nikhil sends it (.xlsb or .xlsx)."}
    if not {"ALIGNMENT", "BUFFERS"} <= {_key(n) for n in sheets}:
        return {"error": "This doesn't look like the merchandise alignment report (it needs the Alignment and Buffers sheets)."}
    out = build(sheets)
    if not out["stores"]:
        return {"error": "None of our stores (WTAMW, WTLMW, FTAMW) are in this report."}
    if not any(g["norm"] for d in out["stores"].values() for g in d["groups"]):
        return {"error": "Couldn't read the display norms: the Alignment sheet's columns have changed. "
                         "Nothing was replaced; the earlier report is still in use."}
    if not any(r["site"] or r["buffer"] for d in out["stores"].values() for r in d.get("rows") or []):
        return {"error": "Couldn't read our stores' stock and buffers: the Buffers sheet's columns have changed. "
                         "Nothing was replaced; the earlier report is still in use."}
    out["date"] = report_date(filename)
    return out


AUTO_GROUP, AUTO_NAME = "TI-AUTO", "TITAN AUTOMATIC"


def automatics(al):
    """A test for Titan's automatics. The proposal gives them the ordinary Titan brand code (TI); only the
    alignment report tells them apart, by display group. A design it doesn't list yet goes by its case
    number, when every listed watch with that case number is an automatic."""
    from .salesdata import family
    skus = (al or {}).get("skus") or {}
    fam = {}
    for k, meta in skus.items():
        if meta and meta[0]:
            fam.setdefault(family(k), set()).add(meta[0])
    fams = {f for f, groups in fam.items() if groups == {AUTO_GROUP}}

    def is_auto(sku, group=None):
        meta = lookup(skus, sku)
        group = (meta[0] if meta else "") or group
        return group == AUTO_GROUP if group else any(family(k) in fams for k in keys(sku))
    return is_auto


def lookup(skus, sku):
    for k in keys(sku):
        if k in skus:
            return skus[k]
    return None
