import datetime as dt
import json
import re
import shutil
import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from router import llm
from router.decide import apply_corrections, evaluate, parse_correction
from router.extract import extract_email, extract_csv
from router.model import Job, OK, MISSING, REVIEW
from router.parsing import Ambiguous, add_working_days, detect_basis, find_date, find_lead_time, parse_amount, parse_quantity
from router.pdftext import pdf_to_text
from router.scenarios import FIXTURES, load_all, load_scenario

JOB = Job("t", "t", "", "cards", 5000, "EUR", dt.date(2027, 1, 4), dt.date(2027, 1, 22))


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


class Parsing(unittest.TestCase):
    def test_amounts(self):
        for s, v in [("1,250", "1250"), ("0,045", "0.045"), ("1.250,00", "1250.00"), ("1,250.50", "1250.50"),
                     ("35,50", "35.50"), ("48.50", "48.50"), ("12.500.000", "12500000")]:
            self.assertEqual(parse_amount(s), Decimal(v), s)

    def test_ambiguous_dot_thousands(self):
        with self.assertRaises(Ambiguous):
            parse_amount("1.250")

    def test_quantity_is_whole_number(self):
        self.assertEqual(parse_quantity("5.000"), 5000)
        self.assertEqual(parse_quantity("5,000"), 5000)
        with self.assertRaises(ValueError):
            parse_quantity("5.5")

    def test_basis(self):
        self.assertEqual(detect_basis("€48.50 per 1,000 cards")[0], 1000)
        self.assertEqual(detect_basis("0,042 € each")[0], 1)
        self.assertIsNone(detect_basis("€48.50")[0])

    def test_dates(self):
        self.assertEqual(find_date("by 18 January 2027")[0], dt.date(2027, 1, 18))
        self.assertEqual(find_date("Jan 19, 2027")[0], dt.date(2027, 1, 19))
        self.assertEqual(find_date("20.01.2027")[0], dt.date(2027, 1, 20))
        self.assertEqual(find_date("18/01/2027")[0], dt.date(2027, 1, 18))
        with self.assertRaises(Ambiguous):
            find_date("03/02/2027")
        with self.assertRaises(ValueError):
            find_date("delivery 18 January")  # no year

    def test_lead_time(self):
        d, _, _ = find_lead_time("10 working days from order confirmation", dt.date(2027, 1, 4))
        self.assertEqual(d, dt.date(2027, 1, 18))
        self.assertEqual(add_working_days(dt.date(2027, 1, 8), 1), dt.date(2027, 1, 11))  # Fri -> Mon
        with self.assertRaises(Ambiguous):
            find_lead_time("12 working days after artwork approval", dt.date(2027, 1, 4))
        with self.assertRaises(Ambiguous):
            find_lead_time("10 days", dt.date(2027, 1, 4))


class Probes(unittest.TestCase):
    """Phrasings that used to be read as flat fees (found by probing, not by fixtures)."""

    def f(self, body):
        return extract_email(JOB, "S\n\nUnit price: EUR 0.0450 per piece\nSetup fee: EUR 0.00\n" + body + "\n")

    def test_per_carton_shipping_is_not_a_flat_fee(self):
        self.assertEqual(self.f("Shipping: EUR 12.00 per carton (5 cartons)")["shipping"].status, REVIEW)

    def test_conditional_and_multiple_amounts(self):
        self.assertEqual(self.f("Shipping: EUR 25.00 (free for orders over EUR 500)")["shipping"].status, REVIEW)
        self.assertEqual(self.f("Shipping: EUR 25 standard, EUR 60 express")["shipping"].status, REVIEW)

    def test_vat_note_is_fine(self):
        self.assertEqual(self.f("Shipping: EUR 25 (excl. VAT)")["shipping"].value, Decimal(25))

    def test_two_unit_prices_flagged(self):
        t = "S\n\nWe quote €0.0390 each (now withdrawn), revised price €0.0450 each for 5,000 pieces."
        self.assertEqual(extract_email(JOB, t)["unit_price"].status, REVIEW)

    def test_missing_shipping_is_none_not_zero(self):
        fl = self.f("Delivery: 18 January 2027")["shipping"]
        self.assertEqual((fl.status, fl.value), (MISSING, None))

    def test_tbc_is_unknown(self):
        fl = extract_csv(JOB, "Qty,Unit Price (EUR),Setup,Shipping,Delivery\n5000,0.05,0,TBC,2027-01-16\n")["shipping"]
        self.assertEqual((fl.status, fl.value, fl.source_text), (MISSING, None, "TBC"))

    def test_quoted_reply_ignored(self):
        t = "S\n\nUnit price: EUR 0.0450 per piece\n\nOn Sat, Jan 2, 2027 you wrote:\n> Unit price: EUR 0.0100 per piece\n"
        self.assertEqual(extract_email(JOB, t)["unit_price"].value, Decimal("0.0450"))

    def test_price_without_basis_is_flagged(self):
        t = "S\n\nPrice: €48.50\nSetup: €0\n"
        self.assertEqual(extract_email(JOB, t)["unit_price"].status, REVIEW)


class Fixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scen = load_all()

    def test_source_text_occurs_in_document(self):
        bad = []
        for sid, sc in self.scen.items():
            for q in sc.quotes:
                raw = norm(q.raw_text)
                for n, f in q.fields.items():
                    if f.source_text and norm(f.source_text) not in raw:
                        bad.append((sid, q.supplier_id, n, f.source_text))
                    if f.context and norm(f.context) not in raw:
                        bad.append((sid, q.supplier_id, n, "ctx:" + f.context))
        self.assertEqual(bad, [])

    def test_ok_fields_have_evidence_and_location(self):
        for sid, sc in self.scen.items():
            for q in sc.quotes:
                for n, f in q.fields.items():
                    if f.status == OK:
                        self.assertTrue(f.source_text and f.loc, (sid, q.supplier_id, n))

    def test_pdf_backends_agree(self):
        if not shutil.which("pdftotext"):
            self.skipTest("pdftotext not installed")
        try:
            import pypdf  # noqa
        except ImportError:
            self.skipTest("pypdf not installed")
        from router.extract import extract_pdf_text
        for p in FIXTURES.glob("*/quotes/*.pdf"):
            job = load_scenario(p.parent.parent).job
            a = extract_pdf_text(job, pdf_to_text(str(p), "pdftotext"))
            b = extract_pdf_text(job, pdf_to_text(str(p), "pypdf"))
            self.assertEqual({k: (v.status, v.value) for k, v in a.items()}, {k: (v.status, v.value) for k, v in b.items()}, p.name)


