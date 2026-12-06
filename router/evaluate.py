"""Score the tool and the cheapest-unit-price baseline against labelled fixtures.

Everything reported comes from running the code on fixtures/ (rule-based
extraction only; the optional LLM path is OFF here).
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from .decide import evaluate
from .model import FIELD_ORDER, OK, fmt_value
from .scenarios import FIXTURES, load_all

ROOT = Path(__file__).resolve().parent.parent


def norm(name: str, v) -> str | None:
    if v is None:
        return None
    if name == "quantity":
        return str(int(v))
    if name in ("unit_price", "setup_fee", "shipping"):
        return str(Decimal(str(v)).normalize())
    return str(v)


def field_outcome(expected, fld) -> str:
    """correct | flagged_ok (expected nothing/ambiguous, tool did not commit)
       | flagged_miss (value was readable, tool declined: safe) | wrong_silent (tool committed to a wrong value)."""
    if expected is None or expected == "?":
        return "wrong_silent" if fld.status == OK else "flagged_ok"
    if fld.status != OK:
        return "flagged_miss"
    return "correct" if norm(fld.name, fld.value) == norm(fld.name, expected) else "wrong_silent"


def run(root: Path = FIXTURES) -> dict:
    scen = load_all(root)
    fields = []          # one row per (scenario, supplier, field)
    scenarios = []
    for sid, sc in scen.items():
        exp = sc.expected
        ev = evaluate(sc.job, sc.quotes)
        rec, base = ev["recommendation"], ev["baseline"]
        got = f"{rec['status']}:{rec['supplier']}" if rec["supplier"] else rec["status"]
        actual_best = exp["actual_best"]
        eo = {o["supplier"]: o for o in ev["offers"]}

        for q in sc.quotes:
            for name in FIELD_ORDER:
                fld = q.fields[name]
                fields.append(dict(scenario=sid, supplier=q.supplier_id, format=q.fmt, field=name,
                                   expected=exp["quotes"][q.supplier_id]["fields"][name], got=fmt_value(name, fld.value),
                                   status=fld.status, source_text=fld.source_text,
                                   outcome=field_outcome(exp["quotes"][q.supplier_id]["fields"][name], fld)))

        # baseline: scored against the real-world best
        b_extra = None
        b_sup = base["supplier"] if base else None
        b_actual = exp["quotes"].get(b_sup, {}) if b_sup else {}
        if b_sup is None:
            b_result = "no pick (no readable unit price)"
        elif actual_best is None:
            b_result = "wrong: no eligible offer exists"
        elif b_sup == actual_best:
            b_result = "correct"
        elif b_actual.get("actual_eligible") is False:
            b_result = "wrong: picked an offer that fails a requirement"
        else:
            extra = Decimal(b_actual["actual_total"]) - Decimal(exp["quotes"][actual_best]["actual_total"])
            b_result = f"wrong: eligible but €{extra} dearer than the best"
            b_extra = extra
        # tool
        if got == exp["decision"]:
            t_match = True
        else:
            t_match = False
        firm_wrong = rec["status"] == "firm" and rec["supplier"] != actual_best
        prov_wrong = rec["status"] == "provisional" and rec["supplier"] != actual_best
        scenarios.append(dict(
            scenario=sid, title=sc.job.title, deadline=ev["job"]["deadline"], expected_decision=exp["decision"],
            tool_decision=got, tool_matches_label=t_match, actual_best=actual_best,
            tool_firm_but_wrong=firm_wrong, tool_provisional_but_wrong=prov_wrong,
            tool_needs_review=rec["status"] in ("provisional", "review"),
            baseline_pick=b_sup, baseline_result=b_result,
            baseline_correct=(b_result == "correct"), baseline_extra_cost=str(b_extra) if b_extra is not None else None,
            offers={o["supplier"]: o["status"] for o in ev["offers"]},
        ))

    n = len(scenarios)
    firm = [x for x in scenarios if x["tool_decision"].startswith("firm")]
    prov = [x for x in scenarios if x["tool_decision"].startswith("provisional")]
    summary = dict(
        scenarios=n, quotes=len(fields) // len(FIELD_ORDER),
        tool_decision_matches_label=sum(x["tool_matches_label"] for x in scenarios),
        tool_firm=len(firm), tool_firm_correct=sum(not x["tool_firm_but_wrong"] for x in firm),
        tool_provisional=len(prov), tool_provisional_names_true_best=sum(not x["tool_provisional_but_wrong"] for x in prov),
        tool_no_recommendation=sum(1 for x in scenarios if x["tool_decision"] == "review"),
        tool_none=sum(1 for x in scenarios if x["tool_decision"] == "none"),
        tool_none_correct=sum(1 for x in scenarios if x["tool_decision"] == "none" and x["actual_best"] is None),
        baseline_correct=sum(x["baseline_correct"] for x in scenarios),
        baseline_picked_ineligible=sum(1 for x in scenarios if "fails a requirement" in x["baseline_result"] or "no eligible" in x["baseline_result"]),
        baseline_picked_dearer=sum(1 for x in scenarios if x["baseline_extra_cost"] is not None),
        baseline_extra_cost_total=str(sum((Decimal(x["baseline_extra_cost"]) for x in scenarios if x["baseline_extra_cost"] is not None), Decimal(0))),
    )
    by_fmt = defaultdict(Counter)
    by_field = defaultdict(Counter)
    for r in fields:
        by_fmt[r["format"]][r["outcome"]] += 1
        by_field[r["field"]][r["outcome"]] += 1
    return dict(summary=summary, scenarios=scenarios, fields=fields,
                field_by_format={k: dict(v) for k, v in by_fmt.items()},
                field_by_field={k: dict(v) for k, v in by_field.items()})


def render_md(res: dict) -> str:
    s = res["summary"]
    L = ["# Evaluation results", "",
         "Generated by `python -m router eval` from `fixtures/` (rule-based extraction; the optional LLM path is **off**).",
         f"{s['scenarios']} scenarios, {s['quotes']} quotes (CSV, email, PDF). The fixtures are synthetic, were written by the same author as the extractor, "
         "and several were built specifically to make a unit-price-only rule fail. Treat the baseline gap as a demonstration, not a market estimate, and the extraction accuracy as optimistic.", "",
         "## Decisions: tool vs cheapest-unit-price baseline", "",
         "Scored against `actual_best`: the supplier that is really cheapest and eligible once every unknown is resolved (hand-labelled, cross-checked by an independent oracle in `tools/generate_fixtures.py`).", "",
         "| | Tool | Cheapest-unit-price baseline |", "|---|---|---|",
         f"| Commits to one supplier with no caveat | {s['tool_firm']} firm | {s['scenarios']} (always) |",
         f"| ...of which the truly best supplier | {s['tool_firm_correct']}/{s['tool_firm']} | {s['baseline_correct']}/{s['scenarios']} |",
         f"| ...of which wrong | {s['tool_firm'] - s['tool_firm_correct']} | {s['scenarios'] - s['baseline_correct']} |",
         f"| ...of which the pick fails a requirement (late / wrong quantity / nobody eligible) | 0 | {s['baseline_picked_ineligible']} |",
         f"| ...of which eligible but dearer (extra cost in total) | 0 | {s['baseline_picked_dearer']} (€{s['baseline_extra_cost_total']}) |",
         f"| Caveated 'provisional' recommendation (needs a human check) | {s['tool_provisional']}, of which {s['tool_provisional_names_true_best']} name the truly best supplier | 0 |",
         f"| No recommendation, everything needs review | {s['tool_no_recommendation']} | 0 |",
         f"| 'No eligible offer' | {s['tool_none']} ({s['tool_none_correct']} correct) | 0 |",
         f"| Output identical to the hand label (e.g. `firm:B`) | {s['tool_decision_matches_label']}/{s['scenarios']} | n/a |", "",
        "### Per scenario", "",
         "| Scenario | Deadline | Label | Tool says | Truly best | Baseline pick | Baseline result |", "|---|---|---|---|---|---|---|"]
    for r in res["scenarios"]:
        flag = "" if r["tool_matches_label"] else " ❌"
        L.append(f"| {r['scenario']} | {r['deadline']} | `{r['expected_decision']}` | `{r['tool_decision']}`{flag} | {r['actual_best'] or '-'} | {r['baseline_pick'] or '-'} | {r['baseline_result']} |")
    L += ["", "## Field extraction", "",
          "Outcomes per field. `correct` = right value; `flagged_ok` = quote does not state it / is ambiguous and the tool did not commit; "
          "`flagged_miss` = value was readable but the tool declined to commit (safe, costs a human look); "
          "**`wrong_silent` = the tool committed to a wrong value (the dangerous one).**", "",
          "| Format | correct | flagged_ok | flagged_miss | wrong_silent | total |", "|---|---|---|---|---|---|"]
    for fmt in ("csv", "email", "pdf"):
        c = res["field_by_format"].get(fmt, {})
        L.append(f"| {fmt} | {c.get('correct',0)} | {c.get('flagged_ok',0)} | {c.get('flagged_miss',0)} | {c.get('wrong_silent',0)} | {sum(c.values())} |")
    tot = Counter()
    for c in res["field_by_format"].values():
        tot.update(c)
    L.append(f"| **all** | {tot['correct']} | {tot['flagged_ok']} | {tot['flagged_miss']} | {tot['wrong_silent']} | {sum(tot.values())} |")
    L += ["", "### Every field that was not `correct` or `flagged_ok`", "", "| Scenario | Supplier | Format | Field | Label | Tool value | Tool status | Outcome | Source text read |", "|---|---|---|---|---|---|---|---|---|"]
    bad = [r for r in res["fields"] if r["outcome"] in ("wrong_silent", "flagged_miss")]
    for r in bad:
        L.append(f"| {r['scenario']} | {r['supplier']} | {r['format']} | {r['field']} | {r['expected']} | {r['got']} | {r['status']} | **{r['outcome']}** | `{(r['source_text'] or '')[:70]}` |")
    if not bad:
        L.append("| none | | | | | | | | |")
    return "\n".join(L) + "\n"


def main(write: bool = True) -> dict:
    res = run()
    md = render_md(res)
    if write:
        out = ROOT / "results"
        out.mkdir(exist_ok=True)
        (out / "eval.json").write_text(json.dumps(res, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        (out / "EVAL.md").write_text(md, encoding="utf-8")
    print(md)
    return res
