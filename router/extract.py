"""Rule-based extraction from CSV, email text and PDF quotes.

Every Field carries the verbatim snippet it came from (`source_text`) and where
it was found (`loc`). Parsing the snippet into a number/date is done by
`parsing.py`, never by a model.
"""
from __future__ import annotations

import csv
import datetime as dt
import re
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from .model import OK, MISSING, REVIEW, Field, Job, Quote, FIELD_ORDER
from .parsing import (Ambiguous, CUR, detect_basis, detect_basis_span, find_date, find_lead_time, find_money,
                      norm_currency, parse_amount, parse_quantity)
from .pdftext import pdf_to_text

UNKNOWN_WORDS = re.compile(r"^\s*(tbc|tbd|t\.b\.c\.?|n/?a|-+|—|to be (confirmed|advised|determined)|on request|quote on request)\s*$", re.I)
ZERO_WORDS = re.compile(r"\b(free|waived|included|incl\.?|no (charge|fee)|none|nil)\b", re.I)


def missing(name: str, why: str = "not found in document") -> Field:
    return Field(name=name, status=MISSING, loc=why)


def _ok(name, value, src, loc, ctx="", notes=()):
    return Field(name=name, value=value, status=OK, source_text=src, context=ctx, loc=loc, notes=tuple(notes))


def _review(name, src, loc, note, ctx=""):
    return Field(name=name, status=REVIEW, source_text=src, context=ctx, loc=loc, notes=(note,))


_QUAL = re.compile(r"^\s*(?:per\b|/\s*\w|each\b|a\s+\w|x\s*\d|[,;]?\s*\b(?:if|unless|waived|over|above|standard|express|minimum|min)\b)", re.I)
_PAREN_OK = re.compile(r"^\s*\((?:[^)]*\b)?(?:excl|ex\.?|incl|net|flat|fixed|one[- ]?off|total|vat)\b", re.I)


_OTHER_CLAUSE = re.compile(r"set[- ]?up|plate|ship|freight|carriage|postage|deliver|price|quantity|qty", re.I)


def qualifier_problem(name: str, tail: str) -> str | None:
    """Return a reason if the text right after an amount means it is NOT a plain flat fee/price
    ('12.00 per carton (5 cartons)', '25 standard, 60 express', '90 (waived on reorders)')."""
    if name == "unit_price":
        # basis words are expected here; a *second priced amount* in the same clause is not
        clause = re.split(r"\.(?:\s|$)", tail, maxsplit=1)[0]
        for mo in find_money(clause, require_currency=True):
            if not _OTHER_CLAUSE.search(clause[:mo.start]):
                return f"more than one price on the same line ({clause.strip()[:60]!r})"
        return None
    clause = re.split(r"[.;](?:\s|$)", tail, maxsplit=1)[0]
    if _QUAL.match(clause):
        return f"amount is qualified, not a flat fee ({clause.strip()[:40]!r})"
    if clause.lstrip().startswith("(") and not _PAREN_OK.match(clause):
        return f"amount is followed by a condition ({clause.strip()[:40]!r})"
    for mo in find_money(clause, require_currency=True):
        if not _OTHER_CLAUSE.search(clause[:mo.start]):
            return f"more than one amount ({clause.strip()[:40]!r})"
    return None


# ------------------------------------------------- a price snippet -> Field
def price_field(name: str, snippet: str, loc: str, header_ctx: str = "", assume_per_unit: bool = False,
                require_currency: bool = False, tail: str | None = None) -> tuple[Field, str | None]:
    """Turn a snippet like '€48.50 per 1,000' into a Field (+ detected currency)."""
    monies = find_money(snippet, require_currency=require_currency)
    if not monies:
        return _review(name, snippet, loc, "no amount found", header_ctx), None
    mo = monies[0]
    cur = mo.currency
    try:
        amount = mo.amount()
    except Ambiguous as e:
        return _review(name, snippet, loc, f"ambiguous number ({e})", header_ctx), cur
    except ValueError as e:
        return _review(name, snippet, loc, str(e), header_ctx), cur
    why = qualifier_problem(name, snippet[mo.end:] if tail is None else tail)
    if why:
        return _review(name, snippet, loc, why, header_ctx), cur
    notes = []
    if name == "unit_price":
        div, _ = detect_basis(snippet[mo.end:])
        if div is None:
            div, _ = detect_basis(header_ctx)
        if div is None and assume_per_unit:
            div = 1
        if div is None:
            return _review(name, snippet, loc, "price basis not stated (per unit? per 1,000?)", header_ctx), cur
        if div != 1:
            notes.append(f"price is per {div:,}; divided by {div:,} to get a unit price")
        amount = amount / Decimal(div)
    return _ok(name, amount, snippet.strip(), loc, header_ctx, notes), cur


