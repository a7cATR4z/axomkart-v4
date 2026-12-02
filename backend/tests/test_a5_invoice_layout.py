"""A5 GST tax invoice, layout checks: written before the code (design v3, tests 32-35).

Test 32 is static and runs everywhere. Tests 33-35 need a browser: Playwright is test-time only (never in
requirements.txt) and they skip when Playwright or pypdf is absent, so each adds one to the skipped count there.
Measurements use the printed A5 landscape content box (194 mm wide, 132 mm high at 96 px per inch).
"""
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from test_a5_invoice import (  # noqa: E402,F401  (env is a fixture)
    _allow_bill_line_edits, _exec, _sell, _set_setting, env, get_invoice,
)
from app.services.receipt_render import _money  # noqa: E402

CONTENT_PX = 194 / 25.4 * 96          # 733.23 px


def _rules(html):
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return css, [(sel.strip(), body) for sel, body in re.findall(r"([^{}@]+)\{([^{}]*)\}", css)]


# ---------- 32. static CSS ----------
def test_static_css_rules_for_print(env):
    html, _ = get_invoice(env, env["bills"]["plain"])
    css, rules = _rules(html)
    compact = re.sub(r"\s+", "", css)
    assert re.search(r"@page\{[^}]*size:A5landscape", compact)
    sizes = {sel: float(m.group(1)) for sel, body in rules
             if (m := re.search(r"(?:^|;)(?:font:|font-size:)(\d+(?:\.\d+)?)px", re.sub(r"\s+", "", body)))}
    assert sizes["body"] >= 9, sizes                       # item rows are printed at 9 px (6.75 pt) or larger
    assert sizes[".hsn th,.hsn td"] >= 8, sizes            # HSN summary at 8 px (6 pt) or larger
    assert "thead{display:table-header-group" in compact or "thead{display:table-header-group;" in compact
    assert "break-inside:avoid" in compact
    assert "--ax-green:#176B45" in compact and "--ax-lime:#A6CE39" in compact
    for selector, body in rules:
        if re.search(r"footer|declaration|signat", selector, re.I):
            flat = re.sub(r"\s+", "", body)
            assert "overflow:hidden" not in flat, selector
            assert "white-space:nowrap" not in flat, selector
            assert not re.search(r"(^|;)height:", flat), selector
    for selector, body in rules:
        flat = re.sub(r"\s+", "", body)
        assert not re.search(r"(^|;)color:var\(--ax-lime\)", flat), selector      # lime is decoration only (1.8:1 on white)
        if re.search(r"(^|;)background(-color)?:", flat):
            value = re.search(r"background(?:-color)?:([^;]+)", flat).group(1)
            height = re.search(r"(?:^|;)height:([\d.]+)(px|mm)", flat)
            hairline = bool(height) and (float(height.group(1)) <= 2 if height.group(2) == "px" else float(height.group(1)) <= 1)
            assert hairline or value in ("#fff", "#ffffff", "white", "transparent", "none"), (selector, value)


# ---------- browser helpers ----------
def _browser_page():
    playwright = pytest.importorskip("playwright.sync_api")
    pytest.importorskip("pypdf")
    manager = playwright.sync_playwright().start()
    try:
        browser = manager.chromium.launch()
    except Exception as exc:                   # no browser installed: skip rather than fail
        manager.stop()
        pytest.skip(f"Chromium not available: {exc}")
    return manager, browser


def _measure(html, width_px=CONTENT_PX):
    manager, browser = _browser_page()
    try:
        page = browser.new_page(viewport={"width": int(round(width_px)), "height": 900})
        page.emulate_media(media="print")
        page.set_content(html)
        return page.evaluate("""(limit) => {
            const bad = [];
            for (const el of document.querySelectorAll('body *')) {
                const r = el.getBoundingClientRect();
                if (r.width === 0 && r.height === 0) continue;
                if (r.right > limit + 1 || r.left < -1) bad.push(el.tagName + '.' + el.className + ' ' + Math.round(r.right));
                if (el.tagName === 'TD' || el.tagName === 'TH') {
                    if (el.scrollWidth > el.clientWidth + 1) bad.push('cell ' + (el.getAttribute('data-col') || '') + ' scroll');
                }
            }
            const footer = document.querySelector('[data-block="footer"]');
            const f = footer ? footer.getBoundingClientRect() : null;
            return {bad, footer: f ? {left: f.left, right: f.right, width: f.width, scrollWidth: footer.scrollWidth,
                                       clientWidth: footer.clientWidth, height: f.height} : null,
                    docWidth: document.documentElement.scrollWidth};
        }""", width_px)
    finally:
        browser.close()
        manager.stop()


