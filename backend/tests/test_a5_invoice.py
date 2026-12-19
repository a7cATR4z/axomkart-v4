"""A5 GST tax invoice (V4 GST invoice step 3), renderer, API and guards: written before the code.

Design v3 (audit PASS), tests 8-31 and 41-44. Everything the invoice prints is a saved value, so the checks compare the
printed cell with the saved figure. Dummy shop details only: no real shop name, GSTIN, address or phone appears here.

Markers the renderer must emit (they let a test read a value in the right place):
  <tr data-line="N">                with <td data-col="sl|desc|hsn|qty|unit|rate|discount|taxable|cgst|sgst|total">
  data-row="taxable|cgst|sgst|round_off|net_total|savings|paid|on_credit|words|total_items|total_qty"
  data-row="buyer_name|buyer_address|buyer_gstin|buyer_state|place_of_supply|shop_state"
  data-block="title|copy|seller|buyer|arithmetic|footer"          (arithmetic wraps taxable..net_total only)
  <tr data-hsn-row> with <td data-col="h_hsn|h_taxable|h_cgst|h_sgst|h_tax">
  data-banner="walkin" and data-banner="hsn"                       (screen only, hidden by @media print)
"""
import hashlib
import re
import sqlite3
import sys
from html.parser import HTMLParser
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

SHOP = {
    "shop_name": "Dummy Mart", "shop_address": "1 Test Road\nTestville 000000", "shop_gstin": "18AABCU9603R1ZM",
    "shop_gst_state_code": "18", "shop_phone": "0000000000", "shop_email": "shop@example.test",
    "shop_tagline": "Dummy tagline", "shop_fssai": "00000000000000",
}
SAME_GSTIN = "18AABCU9603R1ZM"
OTHER_GSTIN = "27AAPFU0939F1ZV"


# ---------- fixture ----------
def _money(paise):
    sign = "-" if paise < 0 else ""
    rupees, cents = divmod(abs(paise), 100)
    digits = str(rupees)
    groups = []
    if len(digits) > 3:
        groups.append(digits[-3:])
        digits = digits[:-3]
        while digits:
            groups.append(digits[-2:])
            digits = digits[:-2]
        text = ",".join(reversed(groups))
    else:
        text = digits
    return f"{sign}{text}.{cents:02d}"          # no rupee sign: table cells carry the bare figure


