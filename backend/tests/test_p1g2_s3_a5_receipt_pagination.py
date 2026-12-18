"""P1G2 S3 follow-up: the A5 operational receipt must not spill a four-item sale onto a second sheet.

Reported on a real print (Microsoft Print To PDF): a four-item A5 receipt put its totals, payment block and footer on page 2 and
left most of that page blank. Measured here in Chromium with the printed content box (A5 portrait, 10 mm margins = 128 x 190 mm):
the receipt needed about 958 px against 718 px available.

Pinned here:
* the four-item receipt prints on ONE A5 portrait sheet, with real headroom (font engines differ by roughly a row between Chromium
  on Linux and Chrome on Windows, so "barely fits" is not accepted);
* every amount, tax label and required string is still on the printed page (checked in the PDF text, not only in the HTML);
* the fix is A5 only: the 80 mm slip is byte-identical to the S3 commit and the A5 markup differs only by one wrapper div around the
  totals group (checked on a deterministic synthetic bill, so no amount, label or required text can have changed);
* when a bill really is too long for one sheet, a line is never cut in half and the totals, payment block and footer stay together.

Not covered: real paper, real printer drivers and Windows fonts (see the implementation report).
"""
import io
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_p1g2_s3_receipt_identity import _money, _post_bill, env, printed, visible  # noqa: E402,F401  (fixture and helpers reused)

PX_PER_MM = 96 / 25.4
USABLE_MM = (128, 190)                 # A5 portrait minus 10 mm margins
MIN_HEADROOM_PX = 40                   # about one extra row plus a safety margin for font-engine differences

# S3 commit 0f132e5 output for the deterministic synthetic bill in _synthetic_bill() (see the implementation report).
# Re-pinned for the Other payment-reference wrap CSS; markup/amounts/labels are unchanged.
S3_80MM_HTML_SHA256 = "73d9a5e3138204e3bb15fff9234d38ebc758b7446172f63971e05f58ea20e689"
S3_A5_MARKUP_AFTER_STYLE_SHA256 = "f859a664e20f4375aa3b255db70e510b1fe8e205bdd773af11cad8ef2e16c658"


def _browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    manager = sync_api.sync_playwright().start()
    try:
        return manager, manager.chromium.launch()
    except Exception as exc:  # browser not installed on this machine
        manager.stop()
        pytest.skip(f"Chromium not available: {exc}")


def _pdf(html):
    """Chromium print-to-PDF honouring the page's own @page rule, like Print > Save as PDF."""
    from pypdf import PdfReader

    manager, browser = _browser()
    try:
        page = browser.new_page()
        page.set_content(html)
        data = page.pdf(prefer_css_page_size=True, print_background=True)
    finally:
        browser.close()
        manager.stop()
    reader = PdfReader(io.BytesIO(data))
    sizes = [(float(p.mediabox.width) * 25.4 / 72, float(p.mediabox.height) * 25.4 / 72) for p in reader.pages]
    texts = [re.sub(r"\s+", " ", p.extract_text()).replace("₹ ", "₹") for p in reader.pages]
    return texts, sizes


def _content_px(html):
    """Height of the printed content (print media, 128 mm wide) in CSS px."""
    manager, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": round(USABLE_MM[0] * PX_PER_MM), "height": 900})
        page.emulate_media(media="print")
        page.set_content(html)
        return page.evaluate("document.querySelector('.paper').getBoundingClientRect().height")
    finally:
        browser.close()
        manager.stop()


