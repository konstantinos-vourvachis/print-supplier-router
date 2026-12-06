# Print supplier router

Given a print job, a delivery deadline and three supplier quotes (CSV, email text, PDF), recommend the **lowest total cost among offers that actually meet the job requirements**, and show a buyer why each other offer lost.

```bash
./demo.sh            # scores the tool vs a cheapest-unit-price baseline, then opens the comparison UI
```

Needs Python 3.10+ and a way to read PDFs: poppler's `pdftotext` *or* `pypdf` (`demo.sh` creates `.venv` and installs `pypdf` if neither is present). No other runtime dependencies; the server is stdlib. `./demo.sh --no-open --port 9000` to change behaviour. Tests: `python3 -m unittest discover -s tests`.

## What it does

| Concern | Who does it |
|---|---|
| Find the unit price, setup, shipping, currency, quantity, delivery date in a quote | Rule-based extractor (default). Optional LLM *locates* text for fields the rules could not read. |
| Turn text into numbers/dates (`€48.50 per 1,000` → `0.0485`, `10 working days` → a date) | Deterministic Python (`router/parsing.py`) |
| Eligibility, totals, ranking, "can this unknown still win?" | Deterministic Python, `Decimal` only (`router/decide.py`) |

**Normalisation.** Unit price per unit (per-1,000 / per-100 bases converted), setup, shipping, currency, quantity, delivery date as ISO date. Lead times ("10 working days from order confirmation") are counted from the job's order date, skipping weekends, ignoring public holidays; lead times that start at "artwork approval" are flagged because the quote gives no date for that.

**Source preservation.** Every field keeps `source_text` (a verbatim snippet), `loc` (line / CSV column / PDF page+line), `context` (e.g. the CSV header that gave the price basis) and notes. A unit test asserts that every `source_text` really occurs in the document it came from. Buyer corrections keep the original extraction and its evidence in `Field.original`.

**Policy.**

* **Missing stays unknown.** A charge that is absent, `TBC`, or unreadable is `unknown`; it is never 0. "No setup fee" / "waived" are explicit zeros with their source text.
* `excluded`: a *stated* value definitively fails a requirement (wrong quantity, delivery after the deadline; delivery *on* the deadline passes).
* `review`: a needed value is unknown, ambiguous (`03/02/2027`, `1.250`), qualified (`€12 per carton`), or in a currency other than the job's. This version uses EUR only and **does not convert**; other currencies are flagged.
* The recommendation is **firm** only if no `review` offer could still beat the winner when its unknown charges are taken at their minimum (0). Otherwise it is **provisional**, and the screen says what would have to be true, e.g. *"Brightpress would win only if its unknown shipping is below €70.00."* Offers that cannot win even with free shipping do not block a firm recommendation.

## The comparison screen

`http://127.0.0.1:8765/` — pick a scenario; every offer shows status, total (or "unknown"), an explanation per exclusion/review reason, and each field with its quoted source. **Correct** on any field lets the buyer enter a value (validated by the same parsers; `1.250` or `03/02/2027` are rejected as ambiguous); the recommendation recomputes immediately and the field shows "corrected by buyer (extracted: …)" with a revert link. **Deadline** is editable for what-if. **View source** shows the document text the extractor saw. Corrections persist in `.state/corrections.json`.

Scenarios to click through:

* **`01_setup_fee_flip`** – Northwind has the lowest unit price (€0.0400) but a €250 setup fee: total €490. Brightpress (€0.0450, no setup) wins at €260. The baseline picks Northwind, €230 dearer.
* **`02a_deadline_tight`** – Brightpress is cheapest overall (€240) but delivers 19 Jan. With a 14 Jan deadline it is excluded ("5 days after the deadline") and Cardinal wins at €245. Move the deadline to 22 Jan in the UI and Brightpress wins. (`02b` is the same quotes with the relaxed deadline preloaded.)
* **`03_missing_shipping_could_win`** – click **Correct** on Brightpress's shipping and enter `85`: the recommendation turns firm for Northwind. Enter `30` and it turns firm for Brightpress.

