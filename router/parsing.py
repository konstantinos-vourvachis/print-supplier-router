"""Deterministic parsers for amounts, price bases, currencies and dates.

Nothing here calls an LLM. Anything we cannot read without guessing raises
`Ambiguous` or `ValueError`; callers turn that into a field marked `review`.
"""
from __future__ import annotations

import re
import datetime as dt
from decimal import Decimal

CURRENCY_CODES = ("EUR", "USD", "GBP", "CHF", "SEK", "DKK", "NOK", "PLN", "CAD", "AUD", "JPY")
CURRENCY_SYMBOLS = {"€": "EUR", "$": "USD", "£": "GBP"}
CUR = r"(?:" + "|".join(CURRENCY_CODES) + r"|€|\$|£)"


class Ambiguous(ValueError):
    """The text has more than one reasonable reading; a human must pick."""


def norm_currency(tok: str | None) -> str | None:
    if not tok:
        return None
    tok = tok.strip()
    return CURRENCY_SYMBOLS.get(tok) or (tok.upper() if tok.upper() in CURRENCY_CODES else None)


# ---------------------------------------------------------------- amounts
def parse_amount(s: str) -> Decimal:
    """Parse '1,250.00', '1.250,00', '0,045', '35', '48.50'.

    Convention (documented in README): comma followed by exactly 3 digits is a
    thousands separator unless the integer part is 0 ('1,250' -> 1250, '0,045'
    -> 0.045). A *dot* followed by exactly 3 digits after a non-zero integer
    ('1.250') is ambiguous (1250 vs 1.25) and raises Ambiguous.
    """
    s = s.strip().rstrip(".,")
    if not re.fullmatch(r"\d[\d.,]*", s):
        raise ValueError(f"not a number: {s!r}")
    has_c, has_d = "," in s, "." in s
    if has_c and has_d:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        ip, _, fp = s.rpartition(dec)
        groups = ip.split(thou)
        if dec in ip or not fp.isdigit() or not all(len(g) == 3 for g in groups[1:]) or not (1 <= len(groups[0]) <= 3):
            raise ValueError(f"malformed number: {s!r}")
        return Decimal("".join(groups) + "." + fp)
    sep = "," if has_c else "." if has_d else None
    if sep is None:
        return Decimal(s)
    parts = s.split(sep)
    if len(parts) > 2:
        if all(len(p) == 3 for p in parts[1:]) and 1 <= len(parts[0]) <= 3:
            return Decimal("".join(parts))
        raise ValueError(f"malformed number: {s!r}")
    ip, fp = parts
    if len(fp) == 3 and ip not in ("0", ""):
        if sep == ",":
            return Decimal(ip + fp)
        raise Ambiguous(f"'{s}' could be {ip + fp} or {ip}.{fp}")
    return Decimal(f"{ip or '0'}.{fp}")


def parse_quantity(s: str) -> int:
    """Quantities are whole numbers, so '5.000' / '5,000' / '5 000' all mean 5000
    (unlike prices, where '1.250' is ambiguous)."""
    s = s.strip().rstrip(".,").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", s):
        return int(re.sub(r"[.,]", "", s))
    if re.fullmatch(r"\d+", s):
        return int(s)
    raise ValueError(f"not a whole-number quantity: {s!r}")


MONEY_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:(?P<pre>{CUR})\s?)?(?P<num>\d[\d.,]*)(?:\s?(?P<post>{CUR})(?![A-Za-z]))?",
)


class Money:
    def __init__(self, m: re.Match):
        self.start, self.end = m.span()
        self.text = m.group(0)
        self.num = m.group("num")
        self.currency = norm_currency(m.group("pre") or m.group("post"))

    def amount(self) -> Decimal:
        return parse_amount(self.num)


def find_money(text: str, require_currency: bool = False) -> list[Money]:
    out = []
    for m in MONEY_RE.finditer(text):
        mo = Money(m)
        if require_currency and not mo.currency:
            continue
        out.append(mo)
    return out


# ------------------------------------------------------------ price basis
_BASIS = [
    (re.compile(r"(?:per|/|for\s+every)\s*(?:1[ ,.]?000|thousand|1\s?k|M|mille)(?![0-9A-Za-z])", re.I), 1000),
    (re.compile(r"(?:per|/)\s*100(?![0-9,.])", re.I), 100),
    (re.compile(r"(?<![A-Za-z])(?:each|ea\.?)(?![A-Za-z])|(?:per|/)\s*(?:piece|pc|pcs|unit|card|item|copy|print)s?(?![A-Za-z])", re.I), 1),
]