# ------------------------------------------------ table (CSV + PDF tables)
def classify_header(h: str) -> str | None:
    s = h.lower().strip()
    if not s or "total" in s:
        return None
    if re.search(r"(ship|dispatch|delivery)\s*date|promised|\beta\b|lead\s*time|delivery(?!\s*(cost|charge|fee))|ready by", s):
        return "delivery_date"
    if re.search(r"ship|freight|carriage|postage|delivery\s*(cost|charge|fee)", s):
        return "shipping"
    if re.search(r"unit\s*price|price\s*(per|/|each)|^price|per\s*unit|per\s*1[ ,.]?000", s):
        return "unit_price"
    if re.search(r"set[- ]?up|plate|tooling|one[- ]?time|prepress", s):
        return "setup_fee"
    if re.search(r"currency|ccy", s):
        return "currency"
    if re.search(r"qty|quantity|units|menge|pieces", s):
        return "quantity"
    return None


def split_merged_header(cells: list[str]) -> list[str]:
    """pdftotext sometimes leaves a single space between adjacent header cells
    ('Shipping (EUR) Delivery date'). Split a cell at a word boundary when both
    halves are recognisably *different* known columns."""
    out: list[str] = []

    def split(cell: str):
        words = cell.split(" ")
        for i in range(1, len(words)):
            left, right = " ".join(words[:i]), " ".join(words[i:])
            a, b = classify_header(left), classify_header(right)
            if a and b and a != b and not right.startswith("("):
                out.append(left)
                split(right)
                return
        out.append(cell)

    for c in cells:
        split(c)
    return out


def detect_delimiter(lines: list[str]) -> str:
    sample = "\n".join(lines[:6])
    return max([",", ";", "\t"], key=lambda d: sample.count(d))


def extract_table(job: Job, rows: list[tuple[int, list[str]]], loc_fmt) -> dict[str, Field] | None:
    """rows = [(key, cells)]. Finds a header row and the data row for job.quantity."""
    hdr = None
    for i, (ln, cells) in enumerate(rows):
        cols: dict[int, str] = {}
        for ci, c in enumerate(cells):
            k = classify_header(c)
            if k and k not in cols.values():
                cols[ci] = k
        if "unit_price" in cols.values() and len(cols) >= 3:
            hdr = (i, ln, cells, cols)
            break
    if hdr is None:
        return None
    i, hln, hcells, cols = hdr
    data = [(ln, c) for ln, c in rows[i + 1:] if any(x.strip() for x in c) and len(c) >= len(cols)]
    qcol = next((ci for ci, k in cols.items() if k == "quantity"), None)
    chosen = None
    if qcol is not None and len(data) > 1:
        for ln, c in data:
            try:
                if qcol < len(c) and parse_quantity(c[qcol]) == job.quantity:
                    chosen = (ln, c)
                    break
            except (ValueError, Ambiguous):
                continue
        if chosen is None:
            tiers = ", ".join(c[qcol].strip() for _, c in data if qcol < len(c))
            out = {n: missing(n, f"{loc_fmt(hln)}: no row for quantity {job.quantity:,}") for n in FIELD_ORDER}
            out["quantity"] = _review("quantity", tiers, loc_fmt(data[0][0]),
                                      f"no price tier for {job.quantity:,} (quote lists: {tiers})")
            return out
    elif data:
        chosen = data[0]
    if chosen is None:
        return {n: missing(n, "header found but no data row") for n in FIELD_ORDER}
    ln, cells = chosen
    out: dict[str, Field] = {n: missing(n, f"{loc_fmt(hln)}: no '{n}' column") for n in FIELD_ORDER}
    for ci, name in cols.items():
        cell = cells[ci].strip() if ci < len(cells) else ""
        header = hcells[ci].strip()
        loc = f"{loc_fmt(ln)}, column '{header}'"
        if name == "currency":
            c = norm_currency(cell)
            out[name] = _ok(name, c, cell, loc) if c else (missing(name, loc) if not cell else _review(name, cell, loc, "unknown currency"))
            continue
        if name == "quantity":
            try:
                out[name] = _ok(name, parse_quantity(cell), cell, loc)
            except (ValueError, Ambiguous) as e:
                out[name] = _review(name, cell, loc, f"unreadable quantity ({e})") if cell else missing(name, loc)
            continue
        if name == "delivery_date":
            out[name] = date_field(job, cell, loc, header)
            continue
        if not cell:
            out[name] = missing(name, loc)
            continue
        if UNKNOWN_WORDS.match(cell):
            out[name] = Field(name=name, status=MISSING, source_text=cell, context=header, loc=loc,
                              notes=("stated as unknown/to be confirmed",))
            continue
        if name != "unit_price" and ZERO_WORDS.search(cell) and not find_money(cell):
            out[name] = _ok(name, Decimal(0), cell, loc, header, (f"stated as {cell!r} -> 0",))
            continue
        per_unit = name == "unit_price" and bool(re.search(r"unit|each", header, re.I))
        fld, cur = price_field(name, cell, loc, header_ctx=header, assume_per_unit=per_unit)
        out[name] = fld
        if name == "unit_price" and out["currency"].status == MISSING:
            if cur:
                out["currency"] = _ok("currency", cur, cell, loc)
            else:
                hm = re.search(rf"\(({CUR})\)|\b({CUR})\b", header)
                if hm:
                    out["currency"] = _ok("currency", norm_currency(hm.group(1) or hm.group(2)), hm.group(0),
                                          f"{loc_fmt(hln)}, header '{header}'")
    return out


