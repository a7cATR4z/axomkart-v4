"""A5 portrait sales tax-invoice route and pagination contract, written before implementation."""

import re

import pytest

from test_a5_invoice import _allow_bill_line_edits, _exec, _sell, env
from test_a5_invoice_layout import _browser_page, _measure, _pdf_pages


def test_portrait_format_is_available_and_landscape_remains_distinct(env):
    client = env["client"]
    bill = env["bills"]["plain"]
    portrait = client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5_portrait&copy=original")
    landscape = client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5&copy=original")

    assert portrait.status_code == 200, portrait.text
    assert "@page{size:A5portrait" in portrait.text.replace(" ", "")
    assert landscape.status_code == 200, landscape.text
    assert "@page{size:A5landscape" in landscape.text.replace(" ", "")
    assert "ORIGINAL FOR RECIPIENT" in portrait.text


def test_portrait_format_preserves_copy_label_and_refuses_unknown_formats(env):
    client = env["client"]
    bill = env["bills"]["plain"]
    duplicate = client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5_portrait&copy=duplicate")
    invalid_copy = client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5_portrait&copy=other")
    unknown = client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5_vertical")

    assert duplicate.status_code == 200
    assert "DUPLICATE" in duplicate.text
    assert invalid_copy.status_code == 422
    assert unknown.status_code == 422


PAPER_PX = 136 / 25.4 * 96          # A5 portrait 148 mm less 2 x 6 mm margins
A5_PORTRAIT_PT = (419.5, 595.3)
HSN_ROW = re.compile(r"(?<![\w.,])(7\d{3}) [\d,]+\.\d{2} [\d.]+% [\d,]+\.\d{2} [\d.]+% [\d,]+\.\d{2} [\d,]+\.\d{2}(?!\S)")


def _pdf(html):
    """(page texts, page sizes in pt) from the real Chromium print path."""
    import io
    from pypdf import PdfReader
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
    texts = [" ".join((p.extract_text() or "").split()) for p in reader.pages]
    sizes = [(float(p.mediabox.width), float(p.mediabox.height)) for p in reader.pages]
    return texts, sizes, data


def _make_bill(env, n_lines, groups=None):
    """groups=None: every line has its own HSN (n_lines groups); groups=k: k HSN groups tied to the 3 test items."""
    ids = list(env["ids"].values())
    if groups is None:
        lines = [{"item_id": ids[i % 3], "qty_milli": 100 + i} for i in range(n_lines)]
    else:
        lines = [{"item_id": ids[(i % groups) % 3], "qty_milli": 1000 + i} for i in range(n_lines)]
    bill = _sell(env["client"], 701, "inclusive", lines, split=False)
    _allow_bill_line_edits(env["db"])
    hsn = "printf('7%03d', line_no)" if groups is None else f"printf('7%03d', (line_no - 1) % {int(groups)})"
    _exec(env["db"], f"UPDATE bill_lines SET hsn = {hsn}, product = printf('Item %03d', line_no) WHERE bill_id = ?", (bill["id"],))
    return bill


def _print(env, bill, fmt="invoice_a5_portrait", copy="original"):
    response = env["client"].get(f"/api/bills/{bill['id']}/print?format={fmt}&copy={copy}")
    assert response.status_code == 200, response.text
    return response.text


def _check_pages(pages, sizes, bill, n_lines, n_groups):
    assert all(abs(w - A5_PORTRAIT_PT[0]) < 2 and abs(h - A5_PORTRAIT_PT[1]) < 2 for w, h in sizes), sizes
    last = len(pages)
    items = [(n, int(m)) for n, p in enumerate(pages, 1) for m in re.findall(r"Item (\d{3})", p)]
    assert sorted(i for _, i in items) == list(range(1, n_lines + 1)), "every item line exactly once"
    hsn = [(n, m.group(1)) for n, p in enumerate(pages, 1) for m in HSN_ROW.finditer(p)]
    assert len(hsn) == n_groups and len({h for _, h in hsn}) == n_groups, "every HSN row exactly once"
    for n, page in enumerate(pages, 1):
        assert bill["invoice_no"] in page, f"page {n} lacks the invoice reference"
        has_items = any(pn == n for pn, _ in items)
        has_hsn = any(pn == n for pn, _ in hsn)
        assert has_items or has_hsn, f"page {n} has no item or HSN rows (closing-only page)"
        if has_items:
            assert "Description" in page and "Taxable value" in page, f"item page {n} lacks the table heading"
        if has_hsn:
            assert "Total tax" in page, f"HSN page {n} lacks the summary heading"
    for marker in ("Net total", "Amount in words", "Authorised Signatory", "Thank you for shopping"):
        found = [n for n, p in enumerate(pages, 1) if marker in p]
        assert found == [last], f"{marker!r} must appear once, on the final page; found on {found}"
    rows_on_last = sum(1 for n, _ in items if n == last) + sum(1 for n, _ in hsn if n == last)
    assert rows_on_last >= 3, "final page must carry at least three table rows with the closing block"