def detect_basis_span(text: str) -> tuple[int | None, int, int]:
    """(divisor, start, end) of the first price-basis phrase; divisor 1000 = 'per 1,000'."""
    for rx, div in _BASIS:
        m = rx.search(text)
        if m:
            # bare 'M' only counts when upper-case
            if div == 1000 and re.fullmatch(r"(?:per|/)\s*m", m.group(0), re.I) and not re.search(r"(?:per|/)\s*M", m.group(0)):
                continue
            return div, m.start(), m.end()
    return None, 0, 0


def detect_basis(text: str) -> tuple[int | None, str]:
    div, a, b = detect_basis_span(text)
    return div, text[a:b]


# ------------------------------------------------------------------ dates
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MONTH_RX = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"

_DATE_PATTERNS = [
    ("iso", re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")),
    ("dmy_text", re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_RX})\.?,?\s+(\d{{4}})", re.I)),
    ("mdy_text", re.compile(rf"({_MONTH_RX})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})", re.I)),
    ("dot", re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")),
    ("slash", re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)")),
]
_NO_YEAR = re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH_RX}\b(?!\.?,?\s+\d{{4}})|{_MONTH_RX}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?!,?\s+\d{{4}})", re.I)


def _mk(y: int, m: int, d: int) -> dt.date:
    try:
        return dt.date(y, m, d)
    except ValueError as e:
        raise ValueError(f"invalid date {y}-{m}-{d}") from e


def find_date(text: str) -> tuple[dt.date, tuple[int, int]] | None:
    """Find the first explicit date. Raises Ambiguous for 03/02/2027-style dates
    and ValueError for a date with no year. Returns None when no date-like text."""
    best = None
    for kind, rx in _DATE_PATTERNS:
        m = rx.search(text)
        if m and (best is None or m.start() < best[1].start()):
            best = (kind, m)
    if best is None:
        if _NO_YEAR.search(text):
            raise ValueError("date has no year")
        return None
    kind, m = best
    g = m.groups()
    span = m.span()
    if kind == "iso":
        return _mk(int(g[0]), int(g[1]), int(g[2])), span
    if kind == "dmy_text":
        return _mk(int(g[2]), _MONTHS[g[1][:3].lower()], int(g[0])), span
    if kind == "mdy_text":
        return _mk(int(g[2]), _MONTHS[g[0][:3].lower()], int(g[1])), span
    if kind == "dot":
        return _mk(int(g[2]), int(g[1]), int(g[0])), span
    a, b, y = int(g[0]), int(g[1]), int(g[2])  # slash
    if a > 12:
        return _mk(y, b, a), span
    if b > 12:
        return _mk(y, a, b), span
    if a == b:
        return _mk(y, a, b), span
    raise Ambiguous(f"'{m.group(0)}' is day/month or month/day: {y}-{b:02d}-{a:02d} or {y}-{a:02d}-{b:02d}")


_LEAD = re.compile(
    r"(?<![\d.,/-])(?P<n>\d{1,3})(?:\s*(?:-|to|–)\s*(?P<n2>\d{1,3}))?\s*(?P<unit>(?:working|business|work|calendar)\s+)?(?P<u>days?|weeks?)\b"
    r"(?P<tail>[^.;\n]*)", re.I)


def add_working_days(start: dt.date, n: int) -> dt.date:
    d = start
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def find_lead_time(text: str, order_date: dt.date):
    """'10 working days from order confirmation' -> (date, span, note).
    Raises Ambiguous when the unit or the start of the clock is unclear."""
    m = _LEAD.search(text)
    if not m:
        return None
    n = int(m.group("n2") or m.group("n"))
    qual = (m.group("unit") or "").strip().lower()
    weeks = m.group("u").lower().startswith("week")
    tail = m.group("tail").lower()
    if re.search(r"artwork|proof|file|design|approval of|sign[- ]?off", tail):
        raise Ambiguous("lead time starts at artwork/proof approval, which has no date in the quote")
    if not qual and not weeks:
        raise Ambiguous("lead time unit unclear: working days or calendar days?")
    note = f"lead time counted from order date {order_date.isoformat()}; weekends skipped, public holidays ignored"
    if weeks:
        d = order_date + dt.timedelta(days=7 * n)
        note = f"{n} week(s) counted from order date {order_date.isoformat()}"
    elif qual in ("calendar",):
        d = order_date + dt.timedelta(days=n)
        note = f"{n} calendar days counted from order date {order_date.isoformat()}"
    else:
        d = add_working_days(order_date, n)
    if m.group("n2"):
        note += f"; range given, upper bound {n} used"
    start, end = m.span()
    # trim trailing tail to the clause that describes the clock start
    tail_txt = re.split(r"[,(]", m.group("tail"), maxsplit=1)[0]
    end = m.end("u") + len(tail_txt.rstrip())
    return d, (start, end), note
