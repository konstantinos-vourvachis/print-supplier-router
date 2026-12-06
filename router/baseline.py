from __future__ import annotations

from .model import OK, Quote


def cheapest_unit_price(quotes: list[Quote]) -> dict | None:
    """Naive baseline: the lowest stated unit price wins. Ignores setup, shipping,
    currency, quantity and deadline. Ties go to the lowest supplier id."""
    cands = [q for q in quotes if q.fields["unit_price"].status == OK]
    if not cands:
        return None
    q = min(cands, key=lambda q: (q.fields["unit_price"].value, q.supplier_id))
    return {"supplier": q.supplier_id, "name": q.supplier_name, "unit_price": str(q.fields["unit_price"].value)}
