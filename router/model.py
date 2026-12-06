from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

FIELD_ORDER = ["unit_price", "setup_fee", "shipping", "currency", "quantity", "delivery_date"]
FIELD_LABELS = {
    "unit_price": "Unit price",
    "setup_fee": "Setup fee",
    "shipping": "Shipping",
    "currency": "Currency",
    "quantity": "Quantity",
    "delivery_date": "Promised delivery",
}
OK, MISSING, REVIEW = "ok", "missing", "review"


@dataclass(frozen=True)
class Job:
    id: str
    title: str
    description: str
    product: str
    quantity: int
    currency: str
    order_date: dt.date
    deadline: dt.date


@dataclass(frozen=True)
class Field:
    """One extracted value plus the evidence it came from.

    status: ok      -> `value` is usable
            missing -> the quote does not state it; value stays None (never 0)
            review  -> the quote states something we will not interpret silently
    """
    name: str
    value: Any = None
    status: str = MISSING
    source_text: str = ""     # verbatim snippet from the source document
    context: str = ""         # e.g. the CSV header that gave the price basis
    loc: str = ""             # where in the document
    method: str = "rules"     # rules | llm | buyer
    notes: tuple[str, ...] = ()
    original: "Field | None" = None   # set when the buyer overrode this value

    def with_note(self, note: str) -> "Field":
        return replace(self, notes=self.notes + (note,))


def fmt_value(name: str, v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, Decimal):
        s = format(v.normalize(), "f")
        if name in ("setup_fee", "shipping") and "." not in s:
            s += ".00"
        elif name in ("setup_fee", "shipping") and len(s.split(".")[1]) < 2:
            s += "0"
        return s
    return str(v)


def field_json(f: Field) -> dict:
    return {
        "name": f.name, "label": FIELD_LABELS[f.name], "value": fmt_value(f.name, f.value),
        "status": f.status, "source_text": f.source_text, "context": f.context, "loc": f.loc,
        "method": f.method, "notes": list(f.notes),
        "original": field_json(f.original) if f.original else None,
    }


@dataclass
class Quote:
    supplier_id: str
    supplier_name: str
    fmt: str                  # csv | email | pdf
    path: str
    raw_text: str             # what the extractor saw (for PDFs: the extracted text)
    fields: dict[str, Field] = field(default_factory=dict)