def _geometry(html):
    manager, browser = _browser_page()
    try:
        page = browser.new_page(viewport={"width": int(round(PAPER_PX)), "height": 900})
        page.emulate_media(media="print")
        page.set_content(html)
        return page.evaluate("""() => {
            const box = (el) => { if (!el) return null; const r = el.getBoundingClientRect();
                return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width}; };
            const q = (s) => document.querySelector(s);
            const heads = [...q('.paper>table').querySelectorAll(':scope>thead>tr:not(.meta)>th')];
            const item = q('.paper>table:not(.hsn) tbody tr[data-line] td[data-col=desc]');
            return {paper: box(q('.paper')), arith: box(q('[data-block=arithmetic]')), after: box(q('.after')),
                    hsn: box(q('table.hsn')), footer: box(q('[data-block=footer]')),
                    cols: heads.map((h) => h.getBoundingClientRect().width),
                    itemFontPx: item ? parseFloat(getComputedStyle(item).fontSize) : 0};
        }""")
    finally:
        browser.close()
        manager.stop()


def test_portrait_pdf_pages_are_real_a5_portrait_and_landscape_stays_a5_landscape(env):
    bill = _make_bill(env, 15, groups=10)
    _, sizes, _ = _pdf(_print(env, bill))
    assert all(abs(w - 419.5) < 2 and abs(h - 595.3) < 2 for w, h in sizes), sizes
    _, land, _ = _pdf(_print(env, bill, "invoice_a5"))
    assert all(abs(w - 595.3) < 2 and abs(h - 419.5) < 2 for w, h in land), land


def test_landscape_output_does_not_receive_portrait_only_markup(env):
    html = _print(env, env["bills"]["plain"], "invoice_a5")
    assert "body.portrait" not in html
    assert "<body>" in html and "<colgroup" not in html and 'class="rt"' not in html


def test_portrait_closing_block_stays_inside_the_page_and_in_reading_order(env):
    g = _geometry(_print(env, _make_bill(env, 15, groups=10)))
    paper = g["paper"]
    for name in ("arith", "after", "hsn", "footer"):
        box = g[name]
        assert box["left"] >= paper["left"] - 1 and box["right"] <= paper["right"] + 1, name
    assert g["after"]["width"] >= 0.4 * paper["width"], "words/payment block squeezed into a side column"
    assert g["hsn"]["width"] >= 0.95 * paper["width"], "HSN summary not full width"
    assert g["arith"]["bottom"] <= g["after"]["top"] + 1
    assert g["after"]["bottom"] <= g["hsn"]["top"] + 1
    assert g["hsn"]["bottom"] <= g["footer"]["top"] + 1


def test_portrait_column_widths_follow_the_design_not_equal_shares(env):
    g = _geometry(_print(env, _make_bill(env, 15, groups=10)))
    total = sum(g["cols"])
    sl, desc, hsn = (c / total for c in g["cols"][:3])
    assert sl <= 0.05 and desc >= 0.20 and hsn >= 0.06, (sl, desc, hsn)


def test_fifteen_line_ten_group_portrait_invoice_fits_one_page_with_all_closing_details(env):
    bill = _make_bill(env, 15, groups=10)
    html = _print(env, bill)
    pages, sizes, _ = _pdf(html)
    assert len(pages) == 1, f"portrait 15-line invoice printed on {len(pages)} pages"
    _check_pages(pages, sizes, bill, 15, 10)
    for required in ("Amount in words", "Paid:", "Total items"):
        assert required in pages[0], required
    assert _measure(html, width_px=PAPER_PX)["bad"] == []


@pytest.mark.parametrize("n_lines,groups", [(21, None), (30, None), (40, None), (70, None), (60, 3)])
def test_portrait_multi_page_invoices_carry_every_row_and_close_once_on_the_last_page(env, n_lines, groups):
    bill = _make_bill(env, n_lines, groups)
    pages, sizes, _ = _pdf(_print(env, bill))
    assert len(pages) >= 2 or n_lines <= 21
    _check_pages(pages, sizes, bill, n_lines, n_lines if groups is None else groups)


def test_portrait_totals_follow_the_hsn_summary_when_it_prints_as_its_own_table(env):
    bill = _make_bill(env, 40)
    pages, _, _ = _pdf(_print(env, bill))
    item_counts = [len(re.findall(r"Item \d{3}", page)) for page in pages]
    hsn_counts = [len(list(HSN_ROW.finditer(page))) for page in pages]

    assert item_counts == [20, 20, 0], item_counts
    assert hsn_counts == [0, 0, 40], hsn_counts
    assert len(pages) == 3
    last = pages[-1]
    last_hsn = list(HSN_ROW.finditer(last))[-1]
    assert last.index("Net total") > last_hsn.end() - 1
    assert last.index("Authorised Signatory") > last.index("Net total")


