"""P1G2 Slice S3: operational receipt identity and 80 mm layout (design v2 sections 6.4, 7.2, 7.3; owner decisions B-O3, B-O4).

Pinned here:
* B-O3: both operational receipts (80 mm and A5) print the shop name, tagline, address and phone from the Company profile,
  never the GSTIN (nor the email or FSSAI number). A blank name falls back to the product name; a blank address or phone
  prints nothing; nothing here can block a receipt.
* One identity object {name, tagline, address, phone, return_text} is built for the print route by app.services.print_identity.
  It has no logo field in S3. return_text is always blank in S3 (no setting, API or UI exists for it yet).
* B-O4: the 80 mm slip drops the per-line six-cell tax grid for a compact line plus a tax summary by rate built from SAVED line
  values, then item count and (single unit only) total quantity. Totals, tender rows and internal unit labels are unchanged.
* The A5 receipt keeps its per-line grid; it only gets the identity block and the new footer.
* SALES RECEIPT is followed by exactly one NOT A TAX INVOICE; page rules and widths are unchanged.

Not in S3: logo, offers, IGST, A4, GST filing/export, tax calculations, schema, the A5 tax invoice and the credit/debit notes.
"""
import hashlib
import re
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

GSTIN = "18AABCU9603R1ZM"
PROFILE = {
    "shop_name": "Dummy Mart", "shop_tagline": "Fresh every day", "shop_address": "1 Test Road\nTestville 000000",
    "shop_gstin": GSTIN, "shop_gst_state_code": "18", "shop_phone": "0361-000000",
    "shop_email": "shop@example.test", "shop_fssai": "11111111111111",
}
LEAKS = (GSTIN, "shop@example.test", "11111111111111")


# ---------- fixture ----------
def _money(paise):
    from app.services.receipt_render import _money as money
    return money(paise)


def _post_bill(client, lines, customer_id=None):
    body = {"lines": lines}
    if customer_id is not None:
        body["customer_id"] = customer_id
    preview = client.post("/api/bills/preview", json={**body, "payments": [{"mode": "cash", "amount": 1}]})
    assert preview.status_code == 200, preview.text
    paid = preview.json()["net_total"]
    saved = client.post("/api/bills", json={**body, "payments": [{"mode": "cash", "amount": paid, "tendered": paid + 500}]},
                        headers={"Idempotency-Key": f"s3-{uuid4()}"})
    assert saved.status_code == 201, saved.text
    return saved.json()


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "s3.db"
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
            client.seed_user("S3 Owner", "owner")
            ids = {}
            for key, sku, name, unit, price, rate, hsn in (
                ("rice", "S3-RICE", "Rice & Wheat <test>", "kg", 10500, 500, "1006"),
                ("tea", "S3-TEA", "Tea", "box", 10000, 0, "0902"),
                ("soap", "S3-SOAP", "Soap", "pc", 5900, 1800, "3401"),
                ("pen", "S3-PEN", "Pen", "PC", 2000, 1800, "9608"),
            ):
                made = client.post("/api/items", json={
                    "sku": sku, "name": name, "unit": unit, "sell_price": price, "cost_price": 1000,
                    "gst_rate_bp": rate, "hsn": hsn, "allow_fraction": 1 if unit in ("kg", "box") else 0})
                assert made.status_code == 201, made.text
                ids[key] = made.json()["id"]
            customer = client.post("/api/customers", json={"code": "S3-C1", "name": "Print Customer"})
            assert customer.status_code == 201, customer.text
            opening = client.post("/api/opening", json={
                "as_of": "2026-11-01", "cash": 100000,
                "lines": [{"item_id": i, "qty_milli": 50000, "unit_cost": 1000} for i in ids.values()]})
            assert opening.status_code == 201, opening.text
            assert client.put("/api/company-profile", json=PROFILE).status_code == 200
            bills = {
                "mixed": _post_bill(client, [
                    {"item_id": ids["rice"], "qty_milli": 1000, "unit_price": 10575, "discount_bp": 500},
                    {"item_id": ids["tea"], "qty_milli": 1000}], customer.json()["id"]),
                "pcs": _post_bill(client, [
                    {"item_id": ids["soap"], "qty_milli": 2000}, {"item_id": ids["pen"], "qty_milli": 1000}]),
                "multi": _post_bill(client, [
                    {"item_id": ids["rice"], "qty_milli": 1500}, {"item_id": ids["soap"], "qty_milli": 1000},
                    {"item_id": ids["pen"], "qty_milli": 3000}, {"item_id": ids["tea"], "qty_milli": 500}]),
            }
            yield {"client": client, "db": db_path, "ids": ids, "bills": bills}
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def load_identity(db_path):
    from sqlalchemy import create_engine

    from app.services import print_identity
    from app.services.db import Db

    engine = create_engine(f"sqlite:///{Path(db_path).as_posix()}")
    try:
        with engine.connect() as conn:
            return print_identity.load_print_identity(Db(conn))
    finally:
        engine.dispose()