def _pdf_pages(html):
    import io
    PdfReader = pytest.importorskip("pypdf").PdfReader      # skip, like _browser_page, when pypdf is not installed

    manager, browser = _browser_page()
    try:
        page = browser.new_page()
        page.emulate_media(media="print")
        page.set_content(html)
        data = page.pdf(prefer_css_page_size=True, print_background=True)
    finally:
        browser.close()
        manager.stop()
    reader = PdfReader(io.BytesIO(data))
    return [" ".join((p.extract_text() or "").split()) for p in reader.pages]


# ---------- 33. five lines ----------
def test_five_line_invoice_stays_inside_the_content_box_and_the_footer_is_fully_visible(env):
    client = env["client"]
    ids = list(env["ids"].values())
    lines = [{"item_id": ids[i % 3], "qty_milli": 1000 + i} for i in range(5)]
    bill = _sell(client, 701, "inclusive", lines)
    html, _ = get_invoice(env, bill)
    result = _measure(html)
    assert result["bad"] == [], result["bad"]
    footer = result["footer"]
    assert footer is not None
    assert footer["left"] >= -1 and footer["right"] <= CONTENT_PX + 1
    assert footer["scrollWidth"] <= footer["clientWidth"] + 1          # nothing clipped
    assert result["docWidth"] <= CONTENT_PX + 1
    assert "Thank you for shopping with Dummy Mart!" in " ".join(_pdf_pages(html)[-1:])


# ---------- 34. sixty lines ----------
def test_sixty_line_invoice_paginates_with_repeated_header_and_a_single_final_sheet_for_the_totals(env):
    client = env["client"]
    ids = list(env["ids"].values())
    lines = [{"item_id": ids[i % 3], "qty_milli": 100 + i} for i in range(60)]
    bill = _sell(client, 701, "inclusive", lines, split=False)
    html, doc = get_invoice(env, bill)
    pages = _pdf_pages(html)
    assert len(pages) >= 2
    for number, text in enumerate(pages):
        assert "Description" in text and "HSN" in text, f"page {number + 1} lacks the repeated column header"
        assert bill["invoice_no"] in text, f"page {number + 1} lacks the invoice number in the repeated header"
    last = pages[-1]
    for needle in ("Authorised Signatory", "We declare that this invoice shows the actual price", "Thank you for shopping"):
        assert needle in last, needle
    for text in pages[:-1]:
        assert "Authorised Signatory" not in text and "We declare" not in text
    assert doc.row("net_total") and doc.row("words") and doc.row("paid")
    assert len(doc.cells("desc")) == 60              # no line cap; row splitting is prevented by break-inside:avoid (test 32)
    result = _measure(html)
    assert result["bad"] == [], result["bad"]


SUMMARY_ROW = re.compile(r"7\d{3} [\d,]+\.\d{2} [\d.]+% [\d,]+\.\d{2} [\d.]+% [\d,]+\.\d{2} [\d,]+\.\d{2}")


def test_a_very_long_hsn_summary_keeps_its_own_header_on_every_sheet_it_spans(env):
    """Audit of the build, R2: 60 distinct HSN/rate groups. The summary must never sit under the item-table header."""
    client = env["client"]
    ids = list(env["ids"].values())
    lines = [{"item_id": ids[i % 3], "qty_milli": 100 + i} for i in range(60)]
    bill = _sell(client, 701, "inclusive", lines, split=False)
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET hsn = printf('7%03d', line_no) WHERE bill_id = ?", (bill["id"],))
    html, doc = get_invoice(env, bill)
    assert len(doc.cells("h_hsn")) == 60
    pages = _pdf_pages(html)
    with_rows = [n for n, text in enumerate(pages) if SUMMARY_ROW.search(text)]
    assert len(with_rows) >= 2, "the fixture must make the summary span more than one sheet"
    for n in with_rows:
        assert "Total tax" in pages[n], f"page {n + 1} shows HSN summary rows without the HSN summary header"
    assert sum(text.count("Authorised Signatory") for text in pages) == 1
    assert "Authorised Signatory" in pages[-1] and "Thank you for shopping" in pages[-1]
    result = _measure(html)
    assert result["bad"] == [], result["bad"]