def _synthetic_bill(line_count=4):
    """Deterministic bill (no database, no clock). Four lines reproduce the reported receipt; more lines repeat the same four."""
    sys.path.insert(0, str(BACKEND))

    def line(i, product, hsn, qty, unit, price, discount, rate):
        gross = qty * price // 1000 - discount
        taxable = gross * 10000 // (10000 + rate) if rate else gross
        tax = gross - taxable
        return {"id": i, "item_id": i, "product": product, "hsn": hsn, "qty_milli": qty, "unit": unit, "unit_price": price,
                "discount": discount, "taxable": taxable, "gst_rate_bp": rate, "cgst": tax // 2, "sgst": tax - tax // 2,
                "igst": 0, "line_total": gross, "returned_qty_milli": 0}

    base = [("Rice & Wheat <test>", "1006", 1500, "kg", 10500, 500), ("Soap", "3401", 1000, "pc", 5900, 1800),
            ("Pen", "9608", 3000, "PC", 2000, 1800), ("Tea", "0902", 500, "box", 10000, 0)]
    lines = [line(n + 1, *base[n % 4][:1], *base[n % 4][1:5], 0, base[n % 4][5]) for n in range(line_count)]
    net = 32700 if line_count == 4 else sum(x["line_total"] for x in lines)
    bill = {"voided": False, "status": "posted", "invoice_no": "1003", "bill_at": "2026-12-10 14:49:15", "customer_id": None,
            "cashier_id": 1, "taxable": sum(x["taxable"] for x in lines), "cgst": sum(x["cgst"] for x in lines),
            "sgst": sum(x["sgst"] for x in lines), "igst": 0, "round_off": 50 if line_count == 4 else 0, "net_total": net,
            "credit_due": 0, "change_due": 500, "lines": lines,
            "payments": [{"mode": "cash", "amount": net, "tendered": net + 500, "change": 500}]}
    identity = {"name": "Dummy Mart", "tagline": "Fresh every day", "address": "1 Test Road\nTestville 000000",
                "phone": "0361-000000", "return_text": ""}
    return bill, identity


def _sha(text):
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------- the reported case ----------
def test_four_item_a5_receipt_prints_on_one_a5_portrait_sheet(env):
    texts, sizes = _pdf(printed(env, env["bills"]["multi"], "a5"))
    assert len(texts) == 1, f"spilled onto {len(texts)} sheets; page 2 starts with: {texts[1][:80] if len(texts) > 1 else ''}"
    assert abs(sizes[0][0] - 148) < 1 and abs(sizes[0][1] - 210) < 1, sizes


def test_four_item_a5_receipt_has_real_headroom(env):
    height = _content_px(printed(env, env["bills"]["multi"], "a5"))
    available = USABLE_MM[1] * PX_PER_MM
    assert height <= available - MIN_HEADROOM_PX, f"content {height:.0f}px of {available:.0f}px available"


def test_four_item_receipt_with_a_line_discount_and_a_customer_still_fits_one_sheet(env):
    ids = env["ids"]
    bill = _post_bill(env["client"], [
        {"item_id": ids["rice"], "qty_milli": 1500, "unit_price": 10575, "discount_bp": 500},
        {"item_id": ids["soap"], "qty_milli": 1000}, {"item_id": ids["pen"], "qty_milli": 3000},
        {"item_id": ids["tea"], "qty_milli": 500}])
    html = printed(env, bill, "a5")
    assert "<span>Discount</span>" in html                       # the extra Discount row is present
    texts, _ = _pdf(html)
    assert len(texts) == 1


def test_every_amount_label_and_required_string_is_on_the_printed_page(env):
    bill = env["bills"]["multi"]
    texts, _ = _pdf(printed(env, bill, "a5"))
    page = " ".join(texts)
    expected = ["Dummy Mart", "Fresh every day", "1 Test Road", "Testville 000000", "Phone: 0361-000000", "SALES RECEIPT",
                "Operational copy from the saved sale", "Bill no.", "Date", "Customer", "Cashier ID", "Walk-in customer",
                "Payment", "cash", "Thank you for shopping at Dummy Mart", "E. & O.E.", "Operational copy · not a GST tax-invoice format"]
    for line in bill["lines"]:
        qty = f"{line['qty_milli'] // 1000}.{line['qty_milli'] % 1000:03d}"
        expected += [line["product"].replace("&amp;", "&"), f"HSN {line['hsn']}", f"{qty} {line['unit']}", f"{_money(line['line_total'])}"]
        for label, field in (("Unit", "unit_price"), ("Discount", "discount"), ("Taxable", "taxable"), ("CGST", "cgst"),
                             ("SGST", "sgst"), ("IGST", "igst")):
            expected.append(f"{label} {_money(line[field])}")
    for label, field in (("Taxable", "taxable"), ("CGST", "cgst"), ("SGST", "sgst"), ("IGST", "igst"), ("Round off", "round_off"),
                         ("Bill total", "net_total"), ("Credit given on this sale", "credit_due"), ("Change", "change_due")):
        expected.append(f"{label} {_money(bill[field])}")
    pay = bill["payments"][0]
    expected += [f"cash {_money(pay['amount'])}", f"Cash received {_money(pay['tendered'])} · Change {_money(pay['change'])}"]
    missing = [text for text in expected if text not in page]
    assert not missing, missing
    assert page.count("NOT A TAX INVOICE") == 1