## Evaluation (actual results)

`python -m router eval` → `results/EVAL.md`, `results/eval.json`. 16 labelled scenarios, 48 quotes (15 CSV, 17 email, 16 PDF; mixes of clean, prose, per-1,000 pricing, decimal commas, ambiguous dates, relative lead times, foreign currency, tiers). Extraction is rules-only (LLM off).

Decisions, scored against the supplier that is really cheapest and eligible once every unknown is resolved:

| | Tool | Cheapest-unit-price baseline |
|---|---|---|
| Commits to one supplier with no caveat | 8 firm | 16 |
| …that are the truly best supplier | 8/8 | 3/16 |
| …that fail a requirement (late, wrong quantity, nobody eligible) | 0 | 6 |
| …eligible but dearer | 0 | 7 (€1,756.10 extra in total) |
| Caveated *provisional* recommendation | 6 (5 name the true best supplier, 1 does not: scenario 14) | 0 |
| No recommendation, everything needs review | 1 (scenario 13) | 0 |
| "No eligible offer" | 1 (correct) | 0 |
| Output identical to my hand label | 14/16 | n/a |

**Read this gap with suspicion.** I wrote the fixtures, and most of them were built to break a unit-price-only rule; the baseline's 3/16 is a demonstration that the failure modes exist, not an estimate of how often they occur. The €1,756.10 is dominated by one fixture (€1,237.50 in scenario 08 with a €1,250 setup fee).

Field extraction (288 field values):

| Format | correct | flagged correctly (not stated / ambiguous) | declined a readable value | **committed to a wrong value** |
|---|---|---|---|---|
| CSV | 89 | 1 | 0 | 0 |
| Email | 97 | 3 | 2 | 0 |
| PDF | 87 | 4 | 5 | 0 |

Zero silent errors on *my* fixtures does not mean zero in general: see the next sections. Every non-correct field is listed in `results/EVAL.md`.

## One failed case: `13_messy_prose` (tool says "no recommendation", label says `provisional:B`)

The three quotes, all stated clearly enough for a human:

* **Northwind (email)**: "We can do 5,000 cards at €0.0460 each, setup is free, shipping €35 **and you'd have them by 20 January 2027**." Price, setup, shipping, quantity were read correctly. The delivery date was **not**: the extractor only looks for lines containing delivery-type keywords (*deliver, ready by, lead time, promised…*) and "you'd have them by" is none of them. Result: `delivery_date` missing, offer in `review`.
* **Brightpress (email)**: "…our earlier offer of €0.0390 each (now withdrawn), the revised price is €0.0450 each…". The extractor finds two different unit prices in one document and, by design, refuses to pick one: `unit_price` → `review`, source `€0.0390 each`, note "2 different unit prices in one document". The right answer (€0.0450) was one sentence away, but nothing in the rules understands "withdrawn".
* **Cardinal (PDF)**: one all-in price, "Price for 5,000 business cards, all-in (printing, setup and delivery): €262.00". There is no unit price, setup or shipping; the extractor leaves all three unknown (correct per my labels) so the offer cannot be priced or bounded.

