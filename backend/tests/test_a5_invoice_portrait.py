"""A5 portrait sales tax-invoice route and pagination contract, written before implementation."""

import re

import pytest

from test_a5_invoice import _allow_bill_line_edits, _exec, _sell, env
from test_a5_invoice_layout import _measure, _pdf_pages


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


def test_fifteen_line_ten_group_portrait_invoice_fits_one_page_with_all_closing_details(env):
    ids = list(env["ids"].values())
    lines = [{"item_id": ids[(i % 10) % 3], "qty_milli": 1000 + i} for i in range(15)]
    bill = _sell(env["client"], 701, "inclusive", lines, split=False)
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET hsn = printf('7%03d', (line_no - 1) % 10) WHERE bill_id = ?", (bill["id"],))
    response = env["client"].get(f"/api/bills/{bill['id']}/print?format=invoice_a5_portrait")
    assert response.status_code == 200

    pages = _pdf_pages(response.text)
    assert len(pages) == 1, f"portrait 15-line invoice printed on {len(pages)} pages"
    for required in (bill["invoice_no"], "Description", "Total tax", "Amount in words", "Authorised Signatory", "Thank you for shopping"):
        assert required in pages[0], required
    assert len(re.findall(r"7\d{3} [\d,]+\.\d{2}", pages[0])) >= 10
    width_px = 136 / 25.4 * 96
    assert _measure(response.text, width_px=width_px)["bad"] == []


def test_portrait_40_group_continuation_repeats_invoice_or_hsn_header_and_closes_on_last_page(env):
    ids = list(env["ids"].values())
    lines = [{"item_id": ids[i % 3], "qty_milli": 100 + i} for i in range(40)]
    bill = _sell(env["client"], 701, "inclusive", lines, split=False)
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET hsn = printf('7%03d', line_no) WHERE bill_id = ?", (bill["id"],))
    response = env["client"].get(f"/api/bills/{bill['id']}/print?format=invoice_a5_portrait")
    assert response.status_code == 200

    pages = _pdf_pages(response.text)
    assert len(pages) >= 2
    for number, page in enumerate(pages, start=1):
        assert bill["invoice_no"] in page, f"page {number} lacks the invoice reference"
        if "Description" in page:
            assert "HSN" in page, f"item page {number} lacks the repeated item-table header"
        else:
            assert "Total tax" in page, f"HSN page {number} lacks the repeated summary-table header"
        assert "Authorised Signatory" not in page or number == len(pages)
    assert "Authorised Signatory" in pages[-1]
    assert "Thank you for shopping" in pages[-1]