# ---------- scope: CSS only, A5 only ----------
def test_a5_markup_differs_from_s3_only_by_the_totals_group_wrapper():
    """The only markup change is div.receipt-end around the totals, payment, return text and footer (A5 only).

    Stripping exactly those two tags must give back the S3 markup byte for byte, so no amount, label or required string moved.
    """
    from app.services import receipt_render

    bill, identity = _synthetic_bill()
    after_style = receipt_render.render_posted_bill(bill, "a5", identity).split("</style>", 1)[1]
    assert after_style.count('<div class="receipt-end">') == 1 and after_style.count("</footer></div></main>") == 1
    assert after_style.index('<div class="receipt-end"><section class="amounts">') < after_style.index("</footer></div>")
    restored = after_style.replace('<div class="receipt-end">', "", 1).replace("</footer></div></main>", "</footer></main>", 1)
    assert _sha(restored) == S3_A5_MARKUP_AFTER_STYLE_SHA256
    assert "receipt-end" not in receipt_render.render_posted_bill(bill, "80mm", identity)


def test_80mm_slip_is_pinned_to_the_s3_markup_plus_other_reference_wrap():
    from app.services import receipt_render

    bill, identity = _synthetic_bill()
    assert _sha(receipt_render.render_posted_bill(bill, "80mm", identity)) == S3_80MM_HTML_SHA256


def test_a5_page_rule_and_paper_width_are_unchanged(env):
    html = printed(env, env["bills"]["multi"], "a5")
    assert "@page{size:A5 portrait;margin:10mm}" in html and ".paper{width:128mm" in html


# ---------- a bill that really needs more than one sheet must break cleanly ----------
def _pdf_texts(htmls):
    """Print several documents to PDF in one browser session; returns [(texts, sizes)]."""
    from pypdf import PdfReader

    manager, browser = _browser()
    try:
        page = browser.new_page()
        out = []
        for html in htmls:
            page.set_content(html)
            reader = PdfReader(io.BytesIO(page.pdf(prefer_css_page_size=True, print_background=True)))
            out.append(([re.sub(r"\s+", " ", p.extract_text()).replace("₹ ", "₹") for p in reader.pages],
                        [(float(p.mediabox.width) * 25.4 / 72, float(p.mediabox.height) * 25.4 / 72) for p in reader.pages]))
        return out
    finally:
        browser.close()
        manager.stop()


def _sheet_problems(bill, texts, sizes):
    """Everything a long receipt must satisfy: A5 portrait sheets, no half lines, no blank sheet, totals group on ONE sheet."""
    problems = []
    if not all(abs(w - 148) < 1 and abs(h - 210) < 1 for w, h in sizes):
        problems.append(f"not A5 portrait {sizes}")
    for index, text in enumerate(texts):
        if text.count("HSN ") != text.count("Unit ₹"):
            problems.append(f"sheet {index + 1} has a line cut in half ({text.count('HSN ')} HSN rows, {text.count('Unit ₹')} cell rows)")
        if text.strip() == "":
            problems.append(f"sheet {index + 1} is blank")
    markers = [f"Taxable {_money(bill['taxable'])}", f"CGST {_money(bill['cgst'])}", f"SGST {_money(bill['sgst'])}", "Round off",
               "Bill total", "Credit given on this sale", "Change ₹", "Payment", "Thank you for shopping at"]
    holders = {i for i, text in enumerate(texts) for marker in markers if marker in text}
    if len(holders) != 1:
        problems.append(f"totals/payment/footer split across sheets {sorted(holders)}")
    elif not all(marker in texts[next(iter(holders))] for marker in markers):
        problems.append("a totals marker is missing from the totals sheet")
    return problems