With every offer in `review` and nothing eligible, the screen says "No offer can be recommended yet" and lists the three blockers. The hand label says `provisional:B` (Brightpress €257 vs Northwind €265, Cardinal unknown), and Brightpress really is the cheapest (Cardinal's all-in is €262).

What this shows: (1) **Safe failure, not a wrong answer**: nothing was committed to. The cost is buyer time. (2) **It is recoverable in the UI**: two corrections (Northwind delivery `2027-01-20`, Brightpress unit price `0.045`) turn it into the labelled `provisional:B` at €257.00, with Cardinal still listed as an unresolved blocker (`tests/test_all.py::test_failed_case_13_is_recoverable_with_two_corrections`). (3) The multi-price guard that produced the Brightpress flag is a trade-off I chose: first-match would have returned the right €0.045 only by luck of ordering and the withdrawn €0.039 if the sentences were swapped. (4) This is the case an LLM that *quotes* text is meant for ("you'd have them by 20 January 2027" and the sentence containing "revised price"). I have **not** verified that: see Limitations.

The other mismatch, `14_wrapped_pdf_table`, is a PDF table whose header wraps over two lines ("Unit" / "price"). The extractor reads nothing from it, so the tool says `provisional:A` while the true best is B (€225 vs €240), i.e. the one caveated recommendation that names the wrong supplier. A human would see the flag on Brightpress and correct five fields.

## What I found by probing (and what I changed)

The first version of the fixtures produced 0 silent errors, which I did not believe. Ad-hoc probing with phrasings I had not fixtured found real ones:

* `Shipping: EUR 12.00 per carton (5 cartons)` was read as a flat €12 (true cost €60); same for `Setup fee: EUR 40.00 per colour` and `EUR 90.00 (waived on reorders)`.
* I added `15_qualified_charges` *before* fixing anything. Its pre-fix result is preserved in `results/EVAL_before_qualifier_guard.md`: the tool recommended **Brightpress firm** (shipping read as €12, total €212) while the true best was Northwind (€255 vs €260). That was a wrong firm recommendation.
* Fix: an amount followed by `per …`, a second amount, or a conditional parenthetical is now `review`, not a flat fee (`qualifier_problem` in `extract.py`; VAT/flat-rate notes are exempt). The probes are unit tests in `tests/test_all.py::Probes`.

Two more bugs came from looking at the results instead of the headline: PDF header cells that pdftotext glues with a single space shifted every column after them (fixed by splitting merged header cells when both halves are recognisably different columns), and an excluded offer showed "Total unknown" in the UI when its cost was fully known.

So: **0 silent errors is true on this fixture set, after I fixed what probing found. It is not evidence about the next phrasing a supplier invents.** `15_qualified_charges` is also, by construction, a case I tuned for.

## Limitations (all real)

* **The LLM path has not been run against the real API.** `router/llm.py` is implemented and unit-tested with a fake client only (this environment has no API key or route). Design: it may only return a *verbatim quote* for fields the rules left `missing`/`review`; the quote is verified to occur in the document and parsed by the same deterministic code; invented text is discarded. Enable with `ROUTER_LLM=1` and `ANTHROPIC_API_KEY` (model: `ROUTER_LLM_MODEL`, default `claude-haiku-5-5`). All numbers above are LLM-off.
* **Synthetic, author-written fixtures**; 48 quotes; one product and quantity (5,000 business cards). English only. Small sample, no confidence intervals.
* **Single currency (EUR).** Other currencies are flagged, never converted. A USD offer therefore keeps the recommendation provisional forever until the buyer re-enters its values in EUR.
* PDFs must have a text layer; scanned PDFs are not supported. Multi-line table headers are not supported (scenario 14).
* Lead times ignore public holidays; "10 days" without a unit is flagged rather than assumed.
* Number convention: `1,250` is 1250 and `0,045` is 0.045, but `1.250` is flagged as ambiguous. A European supplier writing `1,250` to mean 1.25 would be misread.
* Quantity must equal the job quantity exactly; a larger quoted quantity is excluded rather than pro-rated.
* The UI server is a stdlib `http.server` for local use: no auth, one shared `.state/corrections.json`.

## Layout

```
demo.sh                     one-command demo
router/parsing.py           amounts, price basis, dates, lead times (deterministic)
router/extract.py           CSV / email / PDF extractors -> fields with source text
router/llm.py               optional "locate the quote" LLM assist (off by default)
router/decide.py            eligibility, Decimal arithmetic, ranking, provisional/firm logic
router/baseline.py          cheapest-unit-price baseline
router/evaluate.py          scoring against fixtures/*/expected.json
router/server.py, static/   comparison UI
tools/generate_fixtures.py  writes fixtures/ (needs reportlab: pip install -r requirements-dev.txt)
fixtures/<scenario>/        job.json, quotes/*.{csv,txt,pdf}, expected.json (hand labels)
results/                    EVAL.md, eval.json, EVAL_before_qualifier_guard.md
tests/test_all.py           34 tests
```
