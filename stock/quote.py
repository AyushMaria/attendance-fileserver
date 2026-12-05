"""Titan's stock proposal (quotation): reading it, and writing it back with Approved Quantity filled.

The portal gives a CSV with one line per design Titan can send:
QuotationNo, QuotationDate, QuotationItemNo, TOCLocation, ..., Material, Brand, QuotationQuantity,
MRP, TotalMRP, MOP, TotalMOP, NetValue, OrginLoc, ApprovedQuantity.
Managers fill ApprovedQuantity for what they want and email the file to Titan's CFA, who bills it.
We keep every cell as text so the file we hand back has exactly Titan's layout."""

import csv
import io
import re

from .parse import sheets

# Store code in TOCLocation -> our store id.
STORE_BY_CODE = {"WTLMW": "nirala", "WTAMW": "mall", "FTAMW": "fastrack"}
NEED = ("QUOTATIONNO", "MATERIAL", "QUOTATIONQUANTITY", "APPROVEDQUANTITY")


def _norm(h):
    return re.sub(r"[^A-Z]", "", str(h or "").upper())


def _text_cell(v):
    """A cell as plain text: whole numbers without '.0', blanks as ''."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if v != v:  # NaN
            return ""
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v).strip()


def _num(s):
    try:
        return float(str(s).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def _grids(data):
    """Every sheet as rows of text cells. CSV is read as text directly, so nothing gets reformatted."""
    if data[:4] == b"PK\x03\x04" or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return [[[_text_cell(c) for c in r] for r in g] for g in sheets(data)]
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return [[[c.strip() for c in r] for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]]


def parse_quote(data):
    """{header, rows, lines, store_code, store, quote_nos, date} or {error}."""
    for grid in _grids(data):
        for hi in range(min(len(grid), 10)):
            head = grid[hi]
            idx = {}
            for i, h in enumerate(head):
                idx.setdefault(_norm(h), i)
            if not all(k in idx for k in NEED):
                continue
            width = len(head)
            rows = [(r + [""] * width)[:width] for r in grid[hi + 1:]]
            rows = [r for r in rows if r[idx["MATERIAL"]]]

            def g(r, k):
                i = idx.get(k)
                return r[i] if i is not None else ""

            lines, codes, nos, dates = [], {}, [], []
            for i, r in enumerate(rows):
                qty = _num(g(r, "QUOTATIONQUANTITY"))
                net = _num(g(r, "NETVALUE"))
                code = g(r, "TOCLOCATION").upper()
                codes[code] = codes.get(code, 0) + 1
                no = g(r, "QUOTATIONNO")
                if no and no not in nos:
                    nos.append(no)
                d = g(r, "QUOTATIONDATE")
                if d:
                    dates.append(d)
                lines.append({
                    "i": i, "sku": g(r, "MATERIAL"), "brand": g(r, "BRAND"), "qty": qty,
                    "approved": _num(g(r, "APPROVEDQUANTITY")), "mrp": _num(g(r, "MRP")),
                    "cost": round(net / qty, 2) if qty else net, "quote_no": no, "item_no": g(r, "QUOTATIONITEMNO"),
                    "origin": g(r, "ORGINLOC") or g(r, "ORIGINLOC"),
                })
            if not lines:
                return {"error": "The proposal has no lines."}
            code = max(codes.items(), key=lambda e: e[1])[0] if codes else ""
            d = sorted(dates)[-1] if dates else ""
            if re.fullmatch(r"\d{8}", d):
                d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
            return {"header": head, "rows": rows, "lines": lines, "store_code": code,
                    "store": STORE_BY_CODE.get(code), "quote_nos": nos, "date": d}
    return {"error": "This doesn't look like a Titan stock proposal (it needs QuotationNo, Material, "
                     "QuotationQuantity and ApprovedQuantity columns)."}


def build_file(header, rows, final, only_chosen=False):
    """Titan's proposal as CSV with ApprovedQuantity set from final ({row index: qty}).
    Lines not chosen keep a blank ApprovedQuantity, or are left out with only_chosen."""
    col = next(i for i, h in enumerate(header) if _norm(h) == "APPROVEDQUANTITY")
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(header)
    for i, r in enumerate(rows):
        q = final.get(i) or final.get(str(i)) or 0
        if only_chosen and not q:
            continue
        r = list(r)
        r[col] = (str(int(q)) if float(q).is_integer() else str(q)) if q else ""
        w.writerow(r)
    return out.getvalue()
