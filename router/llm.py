"""Optional LLM assist for extraction. OFF by default.

The model is only allowed to *locate* text. For every field the rules could not
read (status missing/review) it must return a verbatim quote from the document.
We then
  1. check the quote really occurs in the source (whitespace-normalised), and
  2. parse the number/date out of that quote with the same deterministic parsers.
So the model can never introduce a value that is not literally in the document,
and it never does arithmetic or eligibility (see decide.py).

Enable with ROUTER_LLM=1 and ANTHROPIC_API_KEY. Model: ROUTER_LLM_MODEL
(default claude-haiku-5-5). Results in this repo's EVAL.md are produced with
the LLM OFF; this path is covered by unit tests with a fake client only.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import replace

from .extract import date_field, price_field, _ok, _review
from .model import FIELD_ORDER, OK, Field, Job, Quote
from .parsing import CUR, norm_currency, parse_quantity

PROMPT = """You are helping a print buyer read a supplier quote. Job: {qty} units, currency {cur}.
For each field listed under FIELDS, copy the shortest verbatim snippet from the DOCUMENT that states it
(include the amount AND any 'per 1,000' / 'each' basis, currency symbol, or date words). If the document
does not state it, or states it ambiguously, use null. Never compute, convert or guess.
FIELDS: {fields}
Reply with JSON only: {{"<field>": "<verbatim snippet or null>", ...}}

DOCUMENT:
{doc}
"""


def enabled() -> bool:
    return os.environ.get("ROUTER_LLM") == "1" and bool(os.environ.get("ANTHROPIC_API_KEY"))


def anthropic_call(prompt: str) -> str:  # pragma: no cover - needs network + key
    body = json.dumps({"model": os.environ.get("ROUTER_LLM_MODEL", "claude-haiku-5-5"), "max_tokens": 600,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["content"][0]["text"]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def fill_gaps(job: Job, quote: Quote, call=anthropic_call) -> Quote:
    gaps = [n for n in FIELD_ORDER if quote.fields[n].status != OK]
    if not gaps:
        return quote
    reply = call(PROMPT.format(qty=job.quantity, cur=job.currency, fields=", ".join(gaps), doc=quote.raw_text))
    try:
        found = json.loads(reply[reply.index("{"): reply.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        return quote
    fields = dict(quote.fields)
    doc_norm = _norm(quote.raw_text)
    for name in gaps:
        snip = found.get(name)
        if not isinstance(snip, str) or not snip.strip():
            continue
        if _norm(snip) not in doc_norm:
            fields[name] = fields[name].with_note(f"LLM suggested {snip!r} but it does not occur in the document; ignored")
            continue
        loc = "LLM-located"
        if name in ("unit_price", "setup_fee", "shipping"):
            fld, _ = price_field(name, snip, loc)
        elif name == "delivery_date":
            fld = date_field(job, snip, loc)
        elif name == "quantity":
            m = re.search(r"\d[\d.,]*", snip)
            try:
                fld = _ok(name, parse_quantity(m.group(0)), snip, loc) if m else _review(name, snip, loc, "no number")
            except ValueError as e:
                fld = _review(name, snip, loc, str(e))
        else:  # currency
            m = re.search(CUR, snip)
            c = norm_currency(m.group(0)) if m else None
            fld = _ok(name, c, snip, loc) if c else _review(name, snip, loc, "no currency in snippet")
        fields[name] = replace(fld, method="llm", notes=fld.notes + ("located by LLM, value parsed by rules",))
    return replace(quote, fields=fields)