def date_field(job: Job, text: str, loc: str, ctx: str = "") -> Field:
    text = text.strip()
    if not text:
        return missing("delivery_date", loc)
    try:
        r = find_date(text)
        if r:
            d, span = r
            return _ok("delivery_date", d, text[span[0]:span[1]], loc, ctx)
        r2 = find_lead_time(text, job.order_date)
        if r2:
            d, span, note = r2
            return _ok("delivery_date", d, text[span[0]:span[1]], loc, ctx, (note,))
    except Ambiguous as e:
        return _review("delivery_date", text, loc, f"ambiguous date ({e})", ctx)
    except ValueError as e:
        return _review("delivery_date", text, loc, str(e), ctx)
    return _review("delivery_date", text, loc, "no date or lead time recognised", ctx)


# ----------------------------------------------- free text (email + PDF prose)
_LABELS = {
    "unit_price": r"unit\s*price|price\s*per\s*(?:piece|unit|card|item|1[ ,.]?000|thousand)|price\s*/\s*unit|rate|price",
    "setup_fee": r"set[- ]?up(?:\s*(?:fee|cost|charge)s?)?|plate(?:s)?\s*(?:fee|charge|cost)|one[- ]?time\s*(?:fee|charge|cost)|tooling(?:\s*(?:fee|cost|charge))?",
    "shipping": r"shipping|freight|carriage|postage|delivery\s*(?:cost|charge|fee)s?",
}
_WORDS = {"setup_fee": r"set[- ]?up|plate",
          "shipping": r"shipping|freight|delivery\s*(?:cost|charge|fee)|postage|carriage"}
_DELIV_KW = re.compile(r"(deliver(?:y|ed|ies)?(?:\s*(?:date|by|time|on))?|ready\s*by|promised(?:\s*date)?|lead[- ]?time|turnaround|production\s*time|arriv\w+|ship(?:ped|ping)?\s*date|dispatch\w*|in\s+your\s+hands)", re.I)
_QTY_RX = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(?:x\s*)?(?:pcs?|pieces?|units?|cards?|copies|prints|business\s*cards)\b", re.I)
_QTY_LABEL = re.compile(r"(?:quantity|qty|order\s*quantity)\s*[:=]?\s*(\d[\d.,]*)", re.I)


def _plain_lines(raw_lines: list[str]) -> list[tuple[int, str]]:
    """Drop quoted replies ('> ...') and everything after an 'Original Message' / 'On ... wrote:' marker."""
    out = []
    for i, ln in enumerate(raw_lines, 1):
        if re.match(r"\s*(-{2,}\s*(original|forwarded) message|on .{5,80} wrote:)", ln, re.I):
            break
        if ln.lstrip().startswith(">"):
            continue
        out.append((i, ln))
    return out


