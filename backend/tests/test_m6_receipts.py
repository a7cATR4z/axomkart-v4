"""M6 printable sales documents use fields returned with the saved bill only."""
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


@pytest.fixture()
def sale_client(tmp_path):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "m6-print.db"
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
            client.seed_user("Print Owner", "owner")
            item = client.post("/api/items", json={
                "sku": "M6-RICE", "name": "Rice & Wheat <test>", "unit": "kg", "sell_price": 10500,
                "cost_price": 5000, "gst_rate_bp": 500, "hsn": "1006", "allow_fraction": 1,
            })
            assert item.status_code == 201, item.text
            tea = client.post("/api/items", json={
                "sku": "M6-TEA", "name": "Tea", "unit": "box", "sell_price": 10000,
                "cost_price": 5000, "gst_rate_bp": 0, "hsn": "0902", "allow_fraction": 1,
            })
            assert tea.status_code == 201, tea.text
            customer = client.post("/api/customers", json={"code": "M6-C1", "name": "Print Customer"})
            assert customer.status_code == 201, customer.text
            opening = client.post("/api/opening", json={
                "as_of": "2026-11-01", "cash": 1000,
                "lines": [
                    {"item_id": item.json()["id"], "qty_milli": 5000, "unit_cost": 5000},
                    {"item_id": tea.json()["id"], "qty_milli": 5000, "unit_cost": 5000},
                ],
            })
            assert opening.status_code == 201, opening.text
            lines = [
                {"item_id": item.json()["id"], "qty_milli": 1000, "unit_price": 10575, "discount_bp": 500},
                {"item_id": tea.json()["id"], "qty_milli": 1000},
            ]
            preview = client.post("/api/bills/preview", json={
                "customer_id": customer.json()["id"], "lines": lines,
                "payments": [{"mode": "cash", "amount": 1}],
            })
            assert preview.status_code == 200, preview.text
            paid = preview.json()["net_total"]
            assert paid == 20000 and preview.json()["round_off"] == -46
            cash_paid = paid // 2
            saved = client.post("/api/bills", json={
                "customer_id": customer.json()["id"], "lines": lines,
                "payments": [
                    {"mode": "cash", "amount": cash_paid, "tendered": cash_paid + 500},
                    {"mode": "credit", "amount": paid - cash_paid},
                ],
            }, headers={"Idempotency-Key": f"m6-receipt-sale-{uuid4()}"})
            assert saved.status_code == 201, saved.text
            assert saved.json()["voided"] is False
            yield client, db_path, saved.json()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _money(paise):
    sign = "-" if paise < 0 else ""
    rupees, cents = divmod(abs(paise), 100)
    digits = str(rupees)
    if len(digits) > 3:
        groups = [digits[-3:]]
        digits = digits[:-3]
        while digits:
            groups.append(digits[-2:])
            digits = digits[:-2]
        grouped_rupees = ",".join(reversed(groups))
    else:
        grouped_rupees = digits
    return f"{sign}₹{grouped_rupees}.{cents:02d}"


def test_money_format_preserves_negative_round_off():
    from app.services.receipt_render import _money

    assert _money(-50) == "-₹0.50"
    assert _money(50) == "₹0.50"
    assert _money(99999) == "₹999.99"
    assert _money(100000) == "₹1,000.00"
    assert _money(9999999) == "₹99,999.99"
    assert _money(10000000) == "₹1,00,000.00"
    assert _money(12345678) == "₹1,23,456.78"
    assert _money(123456700) == "₹12,34,567.00"


def test_line_escapes_unit_and_long_name_layout_can_wrap():
    from app.services.receipt_render import _line

    line_html = _line({
        "product": "X" * 180, "hsn": "1006", "qty_milli": 1000, "unit": "<&",
        "gst_rate_bp": 500, "returned_qty_milli": 0, "line_total": 10000,
        "unit_price": 10000, "discount": 0, "taxable": 9524,
        "cgst": 238, "sgst": 238, "igst": 0,
    })
    assert "&lt;&amp;" in line_html
    assert "<&" not in line_html
    assert "X" * 180 in line_html