def test_large_landscape_hsn_summary_starts_on_its_own_final_sheet(env):
    bill = _make_bill(env, 40)
    pages, sizes, _ = _pdf(_print(env, bill, "invoice_a5"))
    item_counts = [len(re.findall(r"Item \d{3}", page)) for page in pages]
    hsn_counts = [len(list(HSN_ROW.finditer(page))) for page in pages]

    assert item_counts == [14, 13, 13, 0, 0], item_counts
    assert hsn_counts == [0, 0, 0, 20, 20], hsn_counts
    assert all(abs(w - A5_PORTRAIT_PT[1]) < 2 and abs(h - A5_PORTRAIT_PT[0]) < 2 for w, h in sizes)
    assert "Net total" in pages[-1] and "Authorised Signatory" in pages[-1]


def test_item_table_uses_larger_type_for_short_bills_in_both_orientations(env):
    short = _make_bill(env, 5, groups=3)
    typical = _make_bill(env, 15, groups=10)
    portrait_short = _geometry(_print(env, short))
    portrait_typical = _geometry(_print(env, typical))
    landscape_short = _geometry(_print(env, short, "invoice_a5"))
    landscape_typical = _geometry(_print(env, typical, "invoice_a5"))

    assert portrait_short["itemFontPx"] > portrait_typical["itemFontPx"]
    assert landscape_short["itemFontPx"] > landscape_typical["itemFontPx"]


@pytest.mark.parametrize("n_lines,expected", [(20, [20]), (21, [11, 10]), (40, [20, 20])])
def test_portrait_limits_and_balances_item_rows_per_sheet(env, n_lines, expected):
    bill = _make_bill(env, n_lines, groups=3)
    pages, sizes, _ = _pdf(_print(env, bill))
    counts = [len(re.findall(r"Item \d{3}", page)) for page in pages]

    assert counts == expected, counts
    assert all(abs(w - A5_PORTRAIT_PT[0]) < 2 and abs(h - A5_PORTRAIT_PT[1]) < 2 for w, h in sizes)
    _check_pages(pages, sizes, bill, n_lines, 3)


def test_40_line_portrait_invoice_expands_rows_to_use_both_sheets(env):
    bill = _make_bill(env, 40, groups=3)
    html = _print(env, bill)
    row_heights = [int(value) for value in re.findall(r'data-row-height="(\d+)"', html)]

    assert row_heights == [29] * 20 + [26] * 20


@pytest.mark.parametrize("n_lines,expected", [(15, [15]), (16, [8, 8]), (40, [14, 13, 13])])
def test_landscape_limits_item_rows_to_fifteen_per_sheet(env, n_lines, expected):
    bill = _make_bill(env, n_lines, groups=3)
    pages, sizes, _ = _pdf(_print(env, bill, "invoice_a5"))
    counts = [len(re.findall(r"Item \d{3}", page)) for page in pages]

    assert counts == expected, counts
    assert all(abs(w - 595.3) < 2 and abs(h - 419.5) < 2 for w, h in sizes)
    assert all(bill["invoice_no"] in page and "Description" in page for page in pages)
    assert "Authorised Signatory" in pages[-1]


def test_portrait_large_amounts_and_long_descriptions_do_not_clip_or_split_numbers(env, monkeypatch):
    from app.services import invoice_data
    from app.services.amount_words import rupees_in_words
    from app.services.invoice_data import plain_money

    long_name = "Heavy duty marine grade plywood board with decorative laminate finish both sides " + "X" * 45
    real = invoice_data.build_invoice

    def big(db, bill, copy):
        data = real(db, bill, copy)
        for line in data["lines"]:
            line.update(product=f"{long_name} {line['line_no']}", unit="carton", hsn="44123190", qty_milli=12345678,
                        unit_price=999999999, discount=123456789, taxable=847457627, gst_rate_bp=1800,
                        cgst=76271186, sgst=76271186, line_total=999999999)
        t = data["totals"]
        n = len(data["lines"])
        t.update(taxable=847457627 * n, cgst=76271186 * n, sgst=76271186 * n, round_off=0, net_total=999999999 * n)
        data["words"] = rupees_in_words(t["net_total"])
        data["hsn_groups"] = invoice_data.hsn_groups(data["lines"])
        return data

    monkeypatch.setattr(invoice_data, "build_invoice", big)
    bill = _make_bill(env, 12, groups=3)
    html = _print(env, bill)
    result = _measure(html, width_px=PAPER_PX)
    assert result["bad"] == [], result["bad"]
    pages, sizes, _ = _pdf(html)
    squashed = "".join("".join(pages).split())
    for line_no in (1, 12):
        assert "".join(f"{long_name} {line_no}".split()) in squashed, f"description of line {line_no} lost or clipped"
    for figure in ("99,99,999.99", "84,74,576.27", "7,62,711.86", "12,34,567.89", "44123190"):
        assert figure in " ".join(pages), f"{figure} split or clipped"
    assert all(abs(w - 419.5) < 2 and abs(h - 595.3) < 2 for w, h in sizes)
    last = pages[-1]
    for marker in ("Net total", "Authorised Signatory", "Thank you for shopping"):
        assert marker in last and sum(marker in p for p in pages) == 1, marker
