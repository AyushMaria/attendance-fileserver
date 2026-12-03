"""Small helpers that behave like the JavaScript the stock code was written in,
so results match the original site exactly."""

import math
import re

_LEAD_FLOAT = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")


def js_str(v):
    """String(v) for the values that occur here."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "NaN"
        if math.isinf(v):
            return "Infinity" if v > 0 else "-Infinity"
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    return str(v)


def truthy(v):
    """JavaScript truthiness."""
    if v is None or v is False:
        return False
    if isinstance(v, (int, float)):
        return v != 0 and not (isinstance(v, float) and math.isnan(v))
    if isinstance(v, str):
        return v != ""
    return True


def js_number(v):
    """Number(v): '' and null are 0, anything unparseable is NaN."""
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if s == "":
        return 0.0
    try:
        if re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", s):
            return float(s)
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", s):
            return float(int(s, 16))
        if s in ("Infinity", "+Infinity"):
            return math.inf
        if s == "-Infinity":
            return -math.inf
    except ValueError:
        pass
    return math.nan


def parse_float(s):
    """parseFloat(s): the leading number, or NaN."""
    m = _LEAD_FLOAT.match(str(s))
    if not m:
        return math.nan
    try:
        return float(m.group(1))
    except ValueError:
        return math.nan


def tidy(n):
    """A whole number as an int, so it serialises like JavaScript (5, not 5.0)."""
    if isinstance(n, float) and math.isfinite(n) and n.is_integer() and abs(n) < 2 ** 53:
        return int(n)
    return n


def js_round(x):
    """Math.round: halves go up."""
    return math.floor(x + 0.5)