def _squash(text):
    return re.sub(r"\s+", "", text)


@pytest.mark.parametrize("groups", [25, 40])
def test_the_closing_block_never_prints_alone_on_a_sheet(env, groups):
    """Owner's Canon sample: 40 HSN groups printed a third sheet holding only the declaration and footer.
    The last sheet must also carry the end of the HSN summary (its header, at least three rows, the total), every HSN
    row and the amount in words must still be printed, and no sheet may hold neither item rows nor summary rows."""
    client = env["client"]
    ids = list(env["ids"].values())
    lines = [{"item_id": ids[i % 3], "qty_milli": 100 + i} for i in range(groups)]
    bill = _sell(client, 701, "inclusive", lines, split=False)
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET hsn = printf('7%03d', line_no) WHERE bill_id = ?", (bill["id"],))
    html, doc = get_invoice(env, bill)
    pages = _pdf_pages(html)
    last = pages[-1]
    assert "Authorised Signatory" in last and "Thank you for shopping" in last
    assert len(SUMMARY_ROW.findall(last)) >= 3, "the last sheet holds the closing block without the HSN summary"
    assert "Total tax" in last
    assert sum(text.count("Authorised Signatory") for text in pages) == 1
    assert sum(len(SUMMARY_ROW.findall(text)) for text in pages) == groups, "an HSN summary row went missing"
    assert _squash(doc.row("words")[0]["text"]) in _squash(" ".join(pages)), "amount in words is not printed"
    descriptions = {cell["text"] for cell in doc.cells("desc")}
    for number, text in enumerate(pages):
        has_items = any(description in text for description in descriptions)
        assert has_items or len(SUMMARY_ROW.findall(text)) >= 3, f"page {number + 1} holds only totals or the closing block"
    result = _measure(html)
    assert result["bad"] == [], result["bad"]


@pytest.mark.parametrize("count", [22, 25])
def test_a_bill_just_over_one_sheet_keeps_its_last_item_rows_with_the_closing_block(env, count):
    """The closing row (HSN summary, words, signatory, totals) is taller than the room left under 20 or so item rows.
    It must then move to sheet 2 together with the last item rows, never alone."""
    client = env["client"]
    ids = list(env["ids"].values())
    lines = [{"item_id": ids[i % 3], "qty_milli": 1000 + i} for i in range(count)]
    bill = _sell(client, 701, "inclusive", lines, split=False)
    html, doc = get_invoice(env, bill)
    pages = _pdf_pages(html)
    assert len(pages) == 2, f"{count} lines printed on {len(pages)} sheets"
    descriptions = {cell["text"] for cell in doc.cells("desc")}
    on_last = sum(pages[-1].count(description) for description in descriptions)
    assert on_last >= 3, "the closing block printed with fewer than three item rows"
    assert "Authorised Signatory" in pages[-1] and "Authorised Signatory" not in pages[0]
    assert "Net total" in pages[-1] and "Total tax" in pages[-1]
    result = _measure(html)
    assert result["bad"] == [], result["bad"]