def paise(text):
    digits = re.sub(r"[^\d.-]", "", text)
    sign = -1 if digits.startswith("-") else 1
    rupees, _, cents = digits.lstrip("-").partition(".")
    return sign * (int(rupees or 0) * 100 + int((cents + "00")[:2]))


def set_profile(client, **over):
    response = client.put("/api/company-profile", json={**PROFILE, **over})
    assert response.status_code == 200, response.text


def printed(env, bill, fmt):
    response = env["client"].get(f"/api/bills/{bill['id']}/print?format={fmt}")
    assert response.status_code == 200, response.text
    return response.text


def visible(html):
    body = html[html.index("<body"):]
    body = re.sub(r"<script.*?</script>", "", body, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()


def header_of(html):
    return html[html.index("<header>"):html.index("</header>")]


def snapshot(db_path):
    con = sqlite3.connect(db_path)
    try:
        out = {}
        for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            where = " WHERE key NOT LIKE 'auth:session:%'" if table == "settings" else ""
            out[table] = con.execute(f'SELECT * FROM "{table}"{where} ORDER BY rowid').fetchall()
        return out
    finally:
        con.close()


def rate_rows(html):
    section = html[html.index('<section class="tax-summary">'):]
    section = section[:section.index("</section>")]
    rows = re.findall(r'<div class="tax-rate-row" data-rate-bp="(\d+)">(.*?)</div>', section, flags=re.S)
    parsed = []
    for rate, inner in rows:
        values = dict(re.findall(r"<span>(Taxable|CGST|SGST|IGST) ([^<]+)</span>", inner))
        parsed.append((int(rate), values, inner))
    return parsed


# ---------- A. identity object ----------
def test_identity_object_has_exactly_the_s3_fields_and_no_logo(env):
    identity = load_identity(env["db"])
    assert set(identity) == {"name", "tagline", "address", "phone", "return_text"}
    assert identity["name"] == "Dummy Mart" and identity["tagline"] == "Fresh every day"
    assert identity["address"] == "1 Test Road\nTestville 000000" and identity["phone"] == "0361-000000"
    assert identity["return_text"] == ""


def test_identity_never_carries_gstin_email_or_fssai(env):
    identity = load_identity(env["db"])
    assert not any(leak in str(value) for value in identity.values() for leak in LEAKS)
    source = (BACKEND / "app" / "services" / "print_identity.py").read_text(encoding="utf-8")
    for key in ("shop_gstin", "shop_email", "shop_fssai", "logo"):
        assert key not in source


def test_blank_name_falls_back_to_the_product_name_and_blank_fields_print_nothing(env):
    con = sqlite3.connect(env["db"])
    con.execute("UPDATE settings SET value='   ' WHERE key='shop_name'")
    con.execute("UPDATE settings SET value='' WHERE key IN ('shop_address','shop_phone','shop_tagline')")
    con.commit()
    con.close()
    for fmt in ("80mm", "a5"):
        html = printed(env, env["bills"]["mixed"], fmt)
        head = header_of(html)
        assert "<h1>AxomKart</h1>" in head
        assert "Phone" not in head and "shop-address" not in head and "shop-tagline" not in head
        assert "Thank you for shopping at AxomKart" in html


def test_return_text_comes_from_no_setting_in_s3(env):
    con = sqlite3.connect(env["db"])
    for key in ("receipt_return_text", "receipt_footer_text", "shop_return_text"):
        con.execute("INSERT INTO settings(key, value) VALUES (?, 'Returns accepted within 7 days')", (key,))
    con.commit()
    con.close()
    assert load_identity(env["db"])["return_text"] == ""
    for fmt in ("80mm", "a5"):
        assert "Returns accepted" not in printed(env, env["bills"]["mixed"], fmt)


# ---------- B. identity on both receipts (B-O3) ----------
@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_receipt_header_prints_profile_name_tagline_address_phone_in_order(env, fmt):
    html = printed(env, env["bills"]["mixed"], fmt)
    head = header_of(html)
    assert "<h1>Dummy Mart</h1>" in head
    assert "Fresh every day" in head and "1 Test Road<br>Testville 000000" in head and "Phone: 0361-000000" in head
    order = [head.index(x) for x in ("Dummy Mart", "Fresh every day", "1 Test Road", "Phone: 0361-000000", "SALES RECEIPT", "NOT A TAX INVOICE")]
    assert order == sorted(order)
    assert "AxomKart" not in html and "AxomKart V4" not in html


@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_sales_receipt_then_exactly_one_not_a_tax_invoice(env, fmt):
    html = printed(env, env["bills"]["mixed"], fmt)
    head = header_of(html)
    assert head.index("SALES RECEIPT") < head.index("NOT A TAX INVOICE")
    assert html.count("NOT A TAX INVOICE") == 1 and html.count("SALES RECEIPT") == 1
    assert "Operational copy from the saved sale" in head


@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_receipt_never_prints_gstin_email_or_fssai(env, fmt):
    for key in ("mixed", "pcs", "multi"):
        html = printed(env, env["bills"][key], fmt)
        assert not any(leak in html for leak in LEAKS)
        assert "GSTIN" not in visible(html).upper()


@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_hostile_profile_text_is_escaped(env, fmt):
    set_profile(env["client"], shop_name="<script>alert(1)</script>&Co", shop_tagline="<b>t</b>",
                shop_address="<img src=x onerror=1>\nLine \"2\"", shop_phone="<i>9</i>", shop_gstin="", shop_email="")
    html = printed(env, env["bills"]["mixed"], fmt)
    assert "<script>alert(1)" not in html and "<img" not in html and "<b>t</b>" not in html and "<i>9</i>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;&amp;Co" in html
    assert "&lt;img src=x onerror=1&gt;<br>Line &quot;2&quot;" in html
    assert "Thank you for shopping at &lt;script&gt;" in html


@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_reprint_uses_the_current_profile(env, fmt):
    set_profile(env["client"], shop_name="Renamed Store")
    html = printed(env, env["bills"]["mixed"], fmt)
    assert "<h1>Renamed Store</h1>" in html and "Dummy Mart" not in html


def test_missing_gstin_or_address_never_blocks_a_receipt_but_still_blocks_the_tax_invoice(env):
    set_profile(env["client"], shop_gstin="", shop_address="")
    for fmt in ("80mm", "a5"):
        assert env["client"].get(f"/api/bills/{env['bills']['mixed']['id']}/print?format={fmt}").status_code == 200
    blocked = env["client"].get(f"/api/bills/{env['bills']['mixed']['id']}/print?format=invoice_a5")
    assert blocked.status_code == 409 and "cannot be printed yet" in blocked.text


@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_footer_is_a_neutral_thank_you_with_the_shop_name(env, fmt):
    html = printed(env, env["bills"]["mixed"], fmt)
    footer = html[html.index("<footer>"):html.index("</footer>")]
    assert "<b>Thank you for shopping at Dummy Mart</b>" in footer
    assert "E. &amp; O.E." in footer and "Operational copy · not a GST tax-invoice format" in footer
    assert "AxomKart" not in footer


def test_page_rules_and_widths_are_unchanged(env):
    small = printed(env, env["bills"]["mixed"], "80mm")
    assert "@page{size:auto;margin:3mm}" in small and ".paper{width:74mm" in small
    assert ".line-sub,.return-note{overflow-wrap:anywhere}" in small
    a5 = printed(env, env["bills"]["mixed"], "a5")
    assert "@page{size:A5 portrait;margin:10mm}" in a5 and ".paper{width:128mm" in a5


def test_printing_a_receipt_writes_nothing(env):
    before = snapshot(env["db"])
    for fmt in ("80mm", "a5"):
        for key in ("mixed", "pcs", "multi"):
            printed(env, env["bills"][key], fmt)
    assert snapshot(env["db"]) == before


# ---------- C. 80 mm layout (B-O4) ----------
def items_section(html):
    return html[html.index('<section class="items">'):html.index("</section>", html.index('<section class="items">'))]


def test_80mm_drops_the_per_line_tax_grid_but_a5_keeps_it(env):
    small = items_section(printed(env, env["bills"]["multi"], "80mm"))
    assert "line-breakdown" not in small and "<span>CGST" not in small and "<span>Taxable" not in small
    big = items_section(printed(env, env["bills"]["multi"], "a5"))
    assert big.count('class="line-breakdown"') == 4 and big.count("<span>CGST ") == 4


def test_80mm_compact_line_shows_name_total_qty_unit_rate_hsn_and_discount_only_when_present(env):
    bill = env["bills"]["mixed"]
    html = printed(env, bill, "80mm")
    rice_line, tea_line = (bill["lines"][0], bill["lines"][1])
    section = items_section(html)
    articles = section.split("<article")[1:]
    assert len(articles) == 2
    rice, tea = articles
    assert "<b>Rice &amp; Wheat &lt;test&gt;</b>" in rice and f"<span>{_money(rice_line['line_total'])}</span>" in rice
    assert f"1.000 kg × {_money(rice_line['unit_price'])}" in rice          # internal unit label kept
    assert "HSN 1006 · 5% GST" in rice and f"Discount {_money(rice_line['discount'])}" in rice
    assert rice_line["discount"] > 0
    assert "1.000 box × " in tea and "HSN 0902 · 0% GST" in tea and "Discount" not in tea


def test_80mm_internal_unit_labels_are_kept_as_saved(env):
    html = printed(env, env["bills"]["multi"], "80mm")
    for label in ("kg", "pc", "PC", "box"):
        assert re.search(rf"\d+\.\d{{3}} {label} × ", html), label


def test_80mm_tax_summary_by_rate_is_built_from_saved_lines_and_matches_the_header(env):
    bill = env["bills"]["multi"]
    html = printed(env, bill, "80mm")
    rows = rate_rows(html)
    assert [r[0] for r in rows] == [0, 500, 1800]
    for rate, values, inner in rows:
        mine = [ln for ln in bill["lines"] if ln["gst_rate_bp"] == rate]
        for label, field in (("Taxable", "taxable"), ("CGST", "cgst"), ("SGST", "sgst"), ("IGST", "igst")):
            assert values[label] == _money(sum(ln[field] for ln in mine)), (rate, label)
    assert sum(1 for ln in bill["lines"] if ln["gst_rate_bp"] == 1800) == 2        # two lines merge into one rate row
    for label, field in (("Taxable", "taxable"), ("CGST", "cgst"), ("SGST", "sgst"), ("IGST", "igst")):
        total = sum(paise(v[label]) for _, v, _i in rows)
        assert total == sum(ln[field] for ln in bill["lines"]) == bill[field], field
    assert "Tax summary by rate" in html
    assert html.index('class="items"') < html.index('class="tax-summary"') < html.index('class="amounts"')
    assert "Tax summary by rate" not in printed(env, bill, "a5") and 'class="tax-summary"' not in printed(env, bill, "a5")


def test_80mm_totals_tender_and_credit_rows_are_the_saved_values(env):
    bill = env["bills"]["mixed"]
    html = printed(env, bill, "80mm")
    for label, field in (("Taxable", "taxable"), ("CGST", "cgst"), ("SGST", "sgst"), ("IGST", "igst"),
                         ("Round off", "round_off"), ("Bill total", "net_total"), ("Credit given on this sale", "credit_due"),
                         ("Change", "change_due")):
        assert f"<span>{label}</span><b>{_money(bill[field])}</b>" in html
    pay = bill["payments"][0]
    assert f'<div class="payment-row"><span>cash</span><b>{_money(pay["amount"])}</b>' in html
    assert f"Cash received {_money(pay['tendered'])} · Change {_money(pay['change'])}" in html
    assert 'amount-row grand-total' in html


def test_80mm_counts_single_unit_total_quantity_only(env):
    pcs = printed(env, env["bills"]["pcs"], "80mm")
    # soap "pc" and pen "PC": same unit ignoring case -> a total quantity is printed, as the A5 tax invoice rule does
    assert '<div><span>Items</span><b>2</b></div>' in pcs
    assert '<div><span>Total quantity</span><b>3.000 pc</b></div>' in pcs
    multi = printed(env, env["bills"]["multi"], "80mm")
    assert '<div><span>Items</span><b>4</b></div>' in multi and "Total quantity" not in multi
    assert 'class="counts"' not in printed(env, env["bills"]["pcs"], "a5")


def test_80mm_counts_match_the_existing_tax_invoice_rules():
    from app.services import invoice_data
    from app.services.receipt_render import item_count_and_total

    batch_split = [{"item_id": 1, "qty_milli": 1000, "unit": "kg"}, {"item_id": 1, "qty_milli": 500, "unit": "KG"},
                   {"item_id": 2, "qty_milli": 250, "unit": " kg "}]
    blank = [{"item_id": 1, "qty_milli": 1000, "unit": ""}, {"item_id": 2, "qty_milli": 1000, "unit": ""}]
    mixed = [{"item_id": 1, "qty_milli": 1000, "unit": "kg"}, {"item_id": 2, "qty_milli": 1000, "unit": "pc"}]
    for lines in (batch_split, blank, mixed):
        count, total = item_count_and_total(lines)
        assert count == invoice_data.item_count(lines)
        assert total == invoice_data.total_quantity_milli(lines)
    assert item_count_and_total(batch_split) == (2, 1750)


def test_80mm_partial_return_notes_and_banner_survive(env):
    client, bill = env["client"], env["bills"]["mixed"]
    returned = client.post("/api/returns", json={
        "bill_id": bill["id"], "refund_mode": "cash", "approved_by": bill["cashier_id"], "reason": "part",
        "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 500}]})
    assert returned.status_code == 201, returned.text
    html = printed(env, bill, "80mm")
    assert "Returned 0.500 kg" in html and "RETURN RECORDED · Returned quantities are marked by item." in html
    assert f"<span>Original bill total</span><b>{_money(bill['net_total'])}</b>" in html
    assert header_of(html).count("NOT A TAX INVOICE") == 1


# ---------- D. optional return text ----------
@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_no_return_or_exchange_wording_by_default(env, fmt):
    text = visible(printed(env, env["bills"]["mixed"], fmt)).lower()
    assert "return" not in text and "exchange" not in text and "refund" not in text
    assert 'class="return-text"' not in printed(env, env["bills"]["mixed"], fmt)


@pytest.mark.parametrize("fmt", ["80mm", "a5"])
def test_return_text_slot_when_given_is_escaped_and_capped(env, fmt):
    from app.services import receipt_render

    bill = env["client"].get(f"/api/bills/{env['bills']['mixed']['id']}").json()
    base = {"name": "Dummy Mart", "tagline": "", "address": "", "phone": ""}
    html = receipt_render.render_posted_bill(bill, fmt, {**base, "return_text": "Keep <b>bill</b> & tag\n\n  \nSecond line"})
    block = html[html.index('<section class="return-text">'):]
    block = block[:block.index("</section>")]
    assert "Keep &lt;b&gt;bill&lt;/b&gt; &amp; tag<br>Second line" in block and "<b>bill</b>" not in html
    many = "\n".join(f"L{n}" for n in range(1, 11))
    block = receipt_render.render_posted_bill(bill, fmt, {**base, "return_text": many})
    assert [f"L{n}" in block for n in range(1, 8)] == [True] * 6 + [False]
    long_html = receipt_render.render_posted_bill(bill, fmt, {**base, "return_text": "Z" * 400})
    assert long_html.count("Z") == 300
    for blank in ("", "   ", "\n \n"):
        assert 'class="return-text"' not in receipt_render.render_posted_bill(bill, fmt, {**base, "return_text": blank})


def test_render_without_an_identity_still_works_with_the_fallback_name(env):
    from app.services import receipt_render

    bill = env["client"].get(f"/api/bills/{env['bills']['mixed']['id']}").json()
    for fmt in ("80mm", "a5"):
        html = receipt_render.render_posted_bill(bill, fmt)
        assert "<h1>AxomKart</h1>" in html and html.count("NOT A TAX INVOICE") == 1


# ---------- E. real-browser layout (no horizontal overflow); not a printer test ----------
@pytest.mark.parametrize(("fmt", "width"), [("80mm", 280), ("a5", 484)])
def test_long_unbroken_identity_text_does_not_overflow_horizontally(env, fmt, width):
    sync_api = pytest.importorskip("playwright.sync_api")
    set_profile(env["client"], shop_name="N" * 110, shop_tagline="T" * 110, shop_address="A" * 300 + "\n" + "B" * 150,
                shop_phone="9" * 30, shop_gstin="", shop_email="")
    html = printed(env, env["bills"]["multi"], fmt)
    try:
        with sync_api.sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.set_content(html)
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            browser.close()
    except Exception as exc:  # browser not installed on this machine
        pytest.skip(f"Chromium not available: {exc}")
    assert overflow <= 0


# ---------- F. scope guards ----------
def test_company_screen_hints_match_the_new_receipt_policy():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "The shop details print on the A5 tax invoice; the 80 mm slip and the A5 receipt stay operational copies." not in html
    assert "The GSTIN prints on the A5 tax invoice only" in html
    assert "show the shop name, address and phone from this profile" in html


def test_bank_details_are_added_without_schema_or_dependency_changes():
    services = BACKEND / "app" / "services"

    def sha(path):
        return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()

    assert sha(services / "invoice_a5_render.py") == "4194bafb2d19193f1641caa9f7ee64e78c155eb00af80b9a8e13580fc7f3bc43"
    # Slice 06A/06B: invoice_data.py dispatches declared titles by exact rules_version (version 1 historical,
    # version 2 classified, unknown refused) through gst_document_titles; the issued bank-details/layout fields
    # are unchanged. Pin was 06A c43b29eb...145e5.
    assert sha(services / "invoice_data.py") == "977ed76a9685b49aa03835d98f08b155d9e0c53f72445859d2e36b069250cae8"
    assert sha(services / "return_note_render.py") == "d219f7501403aaa0facbe6c6b850c52d8578c07d149ad64b6be7df150452b274"
    assert sha(BACKEND / "app" / "api" / "company_profile.py") == "a4f9494a0e811b56c612379d708e7c877af0164dc8ac0738b4e7028e9ebfb7ec"
    assert hashlib.sha256((ROOT / "schema.sql").read_bytes()).hexdigest() in (ROOT / "FROZEN_SCHEMA_SHA256.txt").read_text().lower()
    versions = sorted(p.name for p in (BACKEND / "alembic" / "versions").glob("*.py") if p.name != "__init__.py")
    assert versions == [
        "0001_schema_baseline.py",
        "0002_gst_supply.py",
        "0003_gst_filing_controls.py",
        "0004_gst_draft_corrections.py",
        "0005_gst_draft_bill_corrections.py",
        "0006_sales_return_credit.py",
        "0007_gst_seller_snapshot_category.py"]
    assert (ROOT / "requirements.txt").read_text().split() == [
        "fastapi==0.115.12", "uvicorn[standard]==0.34.2", "SQLAlchemy==2.0.41", "alembic==1.16.1", "pytest==8.4.0",
        "httpx==0.28.1", "openpyxl==3.1.5"]


def test_no_logo_image_is_emitted_and_company_profile_keys_are_complete(env):
    for fmt in ("80mm", "a5"):
        html = printed(env, env["bills"]["mixed"], fmt)
        assert "<img" not in html and "data:image" not in html
    from app.api.company_profile import PROFILE_KEYS
    assert PROFILE_KEYS == ("shop_name", "shop_trade_name", "shop_address", "shop_gstin", "shop_gst_state_code",
                            "shop_phone", "shop_email", "shop_tagline", "shop_fssai",
                            "shop_bank_name", "shop_account_name", "shop_account_number", "shop_ifsc",
                            "shop_bank_branch")
    assert set(env["client"].get("/api/company-profile").json()) == set(PROFILE_KEYS)
