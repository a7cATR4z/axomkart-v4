"""M4: read-only report endpoints expose the existing schema views."""
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def report_client(tmp_path):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "m4-reports.db"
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
            client.seed_user("Report Owner", "owner")
            yield client, db_path
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _query(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in con.execute(sql, params)]
    finally:
        con.close()


def _business_snapshot(db_path):
    tables = ("journal_entries", "journal_lines", "stock_movements")
    return {table: _query(db_path, f'SELECT * FROM "{table}" ORDER BY rowid') for table in tables}


def test_m4_read_only_reports_match_schema_views(report_client):
    client, db_path = report_client
    item = client.post("/api/items", json={
        "sku": "M4-RICE", "name": "Rice", "unit": "kg", "sell_price": 12000, "cost_price": 5000,
        "allow_fraction": 1,
    })
    assert item.status_code == 201, item.text
    item_id = item.json()["id"]
    customer = client.post("/api/customers", json={"code": "M4-C1", "name": "Customer", "opening_balance": 1200})
    supplier = client.post("/api/suppliers", json={"code": "M4-S1", "name": "Supplier", "opening_balance": 2500})
    assert customer.status_code == 201 and supplier.status_code == 201
    opening = client.post("/api/opening", json={
        "as_of": "2026-11-01", "cash": 10000,
        "lines": [{"item_id": item_id, "qty_milli": 2000, "unit_cost": 5000}],
    })
    assert opening.status_code == 201, opening.text

    before = _business_snapshot(db_path)
    stock = client.get("/api/stock")
    receivables = client.get("/api/receivables/balances")
    payables = client.get("/api/payables/balances")
    trial_balance = client.get("/api/reports/trial-balance")
    assert all(r.status_code == 200 for r in (stock, receivables, payables, trial_balance))

    expected_stock = _query(db_path,
        "SELECT i.id AS item_id, i.sku, i.name, i.unit, i.active, i.reorder_level_milli, "
        "COALESCE(v.qty_milli,0) AS qty_milli, COALESCE(v.value_paise,0) AS value_paise, "
        "v.avg_cost_paise_per_unit FROM items i LEFT JOIN stock_valuation v ON v.item_id=i.id ORDER BY i.id")
    assert stock.json() == expected_stock
    assert stock.json()[0]["qty_milli"] == 2000 and stock.json()[0]["value_paise"] == 10000

    expected_customers = _query(db_path, "SELECT customer_id, code, name, balance FROM customer_balance ORDER BY customer_id")
    assert [{k: row[k] for k in ("customer_id", "code", "name", "balance")} for row in receivables.json()] == expected_customers
    assert receivables.json()[0]["balance"] == 1200
    expected_suppliers = _query(db_path, "SELECT supplier_id, code, name, balance FROM supplier_balance ORDER BY supplier_id")
    assert payables.json() == expected_suppliers
    assert payables.json()[0]["balance"] == 2500

    expected_tb = _query(db_path, "SELECT code, name, type, debit, credit, net FROM trial_balance ORDER BY code")
    assert trial_balance.json() == expected_tb
    assert sum(row["debit"] for row in trial_balance.json()) == sum(row["credit"] for row in trial_balance.json())
    assert [
        (row["code"], row["debit"], row["credit"])
        for row in trial_balance.json() if row["debit"] or row["credit"]
    ] == [
        ("1000", 10000, 0), ("1100", 10000, 0), ("1200", 1200, 0),
        ("2000", 0, 2500), ("3000", 0, 18700),
    ]
    assert _business_snapshot(db_path) == before


def test_trial_balance_report_requires_login(report_client):
    client, _ = report_client
    with client.anonymous():
        response = client.get("/api/reports/trial-balance")
    assert response.status_code == 401
