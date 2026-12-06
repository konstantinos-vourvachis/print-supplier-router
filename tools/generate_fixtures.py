#!/usr/bin/env python3
"""Generate the synthetic, labelled quote fixtures under fixtures/.

Ground truth is written by hand in SCENARIOS below (what a careful human reads
off each document); it is NOT produced by running the extractor. Per quote:

  truth   what the document states. value -> expected value; None -> the document
          does not state it (extractor must not invent one); "?" -> the document is
          ambiguous/unsupported, the extractor must flag it rather than guess.
  actual  (optional) the real-world values once the buyer has resolved the unknowns
          (e.g. the supplier's real shipping charge). Only used to decide which
          supplier is *really* cheapest, so we can score recommendations.

`decision` is what a correct tool should say from the documents alone:
  firm:<id> | provisional:<id> | review | none.
`actual_best` is the supplier that is really cheapest and eligible once
everything is resolved (null if nobody is eligible).

Requires reportlab (pip install -r requirements-dev.txt). Output is deterministic.
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent / "fixtures"
NAMES = {"A": "Northwind Print", "B": "Brightpress", "C": "Cardinal Graphics"}
ORDER_DATE = "2027-01-04"
PRODUCT = "Business cards, 85x55 mm, 350 gsm silk, 4/4 colour"
QTY = 5000

T = lambda unit, setup, ship, deliv, cur="EUR", qty=QTY: dict(  # noqa: E731
    unit_price=unit, setup_fee=setup, shipping=ship, currency=cur, quantity=qty, delivery_date=deliv)


# ------------------------------------------------------------------ builders
def csv_q(sid, text, truth, actual=None):
    return dict(id=sid, fmt="csv", content=text.strip("\n") + "\n", truth=truth, actual=actual)


def email_q(sid, subject, body, truth, actual=None):
    slug = NAMES[sid].lower().replace(" ", "")
    head = (f"From: {NAMES[sid]} Sales <sales@{slug}.example>\nTo: purchasing@printhub.example\n"
            f"Subject: {subject}\nDate: Fri, 01 Jan 2027 10:12:00 +0000\n\n")
    return dict(id=sid, fmt="email", content=head + body.strip("\n") + "\n", truth=truth, actual=actual)


def pdf_kv(sid, lines, truth, actual=None):
    return dict(id=sid, fmt="pdf", content=dict(kind="kv", lines=lines), truth=truth, actual=actual)


def pdf_table(sid, title, header_rows, row, truth, actual=None, footer=()):
    return dict(id=sid, fmt="pdf", content=dict(kind="table", title=title, header_rows=header_rows, row=row,
                                                footer=list(footer)), truth=truth, actual=actual)


STD_HDR = ["Description", "Qty", "Unit price (EUR)", "Setup (EUR)", "Shipping (EUR)", "Delivery date"]


def kv(title, qty_line, unit, setup, ship, deliv, extra=()):
    return [title, "Item: Business cards 85 x 55 mm, 350 gsm silk, 4/4", qty_line, unit, setup, ship, deliv, *extra]


CSV0 = "Item,Quantity,Unit Price (EUR),Setup Fee (EUR),Shipping (EUR),Delivery Date\n"

SCENARIOS = []


def scenario(sid, title, description, deadline, quotes, decision, actual_best):
    SCENARIOS.append(dict(id=sid, title=title, description=description, deadline=deadline,
                          quotes=quotes, decision=decision, actual_best=actual_best))


# S01 ------------------------------------------------------------ setup fee flip
scenario("01_setup_fee_flip", "Cheapest unit price loses to a setup fee",
         "Northwind has the lowest unit price (€0.0400) but charges a €250 setup fee. Brightpress costs more per card and wins on total.",
         "2027-01-22", [
    csv_q("A", CSV0 + "Business cards 85x55 350gsm,5000,0.0400,250.00,40.00,2027-01-15\n", T("0.0400", "250.00", "40.00", "2027-01-15")),
    email_q("B", "Quote: 5,000 business cards",
            "Hello,\n\nThanks for the enquiry. Our quote for 5,000 pcs:\n\nUnit price: EUR 0.0450 per piece\nNo setup fee.\n"
            "Shipping: EUR 35.00\nDelivery: 18 January 2027\n\nRegards,\nBrightpress Sales",
            T("0.0450", "0.00", "35.00", "2027-01-18")),
    pdf_kv("C", kv("Quotation Q-3310 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0480 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 30.00", "Promised delivery: 2027-01-20", ["All prices exclude VAT."]),
           T("0.0480", "0.00", "30.00", "2027-01-20")),
], "firm:B", "B")

# S02 ------------------------------------------------------------ deadline moves the winner (same quotes, two deadlines)
_S02 = lambda: [  # noqa: E731
    csv_q("A", "Quote Q-7731 - Northwind Print,Valid until 2027-01-03\nQty,Currency,Price per unit,Plate/setup fee,Freight,Promised delivery\n"
               "5000,EUR,€0.0410,€0.00,€45.00,12 Jan 2027\n", T("0.0410", "0.00", "45.00", "2027-01-12")),
    email_q("B", "Re: business cards 5,000",
            "Hi,\n\nWe can print 5,000 business cards at €0.0380 each. The one-off setup fee is €20.00 and shipping is €30.00. "
            "Earliest delivery is 19 January 2027.\n\nBest,\nBrightpress", T("0.0380", "20.00", "30.00", "2027-01-19")),
    pdf_table("C", "Quotation Q-4402 - Cardinal Graphics", [STD_HDR], ["Business cards", "5000", "0.0440", "0.00", "25.00", "2027-01-13"],
              T("0.0440", "0.00", "25.00", "2027-01-13")),
]
scenario("02a_deadline_tight", "Tight deadline: the cheapest supplier is too late",
         "Brightpress is cheapest overall (€240) but delivers on 19 Jan. With a 14 Jan deadline it is excluded and Cardinal wins. Same quotes as 02b.",
         "2027-01-14", _S02(), "firm:C", "C")
scenario("02b_deadline_relaxed", "Relaxed deadline: the winner changes",
         "Same three quotes as 02a, deadline moved to 22 Jan. Brightpress now qualifies and wins. Change the deadline in the UI to flip between the two.",
         "2027-01-22", _S02(), "firm:B", "B")

# S03 ------------------------------------------------------------ missing shipping, could win
scenario("03_missing_shipping_could_win", "Shipping not stated: the cheaper-looking offer stays unknown",
         "Brightpress's quote has no shipping line. It is NOT treated as free: its known cost (€200) is below Northwind's total (€270), so the recommendation is provisional until shipping is entered. Try entering €85 (the real figure).",
         "2027-01-22", [
    csv_q("A", CSV0 + "Business cards,5000,0.0420,0.00,60.00,2027-01-15\n", T("0.0420", "0.00", "60.00", "2027-01-15")),
    email_q("B", "Quote 5,000 business cards",
            "Hello,\n\nHere is our price for the 5,000 cards:\n\nUnit price: EUR 0.0400 per piece\nSetup fee: EUR 0.00\n"
            "Delivery: 16 January 2027\n\nPlease send us the delivery address and we will confirm.\n\nBrightpress",
            T("0.0400", "0.00", None, "2027-01-16"), actual=dict(shipping="85.00")),
    pdf_kv("C", kv("Quotation Q-3311 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0470 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 40.00", "Promised delivery: 2027-01-18"), T("0.0470", "0.00", "40.00", "2027-01-18")),
], "provisional:A", "A")

# S04 ------------------------------------------------------------ missing shipping, cannot win
scenario("04_missing_shipping_cannot_win", "Shipping 'TBC': cannot win even if shipping were free",
         "Brightpress writes shipping 'TBC'. Even at €0 shipping its total (€250) is above Northwind's (€230), so it cannot win and the recommendation is firm.",
         "2027-01-22", [
    email_q("A", "Your enquiry - business cards",
            "Dear buyer,\n\nQuotation for 5,000 pcs business cards:\n\nUnit price: EUR 0.0400 per piece\nSetup fee: EUR 0.00\n"
            "Shipping: EUR 30.00\nDelivery: 17 January 2027\n\nKind regards,\nNorthwind Print", T("0.0400", "0.00", "30.00", "2027-01-17")),
    csv_q("B", CSV0 + "Business cards,5000,0.0500,0.00,TBC,2027-01-16\n", T("0.0500", "0.00", None, "2027-01-16"), actual=dict(shipping="40.00")),
    pdf_kv("C", kv("Quotation Q-4403 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0440 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 25.00", "Promised delivery: 2027-01-18"), T("0.0440", "0.00", "25.00", "2027-01-18")),
], "firm:A", "A")

# S05 ------------------------------------------------------------ foreign currency
scenario("05_foreign_currency", "USD quote is flagged, not converted",
         "Brightpress quotes in USD with a $300 setup fee. The first version only compares EUR, so it is flagged for review instead of being compared. A naive unit-price baseline compares $0.0450 to €0.0460 as if they were the same unit.",
         "2027-01-22", [
    csv_q("A", "Quote Q-7740 - Northwind Print,Valid until 2027-01-03\nQty,Currency,Price per unit,Plate/setup fee,Freight,Promised delivery\n"
               "5000,EUR,€0.0460,€0.00,€35.00,18 Jan 2027\n", T("0.0460", "0.00", "35.00", "2027-01-18")),
    email_q("B", "Quote",
            "Hi,\n\nWe quote 5,000 business cards at $0.0450 each, setup fee $300.00, shipping $30.00. Delivery by 17 January 2027.\n\nBrightpress Inc.",
            T("0.0450", "300.00", "30.00", "2027-01-17", cur="USD"),
            actual=dict(unit_price="0.0414", setup_fee="276.00", shipping="27.60", currency="EUR")),
    pdf_kv("C", kv("Quotation Q-4410 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0490 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 28.00", "Promised delivery: 2027-01-19"), T("0.0490", "0.00", "28.00", "2027-01-19")),
], "provisional:A", "A")

# S06 ------------------------------------------------------------ late cheapest
scenario("06_late_cheapest", "Cheapest offer misses the deadline",
         "Northwind is cheapest in total and per unit but promises delivery on 21 Jan; the deadline is 15 Jan.",
         "2027-01-15", [
    pdf_kv("A", kv("Quotation Q-1001 - Northwind Print", "Quantity: 5,000 pcs", "Unit price: EUR 0.0390 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 40.00", "Promised delivery: 2027-01-21"), T("0.0390", "0.00", "40.00", "2027-01-21")),
    csv_q("B", CSV0 + "Business cards,5000,0.0430,0.00,30.00,2027-01-14\n", T("0.0430", "0.00", "30.00", "2027-01-14")),
    email_q("C", "Business cards offer",
            "Hello,\n\nWe can print 5,000 business cards at €0.0460 each, no setup fee, shipping €25.00. We deliver by 12 January 2027.\n\nCardinal Graphics",
            T("0.0460", "0.00", "25.00", "2027-01-12")),
], "firm:B", "B")

# S07 ------------------------------------------------------------ quantity mismatch
scenario("07_quantity_mismatch", "Cheapest offer is for the wrong quantity",
         "Brightpress's €0.0360 price is for 2,500 cards only. Northwind's CSV has several quantity tiers; the 5,000 row is used.",
         "2027-01-22", [
    csv_q("A", "Qty,Unit price,Setup fee,Shipping,Delivery date,Currency\n"
               "1000,0.0600,40.00,20.00,2027-01-12,EUR\n2500,0.0500,40.00,28.00,2027-01-14,EUR\n5000,0.0440,0.00,35.00,2027-01-18,EUR\n",
          T("0.0440", "0.00", "35.00", "2027-01-18")),
    email_q("B", "Offer",
            "Hi,\n\nWe can offer 2,500 business cards at €0.0360 each; setup €0, shipping €20. Delivery 14 January 2027.\n"
            "Unfortunately we have no capacity for a 5,000 run this month.\n\nBrightpress",
            T("0.0360", "0.00", "20.00", "2027-01-14", qty=2500)),
    pdf_kv("C", kv("Quotation Q-4420 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0420 per piece",
                   "Setup fee: EUR 40.00", "Shipping: EUR 30.00", "Promised delivery: 2027-01-19"), T("0.0420", "40.00", "30.00", "2027-01-19")),
], "firm:A", "A")

# S08 ------------------------------------------------------------ per-1000 pricing and decimal commas
scenario("08_price_basis_and_decimal_comma", "Per-1,000 pricing, decimal commas and a big setup fee",
         "Three different price conventions: €44.00 per 1,000 in a semicolon CSV with decimal commas; €48.50 per 1,000 in an email; '0,0420 € each' with a €1.250,00 setup fee in a PDF. The lowest unit price (Cardinal) is the most expensive total.",
         "2027-01-22", [
    csv_q("A", "Quantity;Price per 1000 (EUR);Setup fee;Shipping;Delivery date\n5000;44,00;0,00;32,50;18/01/2027\n",
          T("0.0440", "0.00", "32.50", "2027-01-18")),
    email_q("B", "Quote for business cards",
            "Hello,\n\nQuantity: 5,000\nPrice: €48.50 per 1,000 cards\nSetup: €120\nShipping: EUR 30\nDelivery: Jan 19, 2027\n\nBrightpress",
            T("0.0485", "120.00", "30.00", "2027-01-19")),
    pdf_kv("C", kv("Angebot Q-4431 - Cardinal Graphics", "Quantity: 5.000 pcs", "Unit price: 0,0420 € each",
                   "Setup fee: 1.250,00 €", "Shipping: 30,00 €", "Delivery date: 20.01.2027"), T("0.0420", "1250.00", "30.00", "2027-01-20")),
], "firm:A", "A")

# S09 ------------------------------------------------------------ ambiguous date
scenario("09_ambiguous_date", "03/02/2027: day-first or month-first?",
         "Brightpress writes its delivery date as 03/02/2027, which is 3 Feb or 2 Mar. Both are after the deadline, but the tool does not guess; it flags the date and the offer stays in review.",
         "2027-01-22", [
    csv_q("A", CSV0 + "Business cards,5000,0.0450,0.00,35.00,2027-01-18\n", T("0.0450", "0.00", "35.00", "2027-01-18")),
    email_q("B", "Quote", "Hello,\n\nUnit price: €0.0410 each\nSetup fee: €0.00\nShipping: €30.00\nQuantity: 5,000 pcs\nDelivery date: 03/02/2027\n\nBrightpress",
            T("0.0410", "0.00", "30.00", "?"), actual=dict(delivery_date="2027-02-03")),
    pdf_table("C", "Quotation Q-4440 - Cardinal Graphics", [STD_HDR], ["Business cards", "5000", "0.0470", "0.00", "28.00", "2027-01-20"],
              T("0.0470", "0.00", "28.00", "2027-01-20")),
], "provisional:A", "A")

# S10 ------------------------------------------------------------ relative lead time
scenario("10_lead_time_relative", "Lead times instead of dates",
         "Northwind says '10 working days from order confirmation' (computed from the 4 Jan order date = 18 Jan, exactly on the deadline). Brightpress counts from artwork approval, which has no date, so it is flagged.",
         "2027-01-18", [
    email_q("A", "Quote", "Hello,\n\nUnit price: EUR 0.0440 per piece\nSetup fee: EUR 0.00\nShipping: EUR 30.00\nQuantity: 5,000 pcs\n"
                          "Lead time: 10 working days from order confirmation\n\nNorthwind Print", T("0.0440", "0.00", "30.00", "2027-01-18")),
    pdf_kv("B", kv("Quotation Q-2210 - Brightpress", "Quantity: 5,000 pcs", "Unit price: EUR 0.0400 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 30.00", "Lead time: 12 working days after artwork approval"),
           T("0.0400", "0.00", "30.00", "?"), actual=dict(delivery_date="2027-01-20")),
    csv_q("C", CSV0 + "Business cards,5000,0.0470,0.00,28.00,2027-01-15\n", T("0.0470", "0.00", "28.00", "2027-01-15")),
], "provisional:A", "A")

# S11 ------------------------------------------------------------ easy case
scenario("11_plain_cheapest_wins", "Easy case: cheapest unit price is also cheapest total",
         "Nothing tricky. The baseline and the tool agree.",
         "2027-01-22", [
    email_q("A", "Quote", "Hello,\n\nQuantity: 5,000 pcs\nUnit price: EUR 0.0410 per piece\nSetup fee: EUR 0.00\nShipping: EUR 30.00\nDelivery: 16 January 2027\n\nNorthwind Print",
            T("0.0410", "0.00", "30.00", "2027-01-16")),
    csv_q("B", CSV0 + "Business cards,5000,0.0450,0.00,30.00,2027-01-15\n", T("0.0450", "0.00", "30.00", "2027-01-15")),
    pdf_kv("C", kv("Quotation Q-4450 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0470 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 30.00", "Promised delivery: 2027-01-18"), T("0.0470", "0.00", "30.00", "2027-01-18")),
], "firm:A", "A")

# S12 ------------------------------------------------------------ nobody eligible
scenario("12_all_late", "Every offer misses the deadline",
         "Deadline 10 Jan; the earliest promise is 14 Jan. The correct output is 'no eligible offer', not the cheapest of a bad bunch.",
         "2027-01-10", [
    csv_q("A", CSV0 + "Business cards,5000,0.0420,0.00,30.00,2027-01-15\n", T("0.0420", "0.00", "30.00", "2027-01-15")),
    email_q("B", "Quote", "Hello,\n\nQuantity: 5,000 pcs\nUnit price: EUR 0.0440 per piece\nSetup fee: EUR 0.00\nShipping: EUR 30.00\nDelivery: 14 January 2027\n\nBrightpress",
            T("0.0440", "0.00", "30.00", "2027-01-14")),
    pdf_kv("C", kv("Quotation Q-4460 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0460 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 30.00", "Promised delivery: 2027-01-18"), T("0.0460", "0.00", "30.00", "2027-01-18")),
], "none", None)

# S13 ------------------------------------------------------------ messy prose
scenario("13_messy_prose", "Free-form emails, a withdrawn price and an all-in PDF quote",
         "Northwind writes prose with a quoted reply underneath. Brightpress mentions an earlier, withdrawn price (€0.0390) before the real one (€0.0450). Cardinal only gives one all-in price, so no unit price, setup or shipping can be read.",
         "2027-01-22", [
    email_q("A", "Re: quote request",
            "Hi,\n\nHappy to quote. We can do 5,000 cards at €0.0460 each, setup is free, shipping €35 and you'd have them by 20 January 2027.\n\n"
            "On Sat, Jan 2, 2027 you wrote:\n> Please quote 5,000 business cards, price target €0.0400 each, delivery before 15 January\n",
            T("0.0460", "0.00", "35.00", "2027-01-20")),
    email_q("B", "Updated quote",
            "Hello,\n\nFollowing up on our earlier offer of €0.0390 each (now withdrawn), the revised price is €0.0450 each for 5,000 pieces. "
            "Setup €0.00, shipping €32.00, delivery 19 January 2027.\n\nBrightpress",
            T("0.0450", "0.00", "32.00", "2027-01-19")),
    pdf_kv("C", ["Quotation Q-5521 - Cardinal Graphics", "Item: Business cards 85 x 55 mm, 350 gsm silk, 4/4",
                 "Price for 5,000 business cards, all-in (printing, setup and delivery): €262.00", "Delivery date: 2027-01-19"],
           T(None, None, None, "2027-01-19"), actual=dict(unit_price="0.0524", setup_fee="0.00", shipping="0.00")),
], "provisional:B", "B")

# S14 ------------------------------------------------------------ wrapped PDF table header
scenario("14_wrapped_pdf_table", "PDF table with a two-line header",
         "Brightpress's PDF has a table whose header wraps onto two lines ('Unit' / 'price'). Everything is stated clearly to a human reader; whether the tool can read it is a layout test.",
         "2027-01-22", [
    csv_q("A", CSV0 + "Business cards,5000,0.0420,0.00,30.00,2027-01-17\n", T("0.0420", "0.00", "30.00", "2027-01-17")),
    pdf_table("B", "Quotation Q-2230 - Brightpress",
              [["Item", "Qty", "Unit", "Setup", "Shipping", "Delivery"], ["", "", "price", "fee", "charge", "date"]],
              ["Business cards", "5000", "0.0390", "0.00", "30.00", "2027-01-16"], T("0.0390", "0.00", "30.00", "2027-01-16"),
              footer=["Prices in EUR, excluding VAT."]),
    email_q("C", "Quote", "Hello,\n\nQuantity: 5,000 pcs\nUnit price: EUR 0.0460 per piece\nSetup fee: EUR 0.00\nShipping: EUR 28.00\nDelivery: 18 January 2027\n\nCardinal Graphics",
            T("0.0460", "0.00", "28.00", "2027-01-18")),
], "firm:B", "B")

# S15 ------------------------------------------------------------ qualified charges (added after probing found a silent error)
scenario("15_qualified_charges", "Shipping quoted per carton, not as a flat fee",
         "Brightpress writes 'Shipping: EUR 12.00 per carton (5 cartons)', i.e. EUR 60, not EUR 12. Read as a flat fee it looks cheapest (EUR 212 vs EUR 255); the true total is EUR 260. This fixture was added after ad-hoc probing found the extractor reading such amounts as flat fees.",
         "2027-01-22", [
    csv_q("A", CSV0 + "Business cards,5000,0.0450,0.00,30.00,2027-01-18\n", T("0.0450", "0.00", "30.00", "2027-01-18")),
    email_q("B", "Quote", "Hello,\n\nQuantity: 5,000 pcs\nUnit price: EUR 0.0400 per piece\nSetup fee: EUR 0.00\nShipping: EUR 12.00 per carton (5 cartons)\n"
                          "Delivery: 16 January 2027\n\nBrightpress", T("0.0400", "0.00", "?", "2027-01-16"), actual=dict(shipping="60.00")),
    pdf_kv("C", kv("Quotation Q-4470 - Cardinal Graphics", "Quantity: 5,000 pcs", "Unit price: EUR 0.0470 per piece",
                   "Setup fee: EUR 0.00", "Shipping: EUR 30.00", "Promised delivery: 2027-01-18"), T("0.0470", "0.00", "30.00", "2027-01-18")),
], "provisional:A", "A")


# ------------------------------------------------------------------- PDF writer
def write_pdf(path: Path, content: dict):
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    c.setTitle("Quotation")
    w, h = A4
    y = h - 60
    if content["kind"] == "kv":
        c.setFont("Helvetica-Bold", 14)
        c.drawString(50, y, content["lines"][0])
        y -= 34
        c.setFont("Helvetica", 11)
        for ln in content["lines"][1:]:
            c.drawString(50, y, ln)
            y -= 20
    else:
        c.setFont("Helvetica-Bold", 14)
        c.drawString(50, y, content["title"])
        y -= 40
        xs = [50, 150, 200, 300, 380, 460]
        c.setFont("Helvetica-Bold", 10)
        for hr in content["header_rows"]:
            for x, cell in zip(xs, hr):
                c.drawString(x, y, cell)
            y -= 16
        c.setFont("Helvetica", 10)
        y -= 4
        for x, cell in zip(xs, content["row"]):
            c.drawString(x, y, cell)
        y -= 30
        for ln in content.get("footer", []):
            c.drawString(50, y, ln)
            y -= 16
    c.showPage()
    c.save()


# ----------------------------------------------------------------- oracle
def d(x):
    return Decimal(x)


def oracle(sc):
    """Independent check of the hand-written `actual_best` using real-world values."""
    dl = dt.date.fromisoformat(sc["deadline"])
    best, totals = None, {}
    for q in sc["quotes"]:
        t = {k: v for k, v in q["truth"].items()}
        for k, v in (q["actual"] or {}).items():
            t[k] = v
        if any(v in (None, "?") for v in t.values()):
            raise SystemExit(f"{sc['id']}/{q['id']}: oracle needs full actual values, got {t}")
        ok = (t["quantity"] == QTY and t["currency"] == "EUR" and dt.date.fromisoformat(t["delivery_date"]) <= dl)
        total = QTY * d(t["unit_price"]) + d(t["setup_fee"]) + d(t["shipping"])
        totals[q["id"]] = dict(total=str(total.quantize(Decimal("0.01"))), eligible=ok)
        if ok and (best is None or total < best[0]):
            best = (total, q["id"])
    return (best[1] if best else None), totals


def main():
    if ROOT.exists():
        shutil.rmtree(ROOT)
    for sc in SCENARIOS:
        got, totals = oracle(sc)
        assert got == sc["actual_best"], f"{sc['id']}: oracle says {got}, label says {sc['actual_best']}"
        sd = ROOT / sc["id"]
        (sd / "quotes").mkdir(parents=True)
        files = []
        for q in sc["quotes"]:
            ext = {"csv": "csv", "email": "txt", "pdf": "pdf"}[q["fmt"]]
            rel = f"quotes/{q['id'].lower()}_{NAMES[q['id']].lower().replace(' ', '_')}.{ext}"
            p = sd / rel
            if q["fmt"] == "pdf":
                write_pdf(p, q["content"])
            else:
                p.write_text(q["content"], encoding="utf-8")
            files.append(dict(id=q["id"], name=NAMES[q["id"]], file=rel))
        job = dict(id=sc["id"], title=sc["title"], description=sc["description"], product=PRODUCT, quantity=QTY,
                   currency="EUR", order_date=ORDER_DATE, deadline=sc["deadline"], quotes=files)
        (sd / "job.json").write_text(json.dumps(job, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        exp = dict(decision=sc["decision"], actual_best=sc["actual_best"],
                   quotes={q["id"]: dict(format=q["fmt"], fields=q["truth"], actual_total=totals[q["id"]]["total"],
                                         actual_eligible=totals[q["id"]]["eligible"]) for q in sc["quotes"]})
        (sd / "expected.json").write_text(json.dumps(exp, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(SCENARIOS)} scenarios, {sum(len(s['quotes']) for s in SCENARIOS)} quotes to {ROOT}")


if __name__ == "__main__":
    main()