def _q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def _exec(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def _allow_bill_line_edits(db_path):
    """Posted bill lines are immutable by trigger. A few tests need odd saved data (blank HSN, a stored igst, a second
    row for the same item), so they drop those two triggers in the throw-away test database only."""
    _exec(db_path, "DROP TRIGGER IF EXISTS bill_lines_no_update")
    _exec(db_path, "DROP TRIGGER IF EXISTS bill_lines_only_open")


def _set_setting(db_path, key, value):
    _exec(db_path, "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, value))


def _sell(client, customer_id, tax_mode, lines, whole=0, split=True):
    base = {"customer_id": customer_id, "tax_mode": tax_mode, "lines": lines, "whole_bill_discount_paise": whole}
    preview = client.post("/api/bills/preview", json={**base, "payments": [{"mode": "cash", "amount": 1}]})
    assert preview.status_code == 200, preview.text
    net = preview.json()["net_total"]
    if split and customer_id is not None:
        cash = net // 2
        payments = [{"mode": "cash", "amount": cash, "tendered": cash + 500}, {"mode": "credit", "amount": net - cash}]
    else:
        payments = [{"mode": "cash", "amount": net, "tendered": net + 1000}]
    saved = client.post("/api/bills", json={**base, "payments": payments},
                        headers={"Idempotency-Key": f"a5-invoice-{uuid4()}"})
    assert saved.status_code == 201, saved.text
    return saved.json()


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "a5-invoice.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    try:
        stamp_revision(db_path)
        with authed_client(app, db_path, tmp_path) as client:
            owner = client.seed_user("Invoice Owner", "owner")
            cashier = client.seed_user("Invoice Cashier", "cashier")
            viewer = client.seed_user("Invoice Viewer", "viewer")
            assert client.put("/api/company-profile", json=SHOP).status_code == 200
            ids = {}
            for sku, name, unit, price, rate, hsn in (
                ("A5-RICE", "Rice & Wheat <test>", "kg", 10500, 500, "1006"),
                ("A5-TEA", "Tea", "box", 10000, 0, "0902"),
                ("A5-BISC", "Biscuit", "pack", 3000, 1800, "1905"),
            ):
                item = client.post("/api/items", json={
                    "sku": sku, "name": name, "unit": unit, "sell_price": price, "cost_price": 5000,
                    "gst_rate_bp": rate, "hsn": hsn, "allow_fraction": 1})
                assert item.status_code == 201, item.text
                ids[sku] = item.json()["id"]
            opening = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 100000, "lines": [
                {"item_id": i, "qty_milli": 50000, "unit_cost": 5000} for i in ids.values()]})
            assert opening.status_code == 201, opening.text
            _exec(db_path, "INSERT INTO customers(id,code,name,address,gstin) VALUES "
                           "(701,'A5-C1','Assam Trader <b>','5 Buyer Lane\nBuyerville',?),"
                           "(702,'A5-C2','Mumbai Trader','9 Far Road',?),"
                           "(703,'A5-C3','Spaced Gstin','2 Odd Street',?),"
                           "(704,'A5-C4','Blank Gstin','3 Odd Street','   ')",
                  (SAME_GSTIN, OTHER_GSTIN, " 18aabcu 9603r1zm "))
            lines = [
                {"item_id": ids["A5-RICE"], "qty_milli": 2000, "unit_price": 10575, "discount_bp": 500},
                {"item_id": ids["A5-TEA"], "qty_milli": 1000},
                {"item_id": ids["A5-BISC"], "qty_milli": 3000},
            ]
            bills = {
                "incl": _sell(client, 701, "inclusive", lines, whole=700),
                "excl": _sell(client, 701, "exclusive", lines, whole=700),
                "plain": _sell(client, 701, "inclusive", [{"item_id": ids["A5-BISC"], "qty_milli": 1000}]),
                "walkin": _sell(client, None, "inclusive", [{"item_id": ids["A5-BISC"], "qty_milli": 1000}]),
                "oos": _sell(client, 702, "inclusive", [{"item_id": ids["A5-BISC"], "qty_milli": 1000}]),
                "spaced": _sell(client, 703, "inclusive", [{"item_id": ids["A5-BISC"], "qty_milli": 1000}], split=False),
                "blankgstin": _sell(client, 704, "inclusive", [{"item_id": ids["A5-BISC"], "qty_milli": 1000}], split=False),
                "zero": _sell(client, 701, "inclusive", [{"item_id": ids["A5-TEA"], "qty_milli": 1000}]),
                "cash_only": _sell(client, 701, "inclusive", [{"item_id": ids["A5-BISC"], "qty_milli": 2000}], split=False),
            }
            yield {"client": client, "db": db_path, "bills": bills, "ids": ids, "users": (owner, cashier, viewer)}
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


# ---------- tiny HTML reader ----------
VOID = {"br", "hr", "img", "meta", "link", "input"}