def extract_text(job: Job, lines: list[tuple[int, str]], loc_fmt) -> dict[str, Field]:
    out = {n: missing(n) for n in FIELD_ORDER}
    currencies: list[tuple[str, str, str]] = []  # (code, snippet, loc)

    def label_search(name):
        rx = re.compile(rf"(?P<label>\b(?:{_LABELS[name]})\b)(?P<mid>(?:\s*\([^)\n]{{0,30}}\))?)(?:\s*[:=–—]+|\s+-)\s*(?P<rest>.+)", re.I)
        for ln, text in lines:
            m = rx.search(text)
            if m and not re.search(r"\btotal\b", m.group("label") + m.group("mid"), re.I):
                return ln, text, m
        return None

    # --- unit price: labelled line first, else "... €0.046 each" sentence form
    hit = label_search("unit_price")
    if hit:
        ln, text, m = hit
        snippet = text[m.start("label"):].strip()
        fld, cur = price_field("unit_price", snippet, loc_fmt(ln))
        out["unit_price"] = fld
        if cur:
            currencies.append((cur, snippet, loc_fmt(ln)))
    else:
        cands = []  # every "<money with currency> each / per ..." mention
        for ln, text in lines:
            for mo in find_money(text, require_currency=True):
                div, _, bend = detect_basis_span(text[mo.end:mo.end + 40])
                if div is not None:
                    snippet = text[mo.start:mo.end + bend].strip()
                    fld, cur = price_field("unit_price", snippet, loc_fmt(ln), require_currency=True)
                    cands.append((fld, cur, snippet, loc_fmt(ln)))
        distinct = {c[0].value for c in cands if c[0].status == OK}
        if len(distinct) > 1:
            # e.g. "our earlier offer of EUR 0.039 each (now withdrawn) ... the revised price is EUR 0.045 each"
            shown = "; ".join(f"{c[2]!r} ({c[3]})" for c in cands)
            out["unit_price"] = _review("unit_price", cands[0][2], cands[0][3],
                                        f"{len(distinct)} different unit prices in one document: {shown}")
        elif cands:
            fld, cur, snippet, loc = cands[0]
            out["unit_price"] = fld
            if cur:
                currencies.append((cur, snippet, loc))

    # --- setup + shipping
    for name in ("setup_fee", "shipping"):
        words = _WORDS[name]
        found = False
        for ln, text in lines:
            neg = re.search(rf"\bno\s+(?:{words})\s*(?:fee|cost|charge)?s?\b|\b(?:{words})(?:\s*(?:fee|cost|charge)s?)?\s*(?:is|are|:)?\s*(?:free|waived|included|nil)\b|\bfree\s+(?:{words})", text, re.I)
            if neg:
                out[name] = _ok(name, Decimal(0), neg.group(0).strip(), loc_fmt(ln), notes=(f"stated as {neg.group(0).strip()!r} -> 0",))
                found = True
                break
            unk = re.search(rf"\b(?:{words})\b[^.\n]{{0,40}}?\b(to be (?:confirmed|advised|determined)|tbc|tbd|on request|quoted separately|depends on|will be advised)\b", text, re.I)
            if unk:
                out[name] = Field(name=name, status=MISSING, source_text=unk.group(0).strip(), loc=loc_fmt(ln),
                                  notes=("stated as unknown/to be confirmed",))
                found = True
                break
        if found:
            continue
        hit = label_search(name)
        if hit:
            ln, text, m = hit
            snippet = text[m.start("label"):].strip()
            if find_money(m.group("rest")):
                fld, cur = price_field(name, m.group("rest"), loc_fmt(ln))
                if fld.status == OK:
                    fld = replace(fld, source_text=snippet if len(snippet) < 140 else m.group("rest").strip())
                out[name] = fld
                if cur:
                    currencies.append((cur, snippet, loc_fmt(ln)))
            else:
                out[name] = _review(name, snippet, loc_fmt(ln), "no amount found after label")
        else:
            kw = re.compile(rf"\b(?:{words})\b(?:\s*(?:fee|cost|charge)s?)?\s*(?:is|of|will be|would be|at|:)?\s*({CUR}\s?\d[\d.,]*|\d[\d.,]*\s?{CUR})", re.I)
            for ln, text in lines:
                m = kw.search(text)
                if m:
                    fld, cur = price_field(name, m.group(1), loc_fmt(ln), tail=text[m.end():m.end() + 60])
                    fld = replace(fld, source_text=(m.group(0).strip() if fld.status == OK else text[m.start():m.end() + 40].strip()))
                    out[name] = fld
                    if cur:
                        currencies.append((cur, m.group(0).strip(), loc_fmt(ln)))
                    break

    # --- quantity
    for ln, text in lines:
        cand = None
        m = _QTY_LABEL.search(text)
        if m:
            cand = m
        else:
            for m2 in _QTY_RX.finditer(text):
                if not re.search(r"(per|/|every)\s*$", text[:m2.start()], re.I):
                    cand = m2
                    break
        if cand:
            try:
                out["quantity"] = _ok("quantity", parse_quantity(cand.group(1)), cand.group(0).strip(), loc_fmt(ln))
            except (ValueError, Ambiguous) as e:
                out["quantity"] = _review("quantity", cand.group(0), loc_fmt(ln), str(e))
            break

    # --- delivery date: first line with a delivery keyword followed by a date or lead time
    for ln, text in lines:
        km = _DELIV_KW.search(text)
        if not km:
            continue
        rest = text[km.start():]
        try:
            r = find_date(rest)
            if r:
                out["delivery_date"] = _ok("delivery_date", r[0], rest[:r[1][1]].strip(), loc_fmt(ln))
                break
            r2 = find_lead_time(rest, job.order_date)
            if r2:
                out["delivery_date"] = _ok("delivery_date", r2[0], rest[:r2[1][1]].strip(), loc_fmt(ln), notes=(r2[2],))
                break
        except Ambiguous as e:
            out["delivery_date"] = _review("delivery_date", rest.strip(), loc_fmt(ln), f"ambiguous ({e})")
            break
        except ValueError as e:
            out["delivery_date"] = _review("delivery_date", rest.strip(), loc_fmt(ln), str(e))
            break

    # --- currency: from the priced fields; conflicting codes -> review
    if currencies:
        codes = sorted({c for c, _, _ in currencies})
        c0, s0, l0 = currencies[0]
        m = re.search(CUR, s0)
        src = m.group(0) if m else s0[:80]
        if len(codes) == 1:
            out["currency"] = _ok("currency", c0, src, l0)
        else:
            out["currency"] = _review("currency", src, l0, f"mixed currencies in one quote: {', '.join(codes)}")
    else:
        full = "\n".join(t for _, t in lines)
        m = re.search(rf"(?:all\s+)?(?:prices|amounts|figures)\s+(?:are\s+)?(?:quoted\s+)?in\s+({CUR})\b", full, re.I)
        if m:
            ln = next(l for l, t in lines if m.group(0) in t)
            out["currency"] = _ok("currency", norm_currency(m.group(1)), m.group(0), loc_fmt(ln))
        else:
            for ln, text in lines:
                mo = next(iter(find_money(text, require_currency=True)), None)
                if mo:
                    out["currency"] = _ok("currency", mo.currency, mo.text.strip(), loc_fmt(ln))
                    break
    return out


