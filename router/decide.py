"""Deterministic eligibility and arithmetic. No LLM, no floats.

Policy
------
* A missing/unparseable charge is UNKNOWN. It is never treated as 0.
* EXCLUDED  = a stated value definitively fails a requirement (wrong quantity,
              delivery after the deadline).
* REVIEW    = a needed value is unknown, ambiguous, or in another currency, so
              we can neither accept nor reject the offer.
* ELIGIBLE  = every field known and every requirement met -> has a total.
* Recommendation is "firm" only if no REVIEW offer could still beat the winner,
  taking its unknown charges at their lowest possible value (0). Otherwise it is
  "provisional" and lists what would have to be true for the other offer to win.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .model import (FIELD_ORDER, FIELD_LABELS, OK, MISSING, REVIEW, Field, Job, Quote,
                    field_json, fmt_value)
from .parsing import Ambiguous, find_date, norm_currency, parse_amount

CENT = Decimal("0.01")


def money(x: Decimal, cur: str = "EUR") -> str:
    sym = {"EUR": "€", "USD": "$", "GBP": "£"}.get(cur, cur + " ")
    return f"{sym}{x.quantize(CENT, ROUND_HALF_UP):,}"


def unit_money(x: Decimal, cur: str = "EUR") -> str:
    sym = {"EUR": "€", "USD": "$", "GBP": "£"}.get(cur, cur + " ")
    s = format(x.quantize(Decimal("0.0001")), "f")
    return f"{sym}{s}"


# ------------------------------------------------------------ corrections
def parse_correction(name: str, text: str) -> Any:
    """Validate a buyer-typed value for `name` deterministically. Raises ValueError."""
    text = (text or "").strip()
    if not text:
        raise ValueError("empty value")
    if name in ("unit_price", "setup_fee", "shipping"):
        try:
            v = parse_amount(text.replace("€", "").replace("$", "").strip())
        except Ambiguous as e:
            raise ValueError(f"ambiguous number: {e}") from e
        if v < 0:
            raise ValueError("must not be negative")
        if name == "unit_price" and v == 0:
            raise ValueError("unit price must be above 0")
        return v
    if name == "quantity":
        v = parse_amount(text)
        if v != v.to_integral_value() or v <= 0:
            raise ValueError("quantity must be a positive whole number")
        return int(v)
    if name == "currency":
        c = norm_currency(text)
        if not c:
            raise ValueError("unknown currency code")
        return c
    if name == "delivery_date":
        try:
            return dt.date.fromisoformat(text)
        except ValueError as e:
            raise ValueError("use YYYY-MM-DD") from e
    raise ValueError(f"unknown field {name}")


def apply_corrections(quote: Quote, corr: dict[str, str] | None) -> Quote:
    """Return a copy of `quote` with buyer corrections applied. The extracted
    value and its source text are kept in `Field.original`."""
    if not corr:
        return quote
    fields = dict(quote.fields)
    for name, text in corr.items():
        if name not in fields:
            continue
        val = parse_correction(name, text)
        old = fields[name]
        base = old.original or old
        fields[name] = Field(name=name, value=val, status=OK, source_text=base.source_text,
                             context=base.context, loc=base.loc, method="buyer",
                             notes=(f"corrected by buyer to {text.strip()!r}",), original=base)
    return replace(quote, fields=fields)


# --------------------------------------------------------------- evaluate
def _reason(kind: str, code: str, field: str | None, text: str) -> dict:
    return {"kind": kind, "code": code, "field": field, "text": text}


def _assess(job: Job, q: Quote, deadline: dt.date) -> dict:
    f = q.fields
    cur = job.currency
    exclusions, reviews = [], []

    qty = f["quantity"]
    if qty.status == OK and qty.value != job.quantity:
        exclusions.append(_reason("exclude", "quantity_mismatch", "quantity",
            f"Quoted quantity is {qty.value:,}, the job needs {job.quantity:,}."))
    dd = f["delivery_date"]
    if dd.status == OK and dd.value > deadline:
        days = (dd.value - deadline).days
        exclusions.append(_reason("exclude", "late", "delivery_date",
            f"Promised delivery {dd.value.isoformat()} is {days} day{'s' if days != 1 else ''} after the deadline {deadline.isoformat()}."))

    for name in FIELD_ORDER:
        fl = f[name]
        label = FIELD_LABELS[name]
        if fl.status == MISSING:
            if name in ("setup_fee", "shipping"):
                why = f"{label} is not stated in the quote" if not fl.source_text else f"{label} is stated as {fl.source_text!r}, which is not an amount"
                reviews.append(_reason("review", "unknown_charge", name,
                    f"{why}. It stays UNKNOWN; it is not assumed to be 0."))
            else:
                reviews.append(_reason("review", "missing", name, f"{label} could not be found in the quote."))
        elif fl.status == REVIEW:
            reviews.append(_reason("review", "needs_review", name,
                f"{label} needs a human look: " + "; ".join(fl.notes or ("unclear",)) + "."))
        elif name == "currency" and fl.value != cur:
            reviews.append(_reason("review", "foreign_currency", "currency",
                f"Quoted in {fl.value}; this version only compares {cur} and does not convert. Flagged for review."))

    comparable = (f["currency"].status == OK and f["currency"].value == cur
                  and f["unit_price"].status == OK and f["quantity"].status == OK
                  and f["quantity"].value == job.quantity)
    goods = job.quantity * f["unit_price"].value if comparable else None
    setup = f["setup_fee"].value if f["setup_fee"].status == OK else None
    ship = f["shipping"].value if f["shipping"].status == OK else None
    lower = None
    if comparable:
        lower = goods + (setup or Decimal(0)) + (ship or Decimal(0))

    if exclusions:
        status = "excluded"
    elif reviews:
        status = "review"
    else:
        status = "eligible"
    total = (goods + setup + ship) if status == "eligible" else None
    full = (goods + setup + ship) if (goods is not None and setup is not None and ship is not None) else None
    return {
        "full_cost": full.quantize(CENT, ROUND_HALF_UP) if full is not None else None,
        "supplier": q.supplier_id, "name": q.supplier_name, "format": q.fmt, "status": status,
        "reasons": exclusions + reviews,
        "goods": goods, "setup": setup, "shipping": ship,
        "total": total.quantize(CENT, ROUND_HALF_UP) if total is not None else None,
        "lower_bound": lower.quantize(CENT, ROUND_HALF_UP) if lower is not None else None,
        "fields": {n: field_json(f[n]) for n in FIELD_ORDER},
        "_unknown_costs": [n for n in ("setup_fee", "shipping") if f[n].status != OK],
        "_other_review": [r["field"] for r in reviews if r["field"] not in ("setup_fee", "shipping")],
    }


def _jsonable(o: dict, cur: str) -> dict:
    out = {k: v for k, v in o.items() if not k.startswith("_")}
    for k in ("goods", "setup", "shipping", "total", "lower_bound", "full_cost"):
        out[k] = None if o[k] is None else str(o[k].quantize(CENT, ROUND_HALF_UP))
    out["total_display"] = money(o["total"], cur) if o["total"] is not None else None
    out["breakdown"] = None
    return out


def evaluate(job: Job, quotes: list[Quote], deadline: dt.date | None = None,
             corrections: dict[str, dict[str, str]] | None = None) -> dict:
    deadline = deadline or job.deadline
    corrections = corrections or {}
    cur = job.currency
    qs = [apply_corrections(q, corrections.get(q.supplier_id)) for q in quotes]
    offers = [_assess(job, q, deadline) for q in qs]

    eligible = sorted([o for o in offers if o["status"] == "eligible"],
                      key=lambda o: (o["total"], o["fields"]["delivery_date"]["value"], o["supplier"]))
    best = eligible[0] if eligible else None

    blockers = []
    for o in offers:
        if o["status"] != "review":
            continue
        lb = o["lower_bound"]
        if lb is None:
            blockers.append({"supplier": o["supplier"], "name": o["name"], "can_be_bounded": False,
                             "text": f"{o['name']} ({o['supplier']}) cannot be priced: "
                                     + "; ".join(sorted({r['field'].replace('_', ' ') for r in o['reasons'] if r['field']})) + " unresolved."})
        elif best is None or lb < best["total"]:
            if best is not None and not o["_other_review"] and o["_unknown_costs"]:
                limit = best["total"] - lb
                names = " + ".join(n.replace("_fee", "").replace("_", " ") for n in o["_unknown_costs"])
                text = (f"{o['name']} ({o['supplier']}) would win only if its unknown {names} is below "
                        f"{money(limit, cur)} (its known cost is already {money(lb, cur)}).")
            elif best is not None:
                text = (f"{o['name']} ({o['supplier']}) could still win: its known cost is {money(lb, cur)} "
                        f"vs {money(best['total'], cur)}, and "
                        + ", ".join(r['field'].replace('_', ' ') for r in o['reasons'] if r['field']) + " are unresolved.")
            else:
                text = f"{o['name']} ({o['supplier']}) is unresolved: " + ", ".join(
                    r['field'].replace('_', ' ') for r in o['reasons'] if r['field']) + "."
            blockers.append({"supplier": o["supplier"], "name": o["name"], "can_be_bounded": True,
                             "lower_bound": str(lb), "text": text})

    rec: dict[str, Any]
    if best and not blockers:
        rec = {"status": "firm", "supplier": best["supplier"], "name": best["name"], "total": str(best["total"]),
               "headline": f"Recommend {best['name']} ({best['supplier']}) at {money(best['total'], cur)}.",
               "blockers": []}
    elif best:
        rec = {"status": "provisional", "supplier": best["supplier"], "name": best["name"], "total": str(best["total"]),
               "headline": f"Provisional: {best['name']} ({best['supplier']}) at {money(best['total'], cur)} "
                           f"is the cheapest fully-known offer, but {len(blockers)} offer(s) need review first.",
               "blockers": [b["text"] for b in blockers]}
    elif blockers:
        rec = {"status": "review", "supplier": None, "name": None, "total": None,
               "headline": "No offer can be recommended yet: nothing is fully known and eligible.",
               "blockers": [b["text"] for b in blockers]}
    else:
        rec = {"status": "none", "supplier": None, "name": None, "total": None,
               "headline": "No eligible offer: every quote fails a requirement.", "blockers": []}

    out_offers = []
    for o in offers:
        j = _jsonable(o, cur)
        if o["total"] is not None:
            j["breakdown"] = (f"{job.quantity:,} × {unit_money(o['goods'] / job.quantity, cur)} = {money(o['goods'], cur)}"
                              f" + setup {money(o['setup'], cur)} + shipping {money(o['shipping'], cur)}")
        elif o["full_cost"] is not None:
            j["breakdown"] = (f"Would cost {money(o['full_cost'], cur)} ({job.quantity:,} × {unit_money(o['goods'] / job.quantity, cur)}"
                              f" + setup {money(o['setup'], cur)} + shipping {money(o['shipping'], cur)}) but is not eligible")
        elif o["lower_bound"] is not None:
            j["breakdown"] = f"Known so far {money(o['lower_bound'], cur)}; total unknown"
        if best and o["supplier"] != best["supplier"] and o["total"] is not None:
            j["delta_vs_best"] = str((o["total"] - best["total"]).quantize(CENT))
        j["rank"] = (eligible.index(next(e for e in eligible if e["supplier"] == o["supplier"])) + 1
                     if o["status"] == "eligible" else None)
        out_offers.append(j)

    # ---- baseline: lowest stated unit price, ignoring everything else
    from .baseline import cheapest_unit_price
    base = cheapest_unit_price(qs)
    baseline = None
    if base:
        o = next(x for x in out_offers if x["supplier"] == base["supplier"])
        baseline = {**base, "offer_status": o["status"], "offer_total": o["total"],
                    "agrees_with_recommendation": rec["supplier"] == base["supplier"]}
        if o["status"] == "excluded":
            baseline["verdict"] = "Baseline picks an offer that fails a requirement: " + " ".join(
                r["text"] for r in o["reasons"] if r["kind"] == "exclude")
        elif o["status"] == "review":
            baseline["verdict"] = "Baseline picks an offer whose total is not known/comparable."
        elif best and o["supplier"] != best["supplier"]:
            ot = Decimal(o["total"])
            baseline["verdict"] = (f"Baseline picks the cheapest unit price, but its total is {money(ot, cur)}"
                                   f" vs {money(best['total'], cur)}: {money(ot - best['total'], cur)} more.")
        else:
            baseline["verdict"] = "Baseline agrees with the recommendation."

    return {"job": {"id": job.id, "title": job.title, "description": job.description, "product": job.product,
                    "quantity": job.quantity, "currency": cur, "order_date": job.order_date.isoformat(),
                    "deadline": deadline.isoformat(), "default_deadline": job.deadline.isoformat()},
            "offers": out_offers, "recommendation": rec, "baseline": baseline}
