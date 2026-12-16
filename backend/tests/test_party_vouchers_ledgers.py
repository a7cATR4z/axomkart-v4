"""Printable CR/SP vouchers, party ledgers/statements, and note rate display.

Every test uses a throwaway database built from schema.sql and posts real
documents through the API first, so journal lines, subledgers, and allocations
all come from the production paths. Voucher/statement reads must not write.
"""
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Viewer','viewer');
INSERT INTO suppliers(id,code,name,phone,state_code,credit_days,opening_balance)
  VALUES (1,'SUP001','Distributor','999','18',15,70000);
INSERT INTO customers(id,code,name,phone,opening_balance) VALUES (1,'C001','Ledger Customer','888',50000);
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp,hsn,allow_fraction)
  VALUES (1,'RICE','Rice 10kg','Bag',10500,10000,500,'1006',1);
"""

IST = timezone(timedelta(hours=5, minutes=30))
TODAY = datetime.now(IST).strftime("%Y-%m-%d")
NOW = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "party-ledger.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(SEED)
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
            opened = client.post("/api/opening", json={
                "as_of": "2026-11-01", "cash": 500000,
                "lines": [{"item_id": 1, "qty_milli": 100000, "unit_cost": 10000}],
            })
            assert opened.status_code == 201, opened.text

            created = client.post("/api/purchases", json={
                "supplier_id": 1, "bill_no": "B1", "bill_date": "2026-11-05", "supply_type": "intra",
                "payment_mode": "credit", "lines": [{"item_id": 1, "qty_milli": 10000, "unit_cost": 10000}],
            })
            assert created.status_code == 201, created.text
            pid = created.json()["id"]
            assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
            purchase = client.post(f"/api/purchases/{pid}/post", json={"user_id": 1})
            assert purchase.status_code == 200, purchase.text
            purchase = purchase.json()
            assert purchase["total"] == 105000  # 10 x 10000 + 5% GST

            preview = client.post("/api/bills/preview", json={
                "customer_id": 1, "lines": [{"item_id": 1, "qty_milli": 2000, "unit_price": 10500}],
                "payments": [{"mode": "credit", "amount": 1}],
            })
            assert preview.status_code == 200, preview.text
            net = preview.json()["net_total"]
            bill = client.post("/api/bills", json={
                "customer_id": 1, "lines": [{"item_id": 1, "qty_milli": 2000, "unit_price": 10500}],
                "payments": [{"mode": "credit", "amount": net}],
            }, headers={"Idempotency-Key": f"party-sale-{uuid4()}"})
            assert bill.status_code == 201, bill.text
            bill = bill.json()

            receipt_amount = bill["credit_due"] - 1000
            receipt = client.post("/api/customer-receipts", json={
                "customer_id": 1, "amount": receipt_amount, "mode": "bank", "received_at": NOW,
                "allocations": [{"bill_id": bill["id"], "amount": receipt_amount - 500}],
            }, headers={"Idempotency-Key": f"party-receipt-{uuid4()}"})
            assert receipt.status_code == 201, receipt.text
            receipt = receipt.json()

            payment = client.post("/api/supplier-payments", json={
                "supplier_id": 1, "amount": 40000, "mode": "bank", "paid_at": NOW,
                "allocations": [{"purchase_id": purchase["id"], "amount": 35000}],
            }, headers={"Idempotency-Key": f"party-pay-{uuid4()}"})
            assert payment.status_code == 201, payment.text
            payment = payment.json()

            sret = client.post("/api/returns", json={
                "bill_id": bill["id"], "refund_mode": "credit_adjust", "approved_by": 1,
                "reason": "Part returned", "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 500}],
            }, headers={"Idempotency-Key": f"party-sret-{uuid4()}"})
            assert sret.status_code == 201, sret.text

            pret = client.post("/api/purchase-returns", json={
                "purchase_id": purchase["id"], "settlement_mode": "credit_adjust", "reason": "Damaged",
                "lines": [{"purchase_line_id": purchase["lines"][0]["id"], "qty_milli": 1000}],
            }, headers={"Idempotency-Key": f"party-pret-{uuid4()}"})
            assert pret.status_code == 201, pret.text

            shop = client.put("/api/company-profile", json={
                "shop_name": "Ledger Mart", "shop_address": "Assam", "shop_gstin": "18ABCDE1234F1Z5",
                "shop_gst_state_code": "18", "shop_phone": "12345", "shop_email": "",
                "shop_tagline": "", "shop_fssai": "",
            })
            assert shop.status_code == 200, shop.text
            yield client, db_path, {"purchase": purchase, "bill": bill, "receipt": receipt,
                                    "payment": payment, "sret": sret.json(), "pret": pret.json()}
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _snapshot(db_path):
    con = sqlite3.connect(db_path)
    try:
        snapshot = {}
        for (table,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            if table == "settings":
                rows = con.execute("SELECT key, value FROM settings WHERE key NOT LIKE 'auth:session:%'").fetchall()
            else:
                rows = con.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            snapshot[table] = rows
        return snapshot
    finally:
        con.close()


def _money(paise):
    sign = "-" if paise < 0 else ""
    rupees, cents = divmod(abs(paise), 100)
    return f"{sign}₹{rupees}.{cents:02d}" if rupees < 1000 else f"{sign}₹{rupees:,}.{cents:02d}"


def test_customer_receipt_voucher_renders_saved_fields_without_writes(env):
    client, db_path, docs = env
    receipt = docs["receipt"]
    before = _snapshot(db_path)
    response = client.get(f"/api/customer-receipts/{receipt['id']}/voucher")
    assert response.status_code == 200, response.text
    html = response.text
    assert "CUSTOMER RECEIPT VOUCHER" in html
    assert receipt["receipt_no"] in html
    assert receipt["received_at"] in html
    assert "Ledger Customer" in html and "C001" in html
    assert "Bank" in html
    assert docs["bill"]["invoice_no"] in html
    assert "<span>Amount received</span>" in html
    assert "<span>On account (unallocated)</span>" in html
    assert _money(receipt["unallocated"]) in html
    allocated = sum(a["amount"] for a in receipt["allocations"])
    assert _money(allocated) in html
    assert "Ledger Mart" in html and "12345" in html
    assert "creates no additional receipt" in html
    assert _snapshot(db_path) == before
    assert client.get(f"/api/customer-receipts/{receipt['id'] + 999}/voucher").status_code == 404
    with client.anonymous():
        assert client.get(f"/api/customer-receipts/{receipt['id']}/voucher").status_code == 401


def test_supplier_payment_voucher_renders_saved_fields_without_writes(env):
    client, db_path, docs = env
    payment = docs["payment"]
    before = _snapshot(db_path)
    response = client.get(f"/api/supplier-payments/{payment['id']}/voucher")
    assert response.status_code == 200, response.text
    html = response.text
    assert "SUPPLIER PAYMENT VOUCHER" in html
    assert payment["payment_no"] in html and payment["paid_at"] in html
    assert "Distributor" in html and "SUP001" in html
    assert "B1" in html  # allocated supplier bill number
    assert "<span>Amount paid</span>" in html
    assert "<span>Unallocated balance</span>" in html
    assert _money(payment["unallocated"]) in html
    assert _snapshot(db_path) == before
    assert client.get(f"/api/supplier-payments/{payment['id'] + 999}/voucher").status_code == 404
    with client.anonymous():
        assert client.get(f"/api/supplier-payments/{payment['id']}/voucher").status_code == 401


def test_customer_ledger_reconciles_with_summary_and_control(env):
    client, _db_path, docs = env
    response = client.get("/api/receivables/balances/1/ledger?from_date=2026-01-01&to_date=2099-01-01")
    assert response.status_code == 200, response.text
    ledger = response.json()
    assert ledger["party"]["name"] == "Ledger Customer"
    assert ledger["opening_balance"] == 0  # period starts before the 2026-11-01 opening entry
    refs = [e["document_ref"] for e in ledger["entries"]]
    assert refs[0] == "Opening balances"
    assert ledger["entries"][0]["debit"] == 50000
    assert ledger["entries"][0]["running_balance"] == 50000
    assert docs["bill"]["invoice_no"] in refs
    assert docs["receipt"]["receipt_no"] in refs
    assert docs["sret"]["return_no"] in refs
    assert ledger["entries"][-1]["running_balance"] == ledger["closing_balance"]
    summary = client.get("/api/receivables/balances/1").json()
    assert ledger["summary_balance"] == summary["balance"]
    assert ledger["ledger_balance"] == summary["balance"]
    assert ledger["difference"] == 0 and ledger["ok"] is True
    assert ledger["allocations"] and ledger["allocations"][0]["document_ref"] == docs["bill"]["invoice_no"]
    assert ledger["allocations"][0]["payment_ref"] == docs["receipt"]["receipt_no"]


def test_supplier_ledger_period_opening_and_running_balance(env):
    client, _db_path, docs = env
    november = client.get("/api/payables/balances/1/ledger?from_date=2026-11-02&to_date=2026-11-30")
    assert november.status_code == 200, november.text
    ledger = november.json()
    assert ledger["opening_balance"] == 70000  # opening journal before 2 Nov
    assert [e["document_ref"] for e in ledger["entries"]] == ["B1"]
    assert ledger["entries"][0]["credit"] == 105000
    assert ledger["closing_balance"] == 175000
    assert ledger["after_period_net"] != 0  # later payment/return are outside November

    wide = client.get("/api/payables/balances/1/ledger?from_date=2026-01-01&to_date=2099-01-01").json()
    refs = [e["document_ref"] for e in wide["entries"]]
    assert docs["payment"]["payment_no"] in refs
    assert docs["pret"]["return_no"] in refs
    summary = client.get("/api/payables/balances/1").json()
    assert wide["summary_balance"] == summary["balance"]
    assert wide["ledger_balance"] == summary["balance"] and wide["ok"] is True
    assert wide["allocations"][0]["document_ref"] == "B1"
    assert wide["allocations"][0]["payment_ref"] == docs["payment"]["payment_no"]


def test_party_statement_print_and_validation(env):
    client, db_path, docs = env
    before = _snapshot(db_path)
    response = client.get("/api/payables/balances/1/ledger/print?from_date=2026-11-02&to_date=2026-11-30")
    assert response.status_code == 200, response.text
    html = response.text
    assert "SUPPLIER STATEMENT" in html
    assert "2026-11-02" in html and "2026-11-30" in html
    assert "Opening balance" in html and "B1" in html
    assert _money(175000) in html
    assert "Allocations in this period" in html
    assert _snapshot(db_path) == before

    assert client.get("/api/receivables/balances/1/ledger?from_date=2026-12-31&to_date=2026-01-01").status_code == 422
    assert client.get("/api/receivables/balances/999/ledger").status_code == 404
    assert client.get("/api/payables/balances/999/ledger/print").status_code == 404
    with client.anonymous():
        assert client.get("/api/receivables/balances/1/ledger").status_code == 401


def test_credit_and_debit_notes_show_saved_rate(env):
    client, _db_path, docs = env
    credit = client.get(f"/api/returns/{docs['sret']['id']}/credit-note")
    assert credit.status_code == 200, credit.text
    assert ">RATE<" in credit.text
    assert "@ 5%" in credit.text
    debit = client.get(f"/api/purchase-returns/{docs['pret']['id']}/debit-note")
    assert debit.status_code == 200, debit.text
    assert ">RATE<" in debit.text
    assert "@ 5%" in debit.text
