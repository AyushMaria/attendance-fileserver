"""Reads a Titan portal report (closing stock, buffer, or CRO-wise sales) into
compact rows, on the server, for the Gmail import. The upload page does the
same in the browser with static/stock/parse.js; this is a port of it.

Customer names and phone numbers are never read."""

import csv
import io
import math
import re
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser

from .jsnum import js_round, js_str, parse_float

EXCEL_EPOCH = datetime(1899, 12, 30)


def clean(v):
    return "" if v is None else js_str(v).strip()


def num(v):
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        n = float(v)
    else:
        n = parse_float(js_str(v).replace(",", ""))
    return n if math.isfinite(n) else 0


def ymd(v):
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if v > 19000000:
            s = str(js_round(v))
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        ms = js_round((v - 25569) * 86400000)
        return (datetime(1970, 1, 1) + timedelta(milliseconds=ms)).strftime("%Y-%m-%d")
    s = clean(v)
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    m = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2).zfill(2)}-{m.group(1).zfill(2)}"
    return s[:10]


def _cell(v):
    """A cell as SheetJS gives it with raw values: dates become Excel serial numbers."""
    if isinstance(v, datetime):
        d = v - EXCEL_EPOCH
        return d.days + d.seconds / 86400 + d.microseconds / 86400e6
    if isinstance(v, date):
        return float((v - EXCEL_EPOCH.date()).days)
    if isinstance(v, time):
        return (v.hour * 3600 + v.minute * 60 + v.second) / 86400
    if isinstance(v, str) and v == "":
        return None
    return v


def _blank(row):
    return all(c is None or c == "" for c in row)


# ---- reading the file into sheets of rows -----------------------------------

class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self._row, self._cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()) or None)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.tables[-1].append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _text(data):
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            t = data.decode(enc)
            if enc != "utf-16" or t.count("\x00") == 0:
                return t
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", "replace")


def _maybe_number(s):
    """CSV and HTML cells are text; numbers come through as numbers, like SheetJS."""
    if s is None:
        return None
    t = s.strip()
    if re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", t) and not re.fullmatch(r"0\d+", t):
        return float(t)
    return s


def sheets(data):
    """Every sheet in the file as a list of rows (lists of cells), blank rows dropped."""
    out = []
    if data[:4] == b"PK\x03\x04":
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        for ws in wb.worksheets:
            rows = [[_cell(c) for c in row] for row in ws.iter_rows(values_only=True)]
            out.append([r for r in rows if not _blank(r)])
        wb.close()
        return out
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        import xlrd
        book = xlrd.open_workbook(file_contents=data)
        for sh in book.sheets():
            rows = []
            for i in range(sh.nrows):
                row = []
                for c in sh.row(i):
                    if c.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        row.append(None)
                    elif c.ctype == xlrd.XL_CELL_BOOLEAN:
                        row.append(bool(c.value))
                    elif c.ctype == xlrd.XL_CELL_ERROR:
                        row.append(None)
                    else:
                        row.append(_cell(c.value))
                rows.append(row)
            out.append([r for r in rows if not _blank(r)])
        return out
    text = _text(data)
    if re.search(r"<table", text, re.I):
        p = _Tables()
        p.feed(text)
        for t in p.tables:
            out.append([[_maybe_number(c) for c in r] for r in t if not _blank(r)])
        return out
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    rows = [[_maybe_number(c) if c != "" else None for c in r] for r in csv.reader(io.StringIO(text), dialect)]
    out.append([r for r in rows if r and not _blank(r)])
    return out


# ---- recognising and reading the report --------------------------------------

def detect(head):
    h = {x.upper() for x in head}
    if "SHELF AGE" in h and "INVENTORY AT SITE" in h and "SKU" in h:
        return "buffer"
    if "CRO NAME" in h and "INVDATE" in h and "ITEMNUMBER" in h:
        return "sales"
    if "ITEMNUMBER" in h and "QTY" in h and ("TOTALUCP" in h or "UCP" in h) and "INVDATE" not in h:
        return "stock"
    return None