class Decisions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scen = load_all()

    def ev(self, sid, deadline=None, corr=None):
        sc = self.scen[sid]
        return evaluate(sc.job, sc.quotes, dt.date.fromisoformat(deadline) if deadline else None, corr)

    def test_cheapest_unit_price_loses_to_setup_fee(self):
        e = self.ev("01_setup_fee_flip")
        self.assertEqual(e["baseline"]["supplier"], "A")
        self.assertEqual((e["recommendation"]["status"], e["recommendation"]["supplier"], e["recommendation"]["total"]), ("firm", "B", "260.00"))
        self.assertEqual({o["supplier"]: o["total"] for o in e["offers"]}, {"A": "490.00", "B": "260.00", "C": "270.00"})

    def test_deadline_changes_winner(self):
        self.assertEqual(self.ev("02a_deadline_tight", "2027-01-14")["recommendation"]["supplier"], "C")
        self.assertEqual(self.ev("02a_deadline_tight", "2027-01-22")["recommendation"]["supplier"], "B")
        self.assertEqual(self.ev("02b_deadline_relaxed", "2027-01-14")["recommendation"]["supplier"], "C")
        e = self.ev("02a_deadline_tight", "2027-01-14")
        b = next(o for o in e["offers"] if o["supplier"] == "B")
        self.assertEqual(b["status"], "excluded")
        self.assertIn("5 days after the deadline", b["reasons"][0]["text"])

    def test_delivery_on_deadline_is_eligible(self):
        e = self.ev("10_lead_time_relative")
        self.assertEqual(next(o for o in e["offers"] if o["supplier"] == "A")["status"], "eligible")

    def test_missing_shipping_stays_unknown_and_blocks_firm(self):
        e = self.ev("03_missing_shipping_could_win")
        b = next(o for o in e["offers"] if o["supplier"] == "B")
        self.assertEqual((b["status"], b["total"], b["lower_bound"]), ("review", None, "200.00"))
        self.assertEqual(e["recommendation"]["status"], "provisional")
        self.assertIn("below €70.00", e["recommendation"]["blockers"][0])

    def test_missing_shipping_that_cannot_win_does_not_block(self):
        e = self.ev("04_missing_shipping_cannot_win")
        self.assertEqual((e["recommendation"]["status"], e["recommendation"]["supplier"]), ("firm", "A"))

    def test_correction_resolves_unknown(self):
        e = self.ev("03_missing_shipping_could_win", corr={"B": {"shipping": "85"}})
        self.assertEqual((e["recommendation"]["status"], e["recommendation"]["supplier"]), ("firm", "A"))
        e = self.ev("03_missing_shipping_could_win", corr={"B": {"shipping": "30"}})
        self.assertEqual((e["recommendation"]["status"], e["recommendation"]["supplier"], e["recommendation"]["total"]), ("firm", "B", "230.00"))
        f = next(o for o in e["offers"] if o["supplier"] == "B")["fields"]["shipping"]
        self.assertEqual(f["method"], "buyer")
        self.assertEqual(f["original"]["status"], "missing")  # original extraction is preserved

    def test_failed_case_13_is_recoverable_with_two_corrections(self):
        e = self.ev("13_messy_prose")
        self.assertEqual(e["recommendation"]["status"], "review")  # the documented failure
        e = self.ev("13_messy_prose", corr={"A": {"delivery_date": "2027-01-20"}, "B": {"unit_price": "0.045"}})
        self.assertEqual((e["recommendation"]["status"], e["recommendation"]["supplier"], e["recommendation"]["total"]),
                         ("provisional", "B", "257.00"))

    def test_correction_does_not_mutate_extraction(self):
        sc = self.scen["03_missing_shipping_could_win"]
        apply_corrections(sc.quotes[1], {"shipping": "85"})
        self.assertEqual(sc.quotes[1].fields["shipping"].status, MISSING)

    def test_foreign_currency_flagged_not_converted(self):
        e = self.ev("05_foreign_currency")
        b = next(o for o in e["offers"] if o["supplier"] == "B")
        self.assertEqual(b["status"], "review")
        self.assertTrue(any(r["code"] == "foreign_currency" for r in b["reasons"]))
        self.assertIsNone(b["lower_bound"])
        self.assertEqual(e["recommendation"]["status"], "provisional")

    def test_quantity_mismatch_excluded(self):
        e = self.ev("07_quantity_mismatch")
        b = next(o for o in e["offers"] if o["supplier"] == "B")
        self.assertEqual((b["status"], b["reasons"][0]["code"]), ("excluded", "quantity_mismatch"))

    def test_all_late_gives_none(self):
        self.assertEqual(self.ev("12_all_late")["recommendation"]["status"], "none")

    def test_ambiguous_date_is_review_not_guess(self):
        b = next(o for o in self.ev("09_ambiguous_date")["offers"] if o["supplier"] == "B")
        self.assertEqual((b["status"], b["fields"]["delivery_date"]["status"]), ("review", "review"))

    def test_qualified_shipping_blocks_firm(self):
        e = self.ev("15_qualified_charges")
        self.assertEqual(e["recommendation"]["status"], "provisional")

    def test_exact_decimal_arithmetic(self):
        e = self.ev("08_price_basis_and_decimal_comma")
        self.assertEqual({o["supplier"]: o["total"] for o in e["offers"]}, {"A": "252.50", "B": "392.50", "C": "1490.00"})

    def test_correction_validation(self):
        for f, v in [("shipping", "abc"), ("shipping", "-5"), ("quantity", "5.5"), ("delivery_date", "03/02/2027"), ("currency", "XYZ"), ("shipping", "1.250")]:
            with self.assertRaises(ValueError, msg=(f, v)):
                parse_correction(f, v)
        self.assertEqual(parse_correction("shipping", "85"), Decimal(85))


class LLM(unittest.TestCase):
    def test_llm_can_only_quote_text_that_exists(self):
        sc = load_scenario(FIXTURES / "13_messy_prose")
        a = sc.quotes[0]  # delivery date missing: "you'd have them by 20 January 2027"
        self.assertEqual(a.fields["delivery_date"].status, MISSING)
        good = llm.fill_gaps(sc.job, a, call=lambda p: json.dumps({"delivery_date": "by 20 January 2027"}))
        self.assertEqual((good.fields["delivery_date"].value, good.fields["delivery_date"].method), (dt.date(2027, 1, 20), "llm"))
        fake = llm.fill_gaps(sc.job, a, call=lambda p: json.dumps({"delivery_date": "by 12 January 2027"}))
        self.assertEqual(fake.fields["delivery_date"].status, MISSING)  # invented text is rejected
        self.assertTrue(any("does not occur" in n for n in fake.fields["delivery_date"].notes))

    def test_llm_cannot_inject_an_unparseable_value(self):
        sc = load_scenario(FIXTURES / "13_messy_prose")
        b = sc.quotes[1]
        out = llm.fill_gaps(sc.job, b, call=lambda p: "not json at all")
        self.assertEqual(out.fields["unit_price"].status, b.fields["unit_price"].status)


if __name__ == "__main__":
    unittest.main()