@pytest.mark.parametrize("count", [15, 18])
def test_a_bill_of_up_to_eighteen_lines_with_ten_hsn_groups_prints_on_one_landscape_sheet(env, count):
    """Owner's samples: a 15-line mixed-grocery bill with 10 HSN groups printed its totals and HSN summary alone on a
    second sheet, and an 18-line one still spilled its last three rows. Seller, buyer and invoice details run across
    the top, the item table is full width, and the HSN summary, words, payment, signatory and totals sit side by side
    in one closing row, the footer under the signatory column: one sheet, nothing dropped."""
    client = env["client"]
    ids = list(env["ids"].values())
    for key, value in (("shop_tagline", "Your daily needs partner"), ("shop_phone", "0000000000"),
                       ("shop_email", "shop@example.test"), ("shop_fssai", "00000000000000"),
                       ("shop_address", "1 Test Road\nWard 8, Testville\nTestdistrict 000000")):
        _set_setting(env["db"], key, value)
    _exec(env["db"], "UPDATE customers SET address = ? WHERE id = 701", ("5 Buyer Lane\nBuyerville 000000",))
    # line n and line n + 10 share an item (so a rate) and an HSN: 15 or 18 lines make exactly 10 (HSN, rate) groups
    lines = [{"item_id": ids[(i % 10) % 3], "qty_milli": 1000 + i} for i in range(count)]
    bill = _sell(client, 701, "inclusive", lines, split=False)
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET hsn = printf('7%03d', (line_no - 1) % 10) WHERE bill_id = ?", (bill["id"],))
    html, doc = get_invoice(env, bill)
    assert len(doc.cells("desc")) == count and len(doc.cells("h_hsn")) == 10
    pages = _pdf_pages(html)
    assert len(pages) == 1, f"printed on {len(pages)} sheets"
    page = pages[0]
    assert len(SUMMARY_ROW.findall(page)) == 10
    assert "Total tax" in page and "Authorised Signatory" in page and "Thank you for shopping" in page
    assert page.count("Authorised Signatory") == 1
    assert _squash(doc.row("words")[0]["text"]) in _squash(page)
    assert _squash(_money(bill["net_total"])) in _squash(page), "the net total prints with the rupee symbol"
    result = _measure(html)
    assert result["bad"] == [], result["bad"]


def test_a_fifteen_line_bill_with_a_full_shop_profile_prints_on_one_sheet(env):
    """Usability: the layout must stay compact (V3 printed 25 lines on one A5 sheet)."""
    client = env["client"]
    ids = list(env["ids"].values())
    for key, value in (("shop_tagline", "Your daily needs partner"), ("shop_phone", "0000000000"),
                       ("shop_email", "shop@example.test"), ("shop_fssai", "00000000000000"),
                       ("shop_address", "1 Test Road\nWard 8, Testville\nTestdistrict 000000")):
        _set_setting(env["db"], key, value)
    _exec(env["db"], "UPDATE customers SET address = ? WHERE id = 701", ("5 Buyer Lane\nBuyerville 000000",))
    lines = [{"item_id": ids[i % 3], "qty_milli": 1000 + i} for i in range(15)]
    bill = _sell(client, 701, "inclusive", lines, split=False)
    html, _ = get_invoice(env, bill)
    assert len(_pdf_pages(html)) == 1


def test_amounts_up_to_one_lakh_cause_no_overflowing_cell(env):
    client = env["client"]
    ids = env["ids"]
    _exec(env["db"], "UPDATE items SET sell_price = 12345678 WHERE id = ?", (ids["A5-TEA"],))
    bill = _sell(client, 701, "inclusive", [{"item_id": ids["A5-TEA"], "qty_milli": 1000}], split=False)
    html, _ = get_invoice(env, bill)
    assert "1,23,456.78" in html
    result = _measure(html)
    assert result["bad"] == [], result["bad"]


# ---------- 35. long text wraps ----------
def test_long_product_name_address_and_tagline_wrap_without_overflow(env):
    _allow_bill_line_edits(env["db"])
    bill = env["bills"]["plain"]
    _exec(env["db"], "UPDATE bill_lines SET product = ? WHERE bill_id = ?", ("P" * 150, bill["id"]))
    _set_setting(env["db"], "shop_address", ("Address line " * 25)[:300])
    _set_setting(env["db"], "shop_tagline", "T" * 120)
    _exec(env["db"], "UPDATE customers SET address = ? WHERE id = 701", ("B" * 300,))
    html, _ = get_invoice(env, bill)
    assert "P" * 150 in html
    result = _measure(html)
    assert result["bad"] == [], result["bad"]