def test_a_long_bill_never_cuts_a_line_or_splits_the_totals_for_any_line_count():
    """Sweeps 5 to 16 lines (one page-boundary position per count)."""
    from app.services import receipt_render

    counts = list(range(5, 17))
    bills = [_synthetic_bill(n) for n in counts]
    results = _pdf_texts([receipt_render.render_posted_bill(bill, "a5", identity) for bill, identity in bills])
    problems = [(n, issue) for n, (bill, _identity), (texts, sizes) in zip(counts, bills, results)
                for issue in _sheet_problems(bill, texts, sizes)]
    assert not problems, problems


def test_totals_stay_whole_wherever_the_page_boundary_falls():
    """Moves the page boundary through the totals block instead of hoping to hit it.

    A single boundary position per line count passed on Linux and still split the totals on Windows (7 lines), because the
    outcome depends on exactly where the boundary lands, which differs between font engines. Here a spacer of 0 to 120 px is
    put above the receipt (6 px steps, 5 to 8 lines), so every part of the totals/payment/footer block meets the page end.
    """
    from app.services import receipt_render

    cases, htmls = [], []
    for n in range(5, 9):
        bill, identity = _synthetic_bill(n)
        base = receipt_render.render_posted_bill(bill, "a5", identity)
        assert base.count('<main class="paper">') == 1
        for offset in range(0, 121, 6):
            cases.append((n, offset, bill))
            htmls.append(base.replace('<main class="paper">', f'<main class="paper" style="padding-top:{offset}px">', 1))
    problems = [(n, offset, issue) for (n, offset, bill), (texts, sizes) in zip(cases, _pdf_texts(htmls))
                for issue in _sheet_problems(bill, texts, sizes)]
    assert not problems, f"{len(problems)} failing positions of {len(cases)}; first: {problems[:5]}"


def test_a_long_unbroken_payment_reference_wraps_inside_both_receipt_widths():
    from app.services import receipt_render

    bill, identity = _synthetic_bill(1)
    bill["payments"] = [{"mode": "other", "amount": bill["net_total"], "ref": "R" * 100,
                         "tendered": None, "change": None}]
    for print_format, paper_mm in (("80mm", 74), ("a5", 128)):
        html = receipt_render.render_posted_bill(bill, print_format, identity)
        assert ".payment-row small{grid-column:1/-1;overflow-wrap:anywhere}" in html, print_format
        manager, browser = _browser()
        try:
            page = browser.new_page(viewport={"width": round(paper_mm * PX_PER_MM), "height": 900})
            page.emulate_media(media="print")
            page.set_content(html)
            metrics = page.evaluate("""() => {
                const paper = document.querySelector('.paper').getBoundingClientRect();
                const ref = document.querySelector('.payment-row small').getBoundingClientRect();
                return { paperRight: paper.right, refRight: ref.right,
                         scrollOverflow: document.documentElement.scrollWidth - window.innerWidth };
            }""")
        finally:
            browser.close()
            manager.stop()
        assert metrics["refRight"] <= metrics["paperRight"] + 1, (print_format, metrics)
        assert metrics["scrollOverflow"] <= 0, (print_format, metrics)


# ---------- the new per-line cell row must survive big amounts and long names ----------
def test_large_amounts_and_an_unbroken_long_product_name_do_not_overflow_the_a5_sheet():
    from app.services import receipt_render

    bill, identity = _synthetic_bill(4)
    for line in bill["lines"]:
        line.update(unit_price=123456789, discount=123456789, taxable=123456789, cgst=123456789, sgst=123456789, igst=123456789,
                    line_total=123456789)
    bill["lines"][0]["product"] = "N" * 150
    html = receipt_render.render_posted_bill(bill, "a5", identity)
    manager, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": round(USABLE_MM[0] * PX_PER_MM), "height": 900})
        page.emulate_media(media="print")
        page.set_content(html)
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        cells_inside = page.evaluate("""() => [...document.querySelectorAll('.line-breakdown span')]
            .every(e => e.getBoundingClientRect().right <= document.querySelector('.paper').getBoundingClientRect().right + 1)""")
    finally:
        browser.close()
        manager.stop()
    assert overflow <= 0 and cells_inside
    texts, sizes = _pdf(html)
    assert all(abs(w - 148) < 1 and abs(h - 210) < 1 for w, h in sizes)
    assert all(text.count("HSN ") == text.count("Unit ₹") for text in texts)       # no line is cut in half
    assert " ".join(texts).count(_money(123456789)) >= 4 * 7             # six cells and the line total on each of the four lines
