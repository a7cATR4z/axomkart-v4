"""G2 design section 3.4 and test 6: the A5 tax invoice shows a screen-only banner when the buyer has a GSTIN but no
address. Written before the code. Fixtures and helpers come from test_a5_invoice (not duplicated), as
test_a5_invoice_layout.py does.

Contract pinned here (owner to approve): <div class="banner" data-banner="buyer_address"> with the exact text below,
placed with the other banners (before <main class="paper">), hidden by the existing @media print [data-banner] rule.
Blank, whitespace and NULL address are the same value; a whitespace-only GSTIN means "no GSTIN" (no banner).
RED: the banner-present test. GUARD (passes today): every banner-absent case.
"""
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from test_a5_invoice import SAME_GSTIN, _exec, _sell, env, get_invoice  # noqa: E402,F401  (env is a fixture)

BANNER = "buyer_address"
BANNER_TEXT = "Buyer has a GSTIN but no address. Ask the owner to add it to the customer."
# the two print-hiding regexes already used by test_a5_invoice.py:456 and :664
PRINT_HIDDEN_A = r"@media\s+print\s*\{[^}]*\[data-banner\][^}]*display\s*:\s*none"
PRINT_HIDDEN_B = r"@media\s+print[^{]*\{.*?data-banner.*?display\s*:\s*none"


def bill_to_new_customer(env, gstin, address, cid=720):
    _exec(env["db"], "INSERT INTO customers(id,code,name,address,gstin) VALUES (?,?,?,?,?)",
          (cid, f"G2-C{cid}", f"G2 Buyer {cid}", address, gstin))
    return _sell(env["client"], cid, "inclusive", [{"item_id": env["ids"]["A5-BISC"], "qty_milli": 1000}], split=False)


def has_class(attrs, name):
    return name in (attrs.get("class") or "").split()


@pytest.mark.parametrize("address", [None, "", "   "])
def test_gstin_buyer_with_a_blank_address_gets_one_screen_only_banner_and_the_invoice_still_prints(env, address):    # RED
    bill = bill_to_new_customer(env, SAME_GSTIN, address)
    html, doc = get_invoice(env, bill)                                  # get_invoice asserts HTTP 200 and text/html
    banner = doc.banner(BANNER)
    assert len(banner) == 1, doc.found and [e["attrs"] for e in doc.found if "data-banner" in e["attrs"]]
    assert html.count(f'data-banner="{BANNER}"') == 1
    assert banner[0]["text"] == BANNER_TEXT
    # outside the printable paper area, and hidden in print
    assert not any(has_class(a, "paper") for a in banner[0]["ancestors"]), banner[0]["ancestors"]
    assert html.index(f'data-banner="{BANNER}"') < html.index('<main class="paper">')
    assert re.search(PRINT_HIDDEN_A, html.replace("\n", "")) or re.search(PRINT_HIDDEN_B, html, re.S)
    # the invoice itself is unchanged: buyer block, GSTIN and totals are still there, and no buyer address row appears
    assert doc.row("buyer_name") and doc.row("buyer_gstin")
    assert doc.row("buyer_address") == []
    assert doc.block("buyer")


@pytest.mark.parametrize("case", ["gstin_and_address", "walk_in", "no_gstin_null", "no_gstin_empty", "whitespace_gstin"])
def test_no_buyer_address_banner_for_other_buyers(env, case):                                      # GUARD
    if case == "gstin_and_address":
        bill = env["bills"]["plain"]                                    # customer 701: GSTIN and an address
    elif case == "walk_in":
        bill = env["bills"]["walkin"]
    else:
        gstin = {"no_gstin_null": None, "no_gstin_empty": "", "whitespace_gstin": "   "}[case]
        bill = bill_to_new_customer(env, gstin, None)                   # no address either: still no banner without a GSTIN
    html, doc = get_invoice(env, bill)
    assert doc.banner(BANNER) == []
    assert f'data-banner="{BANNER}"' not in html