def _snapshot(db_path):
    con = sqlite3.connect(db_path)
    try:
        tables = [row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
        snapshot = {}
        for table in tables:
            if table == "settings":
                rows = con.execute(
                    "SELECT key, value FROM settings WHERE key NOT LIKE ? ORDER BY key",
                    ("auth:session:%",),
                ).fetchall()
            else:
                rows = con.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            snapshot[table] = rows
        return snapshot
    finally:
        con.close()


@pytest.mark.parametrize(("print_format", "page_rule"), [("80mm", "80mm"), ("a5", "A5")])
def test_saved_sale_renders_required_receipt_fields_without_writes(sale_client, print_format, page_rule):
    client, db_path, saved = sale_client
    profile = client.put("/api/company-profile", json={
        "shop_name": "AxomKart", "shop_address": "Assam", "shop_gstin": "18ABCDE1234F1Z5",
        "shop_gst_state_code": "18", "shop_phone": "", "shop_email": "",
        "shop_tagline": "", "shop_fssai": "",
    })
    assert profile.status_code == 200, profile.text
    before = _snapshot(db_path)
    response = client.get(f"/api/bills/{saved['id']}/print?format={print_format}")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    assert "Returned " not in html
    assert "RETURN RECORDED" not in html
    assert "FULL RETURN RECORDED" not in html
    assert "overflow-wrap:anywhere" in html
    assert "<b>Bill no.</b>" in html
    assert "<b>Invoice</b>" not in html
    assert "18ABCDE1234F1Z5" not in html
    assert f"<span>Bill total</span><b>{_money(saved['net_total'])}</b>" in html

    for value in (
        "AxomKart", "Operational copy from the saved sale", "not a GST tax-invoice format",
        saved["invoice_no"], saved["bill_at"], "Customer ID " + str(saved["customer_id"]),
        "Cashier ID", str(saved["cashier_id"]),
        "Rice &amp; Wheat &lt;test&gt;", "1006", "kg", "Tea", "0902", "box",
        "cash", "credit", "E. &amp; O.E.",
    ):
        assert value in html
    for label, field in (
        ("Taxable", "taxable"), ("CGST", "cgst"), ("SGST", "sgst"), ("IGST", "igst"),
        ("Round off", "round_off"), ("Bill total", "net_total"),
        ("Credit given on this sale", "credit_due"), ("Change", "change_due"),
    ):
        assert f"<span>{label}</span><b>{_money(saved[field])}</b>" in html
    assert "<span>Round off</span><b>-₹0.46</b>" in html
    for line in saved["lines"]:
        quantity = f"{line['qty_milli'] // 1000}.{line['qty_milli'] % 1000:03d} {line['unit']}"
        whole_rate, rate_fraction = divmod(line["gst_rate_bp"], 100)
        rate_text = f"{whole_rate}.{rate_fraction:02d}".rstrip("0").rstrip(".") + "%"
        assert rate_text in html
        assert f"<span>{_money(line['line_total'])}</span>" in html
        if print_format == "80mm":
            # P1G2 S3 (B-O4): compact line "qty unit x rate"; the per-line tax grid moved to the tax summary by rate
            assert f"{quantity} × {_money(line['unit_price'])}" in html
            assert "line-breakdown" not in html.split('<section class="items">')[1].split("</section>")[0]
            continue
        assert f"Qty {quantity}" in html
        for label, field in (
            ("Unit", "unit_price"), ("Discount", "discount"), ("Taxable", "taxable"),
            ("CGST", "cgst"), ("SGST", "sgst"), ("IGST", "igst"),
        ):
            assert f"<span>{label} {_money(line[field])}</span>" in html, (field, line[field])
    for payment in saved["payments"]:
        assert f"<span>{payment['mode']}</span><b>{_money(payment['amount'])}</b>" in html
        if payment["tendered"] is not None:
            assert f"Cash received {_money(payment['tendered'])} · Change {_money(payment['change'])}" in html
    if print_format == "80mm":
        assert "@page{size:auto;margin:3mm}" in html
        assert ".paper{width:74mm" in html
        assert ".line-sub,.return-note{overflow-wrap:anywhere}" in html
    else:
        assert page_rule in html
        assert "@page{size:A5 portrait;margin:10mm}" in html
        assert ".paper{width:128mm" in html
    assert "Authorised signatory" not in html
    assert "<script>" not in html
    assert _snapshot(db_path) == before


@pytest.mark.parametrize("print_format", ["80mm", "a5"])
def test_sales_receipt_visibly_says_not_a_tax_invoice(sale_client, print_format):
    """G3: both sales receipts carry a visible NOT A TAX INVOICE statement in the header block."""
    client, _db_path, saved = sale_client
    response = client.get(f"/api/bills/{saved['id']}/print?format={print_format}")
    assert response.status_code == 200, response.text
    html = response.text
    header = html[html.index("<header>"):html.index("</header>")]
    assert "NOT A TAX INVOICE" in header
    assert header.index("SALES RECEIPT") < header.index("NOT A TAX INVOICE")
    assert html.count("NOT A TAX INVOICE") == 1          # visible text only: not in title, style or script
    visible_before_meta = html[html.index("<body"):html.index('<section class="meta">')]
    assert "NOT A TAX INVOICE" in visible_before_meta
    style = html[html.index("<style>"):html.index("</style>")]
    assert "not-tax-invoice" in style and "display:none" not in style.split("not-tax-invoice")[1].split("}")[0]


def test_print_endpoint_requires_login_and_rejects_other_formats(sale_client):
    client, db_path, saved = sale_client
    with client.anonymous():
        response = client.get(f"/api/bills/{saved['id']}/print?format=80mm")
    assert response.status_code == 401
    before = _snapshot(db_path)
    method = client.post(f"/api/bills/{saved['id']}/print?format=80mm")
    assert method.status_code == 405
    assert _snapshot(db_path) == before
    invalid = client.get(f"/api/bills/{saved['id']}/print?format=letter")
    assert invalid.status_code == 422
    assert _snapshot(db_path) == before


def test_partial_return_is_disclosed_and_default_print_format_is_80mm(sale_client):
    client, _, saved = sale_client
    returned = client.post("/api/returns", json={
        "bill_id": saved["id"], "refund_mode": "cash", "approved_by": saved["cashier_id"],
        "reason": "Customer returned part", "lines": [
            {"bill_line_id": saved["lines"][0]["id"], "qty_milli": 500},
            {"bill_line_id": saved["lines"][1]["id"], "qty_milli": 250},
        ],
    })
    assert returned.status_code == 201, returned.text
    response = client.get(f"/api/bills/{saved['id']}/print")
    assert response.status_code == 200
    assert '<div class="return-banner">RETURN RECORDED · Returned quantities are marked by item.</div>' in response.text
    assert "FULL RETURN RECORDED" not in response.text
    assert f"<span>Original bill total</span><b>{_money(saved['net_total'])}</b>" in response.text
    rice_line = response.text.split("Rice &amp; Wheat &lt;test&gt;", 1)[1].split("</article>", 1)[0]
    tea_line = response.text.split("<b>Tea</b>", 1)[1].split("</article>", 1)[0]
    assert "Returned 0.500 kg" in rice_line
    assert "Returned 0.250 box" not in rice_line
    assert "Returned 0.250 box" in tea_line
    assert "Returned 0.500 kg" not in tea_line


def test_credit_note_renders_saved_return_as_escaped_read_only_operational_copy(sale_client):
    client, db_path, saved = sale_client
    returned = client.post("/api/returns", json={
        "bill_id": saved["id"], "refund_mode": "cash", "approved_by": saved["cashier_id"],
        "reason": "<script>return()</script> ##TOTAL##",
        "lines": [
            {"bill_line_id": saved["lines"][0]["id"], "qty_milli": 500},
            {"bill_line_id": saved["lines"][1]["id"], "qty_milli": 250},
        ],
    })
    assert returned.status_code == 201, returned.text
    document = returned.json()
    before = _snapshot(db_path)
    response = client.get(f"/api/returns/{document['id']}/credit-note")
    assert response.status_code == 200, response.text
    html = response.text
    assert "OPERATIONAL CREDIT NOTE" in html
    assert document["return_no"] in html and saved["invoice_no"] in html
    assert _money(document["refund_amount"]) in html
    assert sum(line["taxable"] + line["cgst"] + line["sgst"] + line["igst"] for line in document["lines"]) == document["refund_amount"]
    assert "&lt;script&gt;return()&lt;/script&gt;" in html and "<script>return()</script>" not in html
    assert "##TOTAL##" in html
    assert "Rice &amp; Wheat &lt;test&gt;" in html
    assert "It is not a GST tax document" in html
    assert "@page{size:A5 landscape;margin:10mm}" in html
    assert _snapshot(db_path) == before
    assert client.get(f"/api/returns/{document['id'] + 999}/credit-note").status_code == 404
    with client.anonymous():
        assert client.get(f"/api/returns/{document['id']}/credit-note").status_code == 401


def test_fully_returned_bill_is_clearly_labelled(sale_client):
    client, _, saved = sale_client
    returned = client.post("/api/returns", json={
        "bill_id": saved["id"], "refund_mode": "cash", "approved_by": saved["cashier_id"],
        "reason": "Full return without void", "lines": [
            {"bill_line_id": line["id"], "qty_milli": line["qty_milli"]} for line in saved["lines"]
        ],
    })
    assert returned.status_code == 201, returned.text
    response = client.get(f"/api/bills/{saved['id']}/print")
    assert response.status_code == 200
    assert '<div class="return-banner">FULL RETURN RECORDED · See the return record for refund details.</div>' in response.text
    assert "RETURN RECORDED · Returned quantities are marked by item." not in response.text
    assert f"<span>Original bill total</span><b>{_money(saved['net_total'])}</b>" in response.text


def test_voided_sale_cannot_be_printed_and_unknown_bill_is_404(sale_client):
    client, db_path, saved = sale_client
    voided = client.post(f"/api/bills/{saved['id']}/void", json={
        "refund_mode": "cash", "approved_by": saved["cashier_id"], "reason": "Test void",
    })
    assert voided.status_code == 201, voided.text
    assert client.get(f"/api/bills/{saved['id']}").json()["voided"] is True
    before_void_print = _snapshot(db_path)
    response = client.get(f"/api/bills/{saved['id']}/print?format=a5")
    assert response.status_code == 409
    assert response.headers["content-type"].startswith("text/html")
    assert "A voided sale cannot be printed" in response.text
    assert _snapshot(db_path) == before_void_print
    before_missing = _snapshot(db_path)
    missing = client.get(f"/api/bills/{saved['id'] + 999}/print")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("text/html")
    assert "Bill not found" in missing.text
    assert "A5 sales copy" not in response.text
    assert _snapshot(db_path) == before_missing


def test_open_bill_cannot_be_printed(sale_client):
    client, db_path, saved = sale_client
    con = sqlite3.connect(db_path)
    try:
        cur = con.execute(
            "INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,igst,round_off,"
            "net_total,credit_due,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("INV-OPEN-M6", saved["bill_at"], saved["customer_id"], saved["cashier_id"], "inclusive",
             0, 0, 0, 0, 0, 0, 0, "open"),
        )
        open_bill_id = cur.lastrowid
        con.commit()
    finally:
        con.close()
    before_print = _snapshot(db_path)
    response = client.get(f"/api/bills/{open_bill_id}/print")
    assert response.status_code == 409
    assert "Only a posted sale can be printed" in response.text
    assert _snapshot(db_path) == before_print