def _sheet_rows(data):
    # Use the first sheet whose header row we recognise.
    for grid in sheets(data):
        for i in range(min(len(grid), 15)):
            head = [clean(c) for c in (grid[i] or [])]
            kind = detect(head)
            if kind:
                return kind, head, grid[i + 1:]
    return None


def parse(data):
    s = _sheet_rows(data)
    if not s:
        return {"error": "This doesn't look like a closing stock, buffer or CRO-wise sales report from the Titan portal."}
    kind, head, body = s
    idx = {}
    for i, k in enumerate(head):
        u = k.upper()
        if u not in idx:
            idx[u] = i

    def g(r, k):
        i = idx.get(k)
        return r[i] if i is not None and i < len(r) else None

    rows, codes, report_date = [], {}, ""

    def count(code):
        if code:
            codes[code] = codes.get(code, 0) + 1

    if kind == "stock":
        for r in body:
            sku = clean(g(r, "ITEMNUMBER"))
            if not sku:
                continue
            qty, ucp = num(g(r, "QTY")), num(g(r, "UCP"))
            total = num(g(r, "TOTALUCP")) if "TOTALUCP" in idx else qty * ucp
            count(clean(g(r, "STORE CODE")).upper())
            if not report_date:
                report_date = ymd(g(r, "DATE"))
            rows.append({"sku": sku, "desc": clean(g(r, "ITEMDESCRIPTION"))[:80], "brand": clean(g(r, "BRAND")),
                         "qty": qty, "ucp": ucp, "value": total})
    elif kind == "buffer":
        for r in body:
            sku = clean(g(r, "SKU"))
            if not sku:
                continue
            count(clean(g(r, "STOCK LOCATION")).upper())
            age = g(r, "SHELF AGE")
            # Rows with no stock and nothing coming are only needed for their status (transfer check).
            rows.append({"sku": sku, "site": num(g(r, "INVENTORY AT SITE")), "transit": num(g(r, "INVENTORY AT TRANSIT")),
                         "shelf_age": None if age is None or age == "" else num(age),
                         "status": clean(g(r, "PRODUCT STATUS")), "best_buy": clean(g(r, "EOSS-BEST BUY")) or "NORMAL",
                         "pmr": clean(g(r, "PMR STATUS")), "sale_rate": num(g(r, "SALE RATE")),
                         # For re-order suggestions: Titan's target stock, whether Titan still replenishes it, and what it is.
                         "buffer": num(g(r, "BUFFER SIZE")), "validity": clean(g(r, "VALIDITY_STATE")),
                         "desc": clean(g(r, "SKU DESCRIPTION"))[:80], "brand": clean(g(r, "BRAND")),
                         "band": clean(g(r, "PRICE BAND")), "replen": num(g(r, "REPLENISHMENT TIME"))})
    else:
        for r in body:
            sku = clean(g(r, "ITEMNUMBER"))
            if not sku:
                continue
            count(clean(g(r, "STORE CODE")).upper())
            rows.append({"sku": sku, "date": ymd(g(r, "INVDATE")), "type": clean(g(r, "TRANS_TYPE")) or "INV",
                         "brand": clean(g(r, "BRANDNAME")) or clean(g(r, "BRAND")), "brand_code": clean(g(r, "BRAND")),
                         "cro": clean(g(r, "CRO NAME")), "qty": num(g(r, "QTY")), "mrp": num(g(r, "UCP")),
                         "net": num(g(r, "NETAMOUNT"))})
        ds = sorted(x["date"] for x in rows if x["date"])
        report_date = f"{ds[0]} to {ds[-1]}" if ds else ""
    store_code = sorted(codes.items(), key=lambda e: -e[1])[0][0] if codes else ""
    return {"kind": kind, "storeCode": store_code, "reportDate": report_date, "rows": rows}
