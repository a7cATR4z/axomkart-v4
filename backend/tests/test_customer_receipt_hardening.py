"""Customer receipt creation hardening: idempotency, future dates, period locks, cash checks.

Throwaway databases built from schema.sql; documents are posted through the real API.
Cash position: opening float of 500000 paise and no cash purchases, so the till holds
exactly 500000 paise unless a cash receipt posts.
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
INSERT INTO customers(id,code,name) VALUES (1,'C001','Regular customer');
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp) VALUES (1,'TEA','Tea Gold','Pack',22000,18900,500);
"""
IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime.now(IST)
TODAY = NOW.strftime("%Y-%m-%d")
TOMORROW = (NOW + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "receipt-hardening.db"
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
                "lines": [{"item_id": 1, "qty_milli": 100000, "unit_cost": 18900}],
            })
            assert opened.status_code == 201, opened.text
            preview = client.post("/api/bills/preview", json={
                "cashier_id": 2, "customer_id": 1,
                "lines": [{"item_id": 1, "qty_milli": 3000}],
                "payments": [{"mode": "credit", "amount": 1}],
            })
            assert preview.status_code == 200, preview.text
            bill = client.post("/api/bills", json={
                "cashier_id": 2, "customer_id": 1,
                "lines": [{"item_id": 1, "qty_milli": 3000}],
                "payments": [{"mode": "credit", "amount": preview.json()["net_total"]}],
            }, headers={"Idempotency-Key": f"hardening-bill-{uuid4()}"})
            assert bill.status_code == 201, bill.text
            yield client, db_path, bill.json()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def counts(db_path):
    return (
        q(db_path, "SELECT COUNT(*) FROM customer_receipts")[0][0],
        q(db_path, "SELECT COUNT(*) FROM receipt_allocations")[0][0],
        q(db_path, "SELECT COUNT(*) FROM journal_entries WHERE source_type='customer_receipt'")[0][0],
        q(db_path, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint='POST /api/customer-receipts'")[0][0],
    )


def receipt_body(amount=5000, mode="upi", **over):
    body = {"customer_id": 1, "amount": amount, "mode": mode, "cashier_id": 2}
    body.update(over)
    return body


def test_create_receipt_success_and_same_request_replay(env):
    client, db_path, bill = env
    key = f"receipt-{uuid4()}"
    body = receipt_body(allocations=[{"bill_id": bill["id"], "amount": 4000}])
    first = client.post("/api/customer-receipts", json=body, headers={"Idempotency-Key": key})
    assert first.status_code == 201, first.text
    assert counts(db_path) == (1, 1, 1, 1)

    replay = client.post("/api/customer-receipts", json=body, headers={"Idempotency-Key": key})
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json() == first.json()
    assert counts(db_path) == (1, 1, 1, 1)  # no duplicate receipt, allocation, or journal


def test_same_key_with_changed_request_conflicts(env):
    client, db_path, _bill = env
    key = f"receipt-{uuid4()}"
    first = client.post("/api/customer-receipts", json=receipt_body(amount=5000),
                        headers={"Idempotency-Key": key})
    assert first.status_code == 201, first.text
    conflict = client.post("/api/customer-receipts", json=receipt_body(amount=6000),
                           headers={"Idempotency-Key": key})
    assert conflict.status_code == 409, conflict.text
    assert "already used for a different request" in conflict.json()["detail"]
    assert counts(db_path) == (1, 0, 1, 1)


def test_missing_idempotency_key_is_rejected(env):
    client, db_path, _bill = env
    response = client.post("/api/customer-receipts", json=receipt_body())
    assert response.status_code == 422, response.text
    assert counts(db_path) == (0, 0, 0, 0)


def test_future_receipt_date_is_rejected(env):
    client, db_path, _bill = env
    future = client.post("/api/customer-receipts", json=receipt_body(received_at=TOMORROW),
                         headers={"Idempotency-Key": f"receipt-{uuid4()}"})
    assert future.status_code == 400, future.text
    assert "future" in future.json()["detail"]
    aware = client.post("/api/customer-receipts", json=receipt_body(received_at="2999-01-01T10:00:00+05:30"),
                        headers={"Idempotency-Key": f"receipt-{uuid4()}"})
    assert aware.status_code == 422, aware.text
    assert counts(db_path) == (0, 0, 0, 0)


def test_locked_period_is_rejected(env):
    client, db_path, _bill = env
    con = sqlite3.connect(db_path)
    try:
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES ('period_locked_through', ?)", (TODAY,))
        con.commit()
    finally:
        con.close()
    response = client.post("/api/customer-receipts", json=receipt_body(received_at=TODAY + " 00:00:00"),
                           headers={"Idempotency-Key": f"receipt-{uuid4()}"})
    assert response.status_code == 400, response.text
    assert "locked through" in response.json()["detail"]
    assert counts(db_path) == (0, 0, 0, 0)


def test_cash_receipt_succeeds_despite_insufficient_prior_till_cash(env):
    client, db_path, _bill = env
    # Till holds 500000 paise from opening; a cash receipt is an inflow, so 500001 must still succeed.
    cash = client.post("/api/customer-receipts", json=receipt_body(amount=500001, mode="cash"),
                       headers={"Idempotency-Key": f"receipt-{uuid4()}"})
    assert cash.status_code == 201, cash.text
    assert counts(db_path) == (1, 0, 1, 1)
    lines = q(db_path, "SELECT a.code, l.debit, l.credit FROM journal_lines l "
                       "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
                       "WHERE e.source_type='customer_receipt' ORDER BY l.id")
    assert lines == [("1000", 500001, 0), ("1200", 0, 500001,)]  # debit Cash, credit Receivables


def test_non_cash_receipts_allowed(env):
    client, db_path, _bill = env
    for mode in ("upi", "card", "bank"):
        response = client.post("/api/customer-receipts", json=receipt_body(amount=500001, mode=mode),
                               headers={"Idempotency-Key": f"receipt-{uuid4()}"})
        assert response.status_code == 201, (mode, response.text)
    assert counts(db_path) == (3, 0, 3, 3)


def test_cash_receipt_within_till_balance_succeeds(env):
    client, db_path, _bill = env
    response = client.post("/api/customer-receipts", json=receipt_body(amount=500000, mode="cash"),
                           headers={"Idempotency-Key": f"receipt-{uuid4()}"})
    assert response.status_code == 201, response.text
    assert counts(db_path) == (1, 0, 1, 1)