class Doc(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.html = html
        self.stack = []                  # open elements: dict(tag, attrs, text)
        self.found = []                  # closed marked elements: dict(attrs, text, ancestors, order)
        self.order = 0
        self.all_text = []
        self.in_style = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        self.stack.append({"tag": tag, "attrs": dict(attrs), "text": [], "ancestors": [dict(e["attrs"]) for e in self.stack],
                           "order": self.order})
        self.order += 1

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                element = self.stack.pop(i)
                if any(k.startswith("data-") for k in element["attrs"]):
                    self.found.append({"attrs": element["attrs"], "text": " ".join("".join(element["text"]).split()),
                                       "ancestors": element["ancestors"], "order": element["order"]})
                return

    def handle_data(self, data):
        if self.stack and self.stack[-1]["tag"] in ("style", "script"):
            return
        self.all_text.append(data)
        for element in self.stack:
            element["text"].append(data)

    @property
    def text(self):
        return " ".join("".join(self.all_text).split())

    def cells(self, col):
        return [e for e in self.found if e["attrs"].get("data-col") == col]

    def row(self, name):
        return [e for e in self.found if e["attrs"].get("data-row") == name]

    def block(self, name):
        return [e for e in self.found if e["attrs"].get("data-block") == name]

    def banner(self, name):
        return [e for e in self.found if e["attrs"].get("data-banner") == name]


def has_amount(text, paise):
    return re.search(rf"(?<![\d,.]){re.escape(_money(paise))}(?!\d)", text) is not None


def get_invoice(env, bill, copy=None, **extra):
    client = env["client"]
    url = f"/api/bills/{bill['id']}/print?format=invoice_a5"
    if copy:
        url += f"&copy={copy}"
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    return response.text, Doc(response.text)


def line_cells(doc, line_no):
    rows = {}
    for col in ("sl", "desc", "hsn", "qty", "unit", "rate", "discount", "taxable", "cgst", "sgst", "total"):
        for cell in doc.cells(col):
            if cell["ancestors"] and any(a.get("data-line") == str(line_no) for a in cell["ancestors"]):
                rows[col] = cell["text"]
    return rows


# ---------- 8. value in the right cell ----------
@pytest.mark.parametrize("mode", ["incl", "excl"])
def test_every_line_cell_holds_the_matching_saved_value(env, mode):
    bill = env["bills"][mode]
    assert bill["tax_mode"] == ("inclusive" if mode == "incl" else "exclusive")
    _, doc = get_invoice(env, bill)
    assert len(bill["lines"]) == 3
    discounts = [line["discount"] for line in bill["lines"]]
    assert any(d > 0 for d in discounts) and len(set(discounts)) > 1
    for line in bill["lines"]:
        cells = line_cells(doc, line["line_no"])
        assert set(cells) == {"sl", "desc", "hsn", "qty", "unit", "rate", "discount", "taxable", "cgst", "sgst", "total"}, cells
        assert cells["sl"] == str(line["line_no"])
        assert cells["hsn"] == (line["hsn"] or "-")
        assert cells["unit"] == line["unit"]
        assert f"{line['qty_milli'] // 1000}.{line['qty_milli'] % 1000:03d}" in cells["qty"]
        assert has_amount(cells["rate"], line["unit_price"]), (cells["rate"], line["unit_price"])
        assert has_amount(cells["discount"], line["discount"]), (cells["discount"], line["discount"])
        assert has_amount(cells["taxable"], line["taxable"])
        assert has_amount(cells["cgst"], line["cgst"])
        assert has_amount(cells["sgst"], line["sgst"])
        assert has_amount(cells["total"], line["line_total"])
        half = line["gst_rate_bp"] // 2
        assert (f"{half // 100}.{half % 100:02d}".rstrip("0").rstrip(".") + "%") in cells["cgst"]
    # a swapped pair must fail: the rate cell never shows another line's taxable value
    first, second = bill["lines"][0], bill["lines"][1]
    assert not has_amount(line_cells(doc, first["line_no"])["rate"], second["taxable"]) or first["unit_price"] == second["taxable"]
    header = "".join(doc.html.split())
    assert ("(incl.GST)" if mode == "incl" else "(excl.GST)") in header


# ---------- 9. totals and the savings line placement ----------
@pytest.mark.parametrize("mode", ["incl", "excl"])
def test_totals_equal_the_saved_header_and_savings_sits_after_net_total_outside_the_arithmetic_block(env, mode):
    bill = env["bills"][mode]
    _, doc = get_invoice(env, bill)
    for name, field in (("taxable", "taxable"), ("cgst", "cgst"), ("sgst", "sgst"), ("net_total", "net_total")):
        rows = doc.row(name)
        assert len(rows) == 1, name
        assert has_amount(rows[0]["text"], bill[field]), (name, rows[0]["text"], bill[field])
    round_off = doc.row("round_off")[0]["text"]
    assert has_amount(round_off.replace("-", "").replace("−", ""), abs(bill["round_off"]))
    if bill["round_off"] < 0:
        assert "-" in round_off or "−" in round_off
    order = {name: doc.row(name)[0]["order"] for name in ("taxable", "cgst", "sgst", "round_off", "net_total", "savings")}
    assert order["taxable"] < order["cgst"] < order["sgst"] < order["round_off"] < order["net_total"] < order["savings"]
    savings = doc.row("savings")
    assert len(savings) == 1
    assert not any(a.get("data-block") == "arithmetic" for a in savings[0]["ancestors"])
    arithmetic = doc.block("arithmetic")
    assert len(arithmetic) == 1
    assert all(any(a.get("data-block") == "arithmetic" for a in doc.row(n)[0]["ancestors"])
               for n in ("taxable", "cgst", "sgst", "round_off", "net_total"))


# ---------- 43 / 18. savings line text, both modes, and zero ----------
def test_inclusive_bill_says_you_saved_and_exclusive_bill_says_discount_before_gst(env):
    for mode, text in (("incl", "You saved {x} (discount already included above)"),
                       ("excl", "Discount {x} before GST (already included above)")):
        bill = env["bills"][mode]
        total = sum(line["discount"] for line in bill["lines"])
        assert total > 0
        html, doc = get_invoice(env, bill)
        expected = text.format(x="₹" + _money(total))
        assert [r["text"] for r in doc.row("savings")] == [expected], (mode, doc.row("savings"))
        other = "Discount ₹" if mode == "incl" else "You saved"
        assert other not in doc.row("savings")[0]["text"]
        assert "MRP" not in html and "mrp" not in html.lower().replace("lmrp", "")


def test_savings_line_is_absent_when_discounts_sum_to_zero(env):
    for key in ("plain", "zero", "cash_only", "walkin"):
        bill = env["bills"][key]
        assert sum(line["discount"] for line in bill["lines"]) == 0
        html, doc = get_invoice(env, bill)
        assert doc.row("savings") == []
        assert "You saved" not in html and "before GST (already included above)" not in html


# ---------- 10. buyer GSTIN ----------
def test_buyer_gstin_is_normalised_like_the_place_of_supply_check(env):
    from app.services.place_of_supply import place_of_supply_check

    bill = env["bills"]["spaced"]
    check = place_of_supply_check(" 18aabcu 9603r1zm ", "18")
    assert check["buyer_state"] == "18"
    _, doc = get_invoice(env, bill)
    assert doc.row("buyer_gstin")[0]["text"].endswith("18AABCU9603R1ZM")
    assert "18aabcu" not in doc.text
    assert "Assam" in doc.row("buyer_state")[0]["text"]


def test_whitespace_only_buyer_gstin_prints_no_gstin_line_and_no_buyer_state(env):
    from app.services.place_of_supply import place_of_supply_check

    assert place_of_supply_check("   ", "18")["reason"] == "no_gstin"
    _, doc = get_invoice(env, env["bills"]["blankgstin"])
    assert doc.row("buyer_gstin") == []
    assert doc.row("buyer_state") == []
    assert doc.row("buyer_name")[0]["text"].endswith("Blank Gstin")


# ---------- 11. words with round off ----------
def test_words_equal_the_saved_net_total_including_a_non_zero_round_off(env):
    from app.services.amount_words import rupees_in_words

    bill = env["bills"]["incl"]
    assert bill["round_off"] != 0
    _, doc = get_invoice(env, bill)
    assert doc.row("words")[0]["text"].endswith(rupees_in_words(bill["net_total"]))
    positive = [b for b in env["bills"].values() if b["round_off"] > 0]
    for other in positive[:1]:
        _, other_doc = get_invoice(env, other)
        assert other_doc.row("words")[0]["text"].endswith(rupees_in_words(other["net_total"]))


# ---------- 12. out-of-state buyer ----------
def test_out_of_state_buyer_keeps_the_shop_state_as_place_of_supply_and_never_prints_igst(env):
    html, doc = get_invoice(env, env["bills"]["oos"])
    assert doc.row("place_of_supply")[0]["text"].endswith("Assam - 18")
    assert "Maharashtra" in doc.row("buyer_state")[0]["text"]
    assert "IGST" not in html and "igst" not in html.lower()


# ---------- 13 / 14. title and zero rate ----------
def test_title_is_tax_invoice_for_taxed_or_mixed_bills_and_bill_of_supply_only_when_all_zero(env):
    for key in ("incl", "excl", "plain"):
        assert doc_title(env, key) == "TAX INVOICE"
    assert doc_title(env, "zero") == "BILL OF SUPPLY"


def doc_title(env, key):
    _, doc = get_invoice(env, env["bills"][key])
    return doc.block("title")[0]["text"].split("(")[0].strip()


def test_unclassified_zero_line_prints_plain_zero_percent_and_no_exemption_wording(env):
    html, doc = get_invoice(env, env["bills"]["zero"])
    tea = line_cells(doc, 1)
    assert "0%" in tea["cgst"] and "0%" in tea["sgst"]
    lowered = doc.text.lower()
    for word in ("nil", "exempt", "non-gst"):
        assert word not in lowered


# ---------- 15. copy label ----------
def test_copy_label_in_title_block_and_footer_and_bad_value_is_422(env):
    bill = env["bills"]["plain"]
    _, original = get_invoice(env, bill, copy="original")
    assert "ORIGINAL FOR RECIPIENT" in original.block("copy")[0]["text"]
    assert "DUPLICATE" not in original.text
    for copy in ("duplicate", None):
        _, doc = get_invoice(env, bill, copy=copy)
        assert "DUPLICATE" in doc.block("copy")[0]["text"]
        assert "DUPLICATE" in doc.block("footer")[0]["text"]
        assert "ORIGINAL FOR RECIPIENT" not in doc.text
    client = env["client"]
    assert client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5&copy=other").status_code == 422


# ---------- 16. walk-in ----------
def test_walk_in_bill_prints_walk_in_customer_without_buyer_gstin_and_with_place_of_supply(env):
    _, doc = get_invoice(env, env["bills"]["walkin"])
    assert "Walk-in customer" in doc.row("buyer_name")[0]["text"]
    assert doc.row("buyer_gstin") == [] and doc.row("buyer_state") == []
    assert doc.row("place_of_supply")[0]["text"].endswith("Assam - 18")


# ---------- 17. payment line ----------
def test_payment_line_for_cash_and_credit_upi_only_and_cash_with_change(env):
    bill = env["bills"]["incl"]
    _, doc = get_invoice(env, bill)
    paid = doc.row("paid")[0]["text"]
    on_credit = doc.row("on_credit")[0]["text"]
    non_credit = [p for p in bill["payments"] if p["mode"] != "credit"]
    assert bill["credit_due"] > 0
    for p in non_credit:
        assert p["mode"].lower() in paid.lower() and has_amount(paid, p["amount"])
    assert has_amount(on_credit, bill["credit_due"]) and "On credit" in on_credit
    assert sum(p["amount"] for p in non_credit) + bill["credit_due"] == bill["net_total"]
    for p in bill["payments"]:
        if p["tendered"] is not None:
            assert not has_amount(doc.text, p["tendered"]) or p["tendered"] == p["amount"]
    assert "Change" not in doc.text and "tendered" not in doc.text.lower() and "Cash received" not in doc.text


def test_cash_only_bill_has_no_on_credit_line_and_upi_only_prints_the_mode(env):
    cash_only = env["bills"]["cash_only"]
    _, doc = get_invoice(env, cash_only)
    assert cash_only["credit_due"] == 0
    assert doc.row("on_credit") == []
    assert has_amount(doc.row("paid")[0]["text"], cash_only["net_total"])
    client = env["client"]
    ids = env["ids"]
    base = {"customer_id": None, "lines": [{"item_id": ids["A5-BISC"], "qty_milli": 1000}]}
    preview = client.post("/api/bills/preview", json={**base, "payments": [{"mode": "upi", "amount": 1}]}).json()
    upi = client.post("/api/bills", json={**base, "payments": [{"mode": "upi", "amount": preview["net_total"]}]},
                      headers={"Idempotency-Key": f"a5-upi-{uuid4()}"}).json()
    _, upi_doc = get_invoice(env, upi)
    assert "upi" in upi_doc.row("paid")[0]["text"].lower() and has_amount(upi_doc.row("paid")[0]["text"], upi["net_total"])


# ---------- 19. HSN banner ----------
def test_blank_hsn_line_prints_a_dash_and_a_screen_only_banner(env):
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET hsn = '' WHERE bill_id = ? AND line_no = 1", (env["bills"]["plain"]["id"],))
    html, doc = get_invoice(env, env["bills"]["plain"])
    assert line_cells(doc, 1)["hsn"] == "-"
    banner = doc.banner("hsn")
    assert len(banner) == 1
    assert re.search(r"@media\s+print\s*\{[^}]*\[data-banner\][^}]*display\s*:\s*none", html.replace("\n", "")) or \
        re.search(r"@media\s+print[^{]*\{.*?data-banner.*?display\s*:\s*none", html, re.S)


# ---------- 20. escaping ----------
def test_dynamic_text_is_escaped_everywhere(env):
    nasty = '<script>x</script> & "q"'
    for key in ("shop_name", "shop_address", "shop_tagline", "shop_phone", "shop_email", "shop_fssai"):
        _set_setting(env["db"], key, nasty)
    _exec(env["db"], "UPDATE customers SET name = ?, address = ? WHERE id = 701", (nasty, nasty))
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET product = ? WHERE bill_id = ?", (nasty, env["bills"]["plain"]["id"]))
    html, _ = get_invoice(env, env["bills"]["plain"])
    assert "<script>x</script>" not in html
    assert "<script" not in html.lower()
    assert "&lt;script&gt;x&lt;/script&gt;" in html
    assert "&amp;" in html


# ---------- 21 / 23. line breaks and blanks ----------
def test_multi_line_addresses_keep_their_line_breaks(env):
    html, doc = get_invoice(env, env["bills"]["plain"])
    assert re.search(r"1 Test Road\s*<br\s*/?>\s*Testville 000000", html)
    assert re.search(r"5 Buyer Lane\s*<br\s*/?>\s*Buyerville", html)


def test_blank_phone_email_fssai_and_tagline_print_nothing_and_no_stray_separators(env):
    for key in ("shop_phone", "shop_email", "shop_fssai", "shop_tagline"):
        _set_setting(env["db"], key, "")
    _, doc = get_invoice(env, env["bills"]["plain"])
    seller = doc.block("seller")[0]["text"]
    for label in ("Phone", "Email", "FSSAI"):
        assert label not in seller
    assert "Dummy tagline" not in doc.text
    assert not re.search(r"(\||·|,)\s*(\||·|,)", seller)
    assert not seller.rstrip().endswith(("|", "·", ","))


# ---------- 22. no operational/return text ----------
def test_no_return_banner_and_no_operational_copy_text_even_after_a_partial_return(env):
    client = env["client"]
    bill = env["bills"]["incl"]
    returned = client.post("/api/returns", json={
        "bill_id": bill["id"], "refund_mode": "cash", "approved_by": bill["cashier_id"], "reason": "Partial",
        "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 500}]})
    assert returned.status_code == 201, returned.text
    html, _ = get_invoice(env, bill)
    for text in ("RETURN RECORDED", "Returned ", "Operational copy", "operational copy", "not a GST tax-invoice"):
        assert text not in html


# ---------- G3: the tax invoice never carries the receipt's disclaimer ----------
def test_tax_invoice_does_not_say_not_a_tax_invoice(env):
    html, _ = get_invoice(env, env["bills"]["plain"])
    assert "NOT A TAX INVOICE" not in html.upper()


# ---------- 24. no hard-coded identity ----------
def test_no_hard_coded_shop_identity_in_output_or_source(env):
    html, _ = get_invoice(env, env["bills"]["plain"])
    assert "Dummy Mart" in html
    assert "AxomKart" not in html
    sources = [BACKEND / "app" / "services" / name for name in ("invoice_a5_render.py", "invoice_data.py")]
    for source in sources:
        text = source.read_text(encoding="utf-8")
        assert "AxomKart" not in text, source.name
        assert not re.search(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b", text), source.name
        assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), source.name
        assert not re.search(r"\b\d{10}\b", text), source.name


# ---------- 25 / 26. live reads and the customer lock ----------
def test_shop_name_changed_after_the_sale_shows_on_the_reprint(env):
    _, before = get_invoice(env, env["bills"]["plain"])
    assert "Dummy Mart" in before.block("seller")[0]["text"]
    _set_setting(env["db"], "shop_name", "Renamed Mart")
    _, after = get_invoice(env, env["bills"]["plain"])
    assert "Renamed Mart" in after.block("seller")[0]["text"]
    assert "Dummy Mart" not in after.block("seller")[0]["text"]


def test_gstin_customer_name_cannot_be_edited_after_a_bill_so_the_buyer_block_is_stable(env):
    client = env["client"]
    _, before = get_invoice(env, env["bills"]["plain"])
    changed = client.put("/api/customers/701", json={"code": "A5-C1", "name": "Edited Name", "address": "Elsewhere"})
    assert changed.status_code in (400, 403, 409, 422), changed.text
    _, after = get_invoice(env, env["bills"]["plain"])
    assert before.block("buyer")[0]["text"] == after.block("buyer")[0]["text"]


# ---------- 27. batch split ----------
def test_batch_split_item_prints_two_rows_counts_once_and_summary_totals_match_the_printed_lines(env):
    bill = env["bills"]["incl"]
    first = bill["lines"][0]
    _allow_bill_line_edits(env["db"])
    con = sqlite3.connect(env["db"])
    try:
        cols = [d[0] for d in con.execute("SELECT * FROM bill_lines LIMIT 0").description]
        data = dict(zip(cols, con.execute("SELECT * FROM bill_lines WHERE id = ?", (first["id"],)).fetchone()))
        data.pop("id")
        data["line_no"] = 4                              # a second saved line for the same item, as a batch split saves it
        con.execute(f"INSERT INTO bill_lines({','.join(data)}) VALUES ({','.join('?' * len(data))})", list(data.values()))
        con.commit()
    finally:
        con.close()
    _, doc = get_invoice(env, bill)
    assert len(doc.cells("desc")) == 4
    assert re.search(r"\b3\b", doc.row("total_items")[0]["text"])          # the item is counted once
    printed = {col: sum(_to_paise(c["text"]) for c in doc.cells(col)) for col in ("taxable",)}
    summary = {col: sum(_to_paise(c["text"]) for c in doc.cells(f"h_{col}")) for col in ("taxable",)}
    assert printed["taxable"] == summary["taxable"] > 0
    assert any("data-hsn-row" in e["attrs"] for e in doc.found)


def _to_paise(text):
    digits = re.sub(r"[^\d.]", "", text.split()[0] if text.split() else "0")
    return round(float(digits or 0) * 100)


# ---------- 28 / 29. M6 unchanged ----------
def _lf_sha256(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_m6_renderers_are_byte_for_byte_unchanged():
    services = BACKEND / "app" / "services"
    # receipt_render.py: pin deliberately updated by G3 (adds the NOT A TAX INVOICE line); was e74c12ec...fcd97.
    # Updated again by P1G2 S3 (shop identity block, 80 mm compact layout and tax summary); was bab57187...aa0d1 (S2 tag).
    # Updated by the P1G2 S3 print fixes (A5 receipt compact print CSS so a four-item sale fits one sheet); was e91f3823...8925d (S3).
    # Updated again by print fix 2 (A5 totals group wrapped in one break-inside:avoid block); was 0cc98394...50aae (f39d24b).
    # Updated for the Other payment reference line; was cdf6cdd3...e7ce8.
    # Updated again to wrap long Other references in 80 mm and A5 receipts; was f6c79760...21590.
    assert _lf_sha256(services / "receipt_render.py") == "96a866794e604ac3443511139fa693e7d12b46d3679b783c9247370e319bc501"
    # return_note_render.py: updated for the GST credit note (legacy notes render as before); was dc324fb2...e108.
    # Re-pinned for the sales return credit work at 02b3940; was bb83e3a2...ed9cd.
    assert _lf_sha256(services / "return_note_render.py") == "d219f7501403aaa0facbe6c6b850c52d8578c07d149ad64b6be7df150452b274"


# ---------- 30. API behaviour ----------
def test_invoice_print_returns_200_for_cashier_and_viewer_and_errors_for_bad_bills(env):
    client = env["client"]
    owner, cashier, viewer = env["users"]
    bill = env["bills"]["plain"]
    for user in (cashier, viewer):
        with client.acting_as(user):
            assert client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5").status_code == 200
    assert client.get(f"/api/bills/{bill['id'] + 9999}/print?format=invoice_a5").status_code == 404
    voided = client.post(f"/api/bills/{env['bills']['zero']['id']}/void", json={
        "refund_mode": "cash", "approved_by": owner, "reason": "Test void"})
    assert voided.status_code == 201, voided.text
    assert client.get(f"/api/bills/{env['bills']['zero']['id']}/print?format=invoice_a5").status_code == 409
    _exec(env["db"], "INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,igst,round_off,"
                     "net_total,credit_due,status) VALUES('OPEN-1','2026-11-02 10:00:00',NULL,?, 'inclusive',0,0,0,0,0,0,0,'open')",
          (cashier,))
    open_id = _q(env["db"], "SELECT id FROM bills WHERE invoice_no='OPEN-1'")[0][0]
    assert client.get(f"/api/bills/{open_id}/print?format=invoice_a5").status_code == 409
    assert client.get(f"/api/bills/{bill['id']}/print?format=letter").status_code == 422
    with client.anonymous():
        assert client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5").status_code == 401


@pytest.mark.parametrize(("key", "blank", "word"), [
    ("shop_name", "shop_name", "name"), ("shop_address", "shop_address", "address"), ("shop_gstin", "shop_gstin", "GSTIN"),
])
def test_blank_shop_details_refuse_the_invoice_only_and_the_message_is_for_the_cashier(env, key, blank, word):
    bill = env["bills"]["plain"]
    _set_setting(env["db"], blank, "  ")
    response = env["client"].get(f"/api/bills/{bill['id']}/print?format=invoice_a5")
    assert response.status_code == 409
    assert response.headers["content-type"].startswith("text/html")
    assert word in response.text
    assert "Ask the owner" in response.text and "Company profile" in response.text
    for fmt in ("80mm", "a5"):                       # receipts are not affected by blank shop details
        assert env["client"].get(f"/api/bills/{bill['id']}/print?format={fmt}").status_code == 200


def test_one_message_lists_every_missing_item(env):
    for key in ("shop_address", "shop_gstin"):
        _set_setting(env["db"], key, "")
    response = env["client"].get(f"/api/bills/{env['bills']['plain']['id']}/print?format=invoice_a5")
    assert response.status_code == 409
    assert "address" in response.text and "GSTIN" in response.text


def test_a_saved_igst_refuses_the_invoice_rather_than_hiding_it(env):
    bill = env["bills"]["plain"]
    _allow_bill_line_edits(env["db"])
    _exec(env["db"], "UPDATE bill_lines SET igst = 5, line_total = line_total + 5 WHERE bill_id = ? AND line_no = 1", (bill["id"],))
    response = env["client"].get(f"/api/bills/{bill['id']}/print?format=invoice_a5")
    assert response.status_code == 409


# ---------- 31. print writes nothing ----------
def _snapshot(db_path):
    con = sqlite3.connect(db_path)
    try:
        snap = {}
        for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            if table == "settings":
                snap[table] = con.execute("SELECT key, value FROM settings WHERE key NOT LIKE 'auth:session:%' ORDER BY key").fetchall()
            else:
                snap[table] = con.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
        return snap
    finally:
        con.close()


def test_printing_an_invoice_writes_nothing_and_post_is_405(env):
    bill = env["bills"]["incl"]
    before = _snapshot(env["db"])
    for copy in ("original", "duplicate"):
        assert env["client"].get(f"/api/bills/{bill['id']}/print?format=invoice_a5&copy={copy}").status_code == 200
    assert env["client"].post(f"/api/bills/{bill['id']}/print?format=invoice_a5").status_code == 405
    assert _snapshot(env["db"]) == before


# ---------- 41. walk-in banner ----------
def test_walk_in_invoice_has_a_screen_only_banner_and_a_customer_bill_has_none(env):
    html, doc = get_invoice(env, env["bills"]["walkin"])
    banner = doc.banner("walkin")
    assert len(banner) == 1
    assert "Walk-in sale: no buyer details. Choose a customer before saving the sale." in banner[0]["text"]
    assert re.search(r"@media\s+print[^{]*\{.*?data-banner.*?display\s*:\s*none", html, re.S)
    assert "Walk-in customer" in doc.row("buyer_name")[0]["text"]
    _, with_customer = get_invoice(env, env["bills"]["plain"])
    assert with_customer.banner("walkin") == []


# ---------- 42. no way to change a saved bill's customer ----------
def test_no_route_changes_a_saved_bills_customer():
    allowed = {("POST", "/api/bills/preview"), ("POST", "/api/bills"), ("POST", "/api/bills/{bill_id}/void")}
    seen = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api/bills"):
            continue
        for method in getattr(route, "methods", set()) - {"GET", "HEAD", "OPTIONS"}:
            seen.add((method, path))
    assert seen == allowed, seen ^ allowed


def test_every_update_of_bills_in_backend_app_sets_only_status():
    # The whole SET clause is read (up to WHERE or the closing quote of the SQL string), not just the first column,
    # so "SET status = ..., customer_id = ..." is caught.
    pattern = re.compile(r"""update\s+["`\[]?bills["`\]]?\s+set\s+(.*?)(?:\bwhere\b|")""", re.I | re.S)
    found = []
    for path in sorted((BACKEND / "app").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in pattern.finditer(text):
            found.append((path.name, tuple(re.findall(r"(\w+)\s*=", match.group(1)))))
    assert found == [("billing.py", ("status",))], found


def test_customer_id_is_unchanged_by_printing_or_editing_the_customers_phone(env):
    client = env["client"]
    bill = env["bills"]["incl"]
    before = _q(env["db"], "SELECT customer_id FROM bills WHERE id = ?", (bill["id"],))
    for fmt in ("80mm", "a5", "invoice_a5"):
        assert client.get(f"/api/bills/{bill['id']}/print?format={fmt}").status_code == 200
    client.put("/api/customers/701", json={"code": "A5-C1", "name": "Assam Trader <b>", "phone": "0000000001"})
    assert _q(env["db"], "SELECT customer_id FROM bills WHERE id = ?", (bill["id"],)) == before


# ---------- 44. format names ----------
def test_format_names_invoice_a5_is_accepted_plain_invoice_is_not_and_receipts_ignore_copy(env):
    client = env["client"]
    bill = env["bills"]["plain"]
    assert client.get(f"/api/bills/{bill['id']}/print?format=invoice_a5").status_code == 200
    assert client.get(f"/api/bills/{bill['id']}/print?format=invoice").status_code == 422
    for fmt in ("80mm", "a5"):
        plain = client.get(f"/api/bills/{bill['id']}/print?format={fmt}")
        original = client.get(f"/api/bills/{bill['id']}/print?format={fmt}&copy=original")
        duplicate = client.get(f"/api/bills/{bill['id']}/print?format={fmt}&copy=duplicate")
        assert plain.status_code == original.status_code == duplicate.status_code == 200
        assert plain.text == original.text == duplicate.text
        # P1G2 S3 (B-O3): receipts print the Company profile name (here "Dummy Mart"), not a hard-coded product name
        assert "Dummy Mart" in plain.text and "AxomKart" not in plain.text and "ORIGINAL FOR RECIPIENT" not in plain.text
    assert client.get(f"/api/bills/{bill['id']}/print?format=a5&copy=bad").status_code == 422