# ------------------------------------------------------------ entry points
def extract_csv(job: Job, text: str) -> dict[str, Field]:
    lines = text.splitlines()
    delim = detect_delimiter(lines)
    rows = [(i, next(csv.reader([ln], delimiter=delim))) for i, ln in enumerate(lines, 1) if ln.strip()]
    res = extract_table(job, rows, lambda n: f"line {n}")
    return res if res is not None else {n: missing(n, "no recognisable header row") for n in FIELD_ORDER}


def extract_email(job: Job, text: str) -> dict[str, Field]:
    lines = text.splitlines()
    start = next((i + 1 for i, ln in enumerate(lines) if not ln.strip()), 0)  # skip RFC822-style headers
    plain = [(i, l) for i, l in _plain_lines(lines) if i > start]
    return extract_text(job, plain, lambda n: f"line {n}")


def extract_pdf_text(job: Job, text: str) -> dict[str, Field]:
    flat = []
    for p, ptxt in enumerate(text.split("\f"), 1):
        for i, ln in enumerate(ptxt.splitlines(), 1):
            if ln.strip():
                flat.append((p, i, ln))
    where = lambda k: f"page {flat[k][0]}, line {flat[k][1]}"
    table_rows = [(k, split_merged_header(re.split(r"\s{2,}", ln.strip()))) for k, (_, _, ln) in enumerate(flat)]
    res = extract_table(job, table_rows, where)
    if res is not None and res["unit_price"].status != MISSING:
        return res
    return extract_text(job, [(k, ln.strip()) for k, (_, _, ln) in enumerate(flat)], where)


def extract_quote(job: Job, supplier_id: str, supplier_name: str, path: Path) -> Quote:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        raw = path.read_text(encoding="utf-8")
        fields, fmt = extract_csv(job, raw), "csv"
    elif suffix in (".txt", ".eml"):
        raw = path.read_text(encoding="utf-8")
        fields, fmt = extract_email(job, raw), "email"
    elif suffix == ".pdf":
        raw = pdf_to_text(str(path))
        fields, fmt = extract_pdf_text(job, raw), "pdf"
    else:
        raise ValueError(f"unsupported quote format: {path}")
    return Quote(supplier_id, supplier_name, fmt, str(path), raw, fields)
