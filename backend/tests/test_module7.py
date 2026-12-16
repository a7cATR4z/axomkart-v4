"""Module 7: customer receipts, allocations, receivables and returnable bill quantities."""
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Viewer','viewer'),(4,'Manager','manager');
INSERT INTO customers(id,code,name) VALUES (1,'C001','Regular customer'),(2,'C002','Other customer');
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (1,'TEA','Tea Gold','Pack',22000,500);
"""


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from fastapi.testclient import TestClient

    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "test.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(SEED)
    con.commit()
    con.close()
    test_engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with test_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    test_engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def buy_tea(client):
    purchase = client.post("/api/purchases", json={
        "supplier_id": 1, "bill_no": "TEA-1", "bill_date": "2026-11-01", "supply_type": "intra",
        "payment_mode": "cash", "lines": [{"item_id": 1, "qty_milli": 10000, "unit_cost": 18900}],
    }).json()
    assert client.post(f"/api/purchases/{purchase['id']}/review", json={"user_id": 1}).status_code == 200
    assert client.post(f"/api/purchases/{purchase['id']}/post", json={"user_id": 1}).status_code == 200


def make_bill(client, mode="credit", customer_id=1):
    buy_tea(client)
    response = client.post("/api/bills", json={
        "cashier_id": 2, "customer_id": customer_id,
        "lines": [{"item_id": 1, "qty_milli": 3000}],
        "payments": [{"mode": mode, "amount": 66000}],
    }, headers={"Idempotency-Key": f"m7-bill-{uuid4()}"})
    assert response.status_code == 201, response.text
    return response.json()


def test_create_receipt_posts_journal_allocates_and_reconciles_balance(env):
    client, db = env
    bill = make_bill(client)
    response = client.post("/api/customer-receipts", json={
        "customer_id": 1, "amount": 20000, "mode": "upi", "cashier_id": 2,
        "allocations": [{"bill_id": bill["id"], "amount": 15000}],
    }, headers={"Idempotency-Key": f"m7-receipt-{uuid4()}"})
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["receipt_no"] == "CR-1" and receipt["unallocated"] == 5000
    assert receipt["allocations"][0]["allocated_by"] == 2
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(46000,)]
    assert q(db, "SELECT outstanding FROM bill_outstanding WHERE bill_id=?", (bill["id"],)) == [(51000,)]
    assert q(db, "SELECT on_account FROM customer_unallocated WHERE customer_id=1") == [(5000,)]
    recon = client.get("/api/receivables/balances/1").json()
    assert recon["balance"] == recon["ledger_balance"] == 46000 and recon["difference"] == 0 and recon["ok"]
    assert q(db, "SELECT a.code,l.debit,l.credit,l.party_type,l.party_id FROM journal_lines l "
                 "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
                 "WHERE e.source_type='customer_receipt'") == [
        ("1010", 20000, 0, None, None), ("1200", 0, 20000, "customer", 1),
    ]


def test_unallocated_receipt_can_be_allocated_later_and_limits_are_enforced(env):
    client, db = env
    bill = make_bill(client)
    receipt = client.post("/api/customer-receipts", json={
        "customer_id": 1, "amount": 10000, "mode": "upi", "cashier_id": 2,
    }, headers={"Idempotency-Key": f"m7-receipt-{uuid4()}"}).json()
    assert receipt["unallocated"] == 10000
    assert client.get("/api/customer-receipts/unallocated?customer_id=1").json()[0]["on_account"] == 10000

    allocated = client.post(f"/api/customer-receipts/{receipt['id']}/allocations", json={
        "bill_id": bill["id"], "amount": 7000, "user_id": 2,
    })
    assert allocated.status_code == 201, allocated.text
    assert allocated.json()["unallocated"] == 3000
    assert client.get(f"/api/customer-receipts/{receipt['id']}").json()["allocations"][0]["amount"] == 7000

    over = client.post(f"/api/customer-receipts/{receipt['id']}/allocations", json={
        "bill_id": bill["id"], "amount": 4000, "user_id": 2,
    })
    assert over.status_code == 400 and "Allocations exceed the receipt amount" in over.json()["detail"]
    duplicate = client.post(f"/api/customer-receipts/{receipt['id']}/allocations", json={
        "bill_id": bill["id"], "amount": 1000, "user_id": 2,
    })
    assert duplicate.status_code == 409  # one allocation row per receipt/bill pair
    mismatch = client.post("/api/customer-receipts", json={
        "customer_id": 2, "amount": 1000, "mode": "upi", "cashier_id": 2,
        "allocations": [{"bill_id": bill["id"], "amount": 1000}],
    }, headers={"Idempotency-Key": f"m7-receipt-{uuid4()}"})
    assert mismatch.status_code == 400 and "different customers" in mismatch.json()["detail"]
    assert q(db, "SELECT COUNT(*) FROM customer_receipts") == [(1,)]  # rejected allocation rolled its receipt back
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='customer_receipt'") == [(1,)]


def test_on_account_receipt_is_applied_to_next_credit_bill(env):
    client, db = env
    older = client.post("/api/customer-receipts", json={
        "customer_id": 1, "amount": 10000, "mode": "upi", "cashier_id": 2,
    }, headers={"Idempotency-Key": f"m7-receipt-{uuid4()}"}).json()
    bill = make_bill(client)

    receipt = client.get(f"/api/customer-receipts/{older['id']}").json()
    detail = client.get(f"/api/bills/{bill['id']}").json()
    assert receipt["unallocated"] == 0
    assert receipt["allocations"][0]["bill_id"] == bill["id"]
    assert receipt["allocations"][0]["amount"] == 10000
    assert detail["credit_due"] == 66000
    assert detail["credit_allocated"] == 10000
    assert detail["credit_outstanding"] == 56000
    assert q(db, "SELECT on_account FROM customer_unallocated WHERE customer_id=1") == [(0,)]


def test_bill_detail_reports_remaining_returnable_quantity(env):
    client, _db = env
    bill = make_bill(client, mode="cash", customer_id=None)
    detail = client.get(f"/api/bills/{bill['id']}").json()
    assert detail["lines"][0]["returned_qty_milli"] == 0
    assert detail["lines"][0]["returnable_qty_milli"] == 3000

    response = client.post("/api/returns", json={
        "bill_id": bill["id"], "cashier_id": 2, "approved_by": 4, "refund_mode": "cash",
        "lines": [{"bill_line_id": detail["lines"][0]["id"], "qty_milli": 1000}],
    })
    assert response.status_code == 201, response.text
    detail = client.get(f"/api/bills/{bill['id']}").json()
    assert detail["lines"][0]["returned_qty_milli"] == 1000
    assert detail["lines"][0]["returnable_qty_milli"] == 2000
