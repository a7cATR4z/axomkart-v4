"""Module 4: opening position, barcodes, user creation, and the V3 workbook import (end to end through the API)."""
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "tools"))

from fastapi.testclient import TestClient  # noqa: E402

import import_v3_workbook as importer  # noqa: E402
from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import opening  # noqa: E402
from app.services.errors import ServiceError  # noqa: E402
from app.services.ledger import atomic  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

PACK = BACKEND / "tests" / "data" / "AxomKart_Test_Data_Pack.xlsx"


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    db_path = tmp_path / "test.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.commit()
    con.close()
    test_engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with test_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        client.seed_user("Admin", "owner")                  # someone has to be logged in to do anything
        yield client, db_path
    app.dependency_overrides.clear()
    test_engine.dispose()


@pytest.fixture()
def client(env):
    return env[0]


def make_owner(client):
    return client.seed_user("Owner", "owner")      # users cannot be created without a logged-in owner, so seed like a first-owner setup


def make_item(client, sku="RICE", **over):
    body = {"sku": sku, "name": sku, "unit": "Bag", "sell_price": 65000, "cost_price": 50000}
    body.update(over)
    r = client.post("/api/items", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---------- users ----------
def test_create_user_without_exposing_pin_hash(client):
    r = client.post("/api/users", json={"name": "Helper", "role": "cashier", "pin": "482915"})
    assert r.status_code == 201 and r.json() == {"id": 2, "name": "Helper", "role": "cashier", "active": 1}
    assert "482915" not in r.text and "pin_hash" not in client.get("/api/users/2").text
    assert client.post("/api/users", json={"name": "Helper", "role": "cashier"}).status_code == 409  # unique name
    assert client.post("/api/users", json={"name": "Boss", "role": "boss"}).status_code == 422
    assert client.post("/api/users", json={"name": "Boss", "role": "owner", "pin_hash": "x"}).status_code == 422
    r = client.post("/api/users/2/deactivate")
    assert r.status_code == 200 and r.json()["active"] == 0 and "pin_hash" not in r.json()
    assert client.post("/api/users/99/deactivate").status_code == 404
    assert client.delete("/api/users/1").status_code == 405


# ---------- barcodes ----------
def test_barcodes_keep_leading_zeros_and_find_the_item(client):
    item_id = make_item(client)
    assert client.post(f"/api/items/{item_id}/barcodes", json={"barcode": "0012345"}).status_code == 201
    assert client.post(f"/api/items/{item_id}/barcodes", json={"barcode": "0012345"}).status_code == 409
    other = make_item(client, "DAL")
    assert client.post(f"/api/items/{other}/barcodes", json={"barcode": "0012345"}).status_code == 409
    assert client.get(f"/api/items/{item_id}/barcodes").json() == [{"barcode": "0012345", "item_id": item_id}]
    found = client.get("/api/barcodes/0012345").json()
    assert found["item"]["sku"] == "RICE" and found["item"]["sell_price"] == 65000
    assert client.get("/api/barcodes/nope").status_code == 404
    assert client.post("/api/items/99/barcodes", json={"barcode": "1"}).status_code == 404
    assert client.post(f"/api/items/{item_id}/barcodes", json={"barcode": " "}).status_code == 422


# ---------- opening ----------
def test_opening_status_before_posting(client):
    make_owner(client)
    client.post("/api/customers", json={"code": "C1", "name": "A", "opening_balance": 50000})
    client.post("/api/suppliers", json={"code": "S1", "name": "B", "opening_balance": 300000})
    status = client.get("/api/opening").json()
    assert status["posted"] is False and status["can_post"] is True
    assert status["master_data"] == {"customers_with_balance": 1, "receivables": 50000,
                                     "suppliers_with_balance": 1, "payables": 300000}


def test_opening_posts_stock_cash_bank_and_party_balances(client):
    owner = make_owner(client)
    rice = make_item(client, "RICE")
    dal = make_item(client, "DAL", unit="kg", allow_fraction=1, cost_price=9000)
    client.post("/api/customers", json={"code": "C1", "name": "Owes", "opening_balance": 50000})
    client.post("/api/suppliers", json={"code": "S1", "name": "We owe", "opening_balance": 300000})
    r = client.post("/api/opening", json={
        "as_of": "2026-11-01", "user_id": owner, "cash": 500000, "bank": 2000000,
        "lines": [{"item_id": rice, "qty_milli": 20000},                       # cost defaults to the item's price
                  {"item_id": dal, "qty_milli": 25500, "unit_cost": 8000}]})  # 25.5 kg at Rs 80
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["inventory"] == 20 * 50000 + 204000 and body["receivables"] == 50000 and body["payables"] == 300000
    # assets 500000 + 2000000 + 1204000 + 50000 = 3754000; liabilities 300000; equity = 3454000
    assert body["equity_credit"] == 3454000 and body["equity_account"] == "3000"
    assert client.get("/api/stock/1").json()["qty_milli"] == 20000
    assert client.get("/api/stock/2").json() ["value_paise"] == 204000
    recon = client.get("/api/stock/reconciliation").json()
    assert recon["ok"] is True and recon["ledger_paise"] == 1204000
    assert client.get("/api/payables/balances/1").json()["balance"] == 300000
    status = client.get("/api/opening").json()
    assert status["posted"] is True and {l["account"] for l in status["lines"]} == {"1000", "1010", "1100", "1200", "2000", "3000"}


def test_opening_posts_explicit_gst_balances_and_records_verification(client):
    make_owner(client)
    r = client.post("/api/opening", json={
        "as_of": "2026-11-01", "cash": 1, "gst_opening": {
            "status": "verified", "input_cgst": 1234, "input_sgst": 2345, "input_igst": 3456,
            "output_cgst": 4567, "output_sgst": 5678, "output_igst": 6789, "gst_payable": 7890,
        },
    })
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["gst_opening"]["status"] == "verified"
    status = client.get("/api/opening").json()
    assert status["gst_opening"]["status"] == "verified"
    assert {row["account"]: (row["debit"], row["credit"]) for row in status["lines"]} == {
        "1000": (1, 0), "1201": (1234, 0), "1202": (2345, 0), "1203": (3456, 0),
        "2100": (0, 4567), "2101": (0, 5678), "2102": (0, 6789), "2200": (0, 7890), "3000": (17888, 0),
    }


@pytest.mark.parametrize("role", ("cashier", "viewer"))
def test_non_manager_cannot_post_an_opening_entry(client, role):
    make_owner(client)
    user = client.seed_user(role.title(), role)
    with client.acting_as(user):
        response = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 100})
    assert response.status_code == 403
    assert client.get("/api/opening").json()["posted"] is False


def test_active_manager_can_post_an_opening_entry(client):
    make_owner(client)
    manager = client.seed_user("Manager", "manager")
    with client.acting_as(manager):
        response = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 100})
    assert response.status_code == 201, response.text


def test_opening_without_gst_confirmation_is_explicitly_unresolved_not_zero(client):
    make_owner(client)
    r = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 100})
    assert r.status_code == 201, r.text
    status = client.get("/api/opening").json()
    assert status["gst_opening"]["status"] == "unresolved"
    assert status["gst_opening"]["balances"] is None
    assert all(row["account"] not in {"1201", "1202", "1203", "2100", "2101", "2102", "2200"}
               for row in status["lines"])


def test_verified_opening_gst_requires_every_head_and_refuses_float_amounts(client):
    make_owner(client)
    base = {"as_of": "2026-11-01", "cash": 100, "gst_opening": {
        "status": "verified", "input_cgst": 0, "input_sgst": 0, "input_igst": 0,
        "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0,
    }}
    missing = {**base, "gst_opening": {**base["gst_opening"]}}
    del missing["gst_opening"]["input_igst"]
    assert client.post("/api/opening", json=missing).status_code == 422
    floating = {**base, "gst_opening": {**base["gst_opening"], "input_cgst": 1.5}}
    assert client.post("/api/opening", json=floating).status_code == 422
    for invalid in (-1, True, "1"):
        malformed = {**base, "gst_opening": {**base["gst_opening"], "input_cgst": invalid}}
        assert client.post("/api/opening", json=malformed).status_code == 422
    for field in base["gst_opening"]:
        if field == "status":
            continue
        oversized = {**base, "gst_opening": {**base["gst_opening"], field: 100_000_000_001}}
        assert client.post("/api/opening", json=oversized).status_code == 422
    unknown = {**base, "gst_opening": {**base["gst_opening"], "gst_other": 1}}
    assert client.post("/api/opening", json=unknown).status_code == 422
    unresolved_with_amount = {**base, "gst_opening": {"status": "unresolved", "input_cgst": 0}}
    assert client.post("/api/opening", json=unresolved_with_amount).status_code == 422
    assert client.get("/api/opening").json()["posted"] is False


def test_every_gst_opening_head_accepts_the_exact_c6_limit(client):
    make_owner(client)
    opening_values = {"status": "verified", "input_cgst": 100_000_000_000, "input_sgst": 100_000_000_000,
                      "input_igst": 100_000_000_000, "output_cgst": 100_000_000_000,
                      "output_sgst": 100_000_000_000, "output_igst": 100_000_000_000,
                      "gst_payable": 100_000_000_000}
    response = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 1, "gst_opening": opening_values})
    assert response.status_code == 201, response.text
    lines = {row["account"]: (row["debit"], row["credit"]) for row in client.get("/api/opening").json()["lines"]}
    assert lines["1201"] == (100_000_000_000, 0)
    assert lines["2100"] == (0, 100_000_000_000)
    assert lines["2200"] == (0, 100_000_000_000)


def test_inactive_manager_cannot_post_an_opening_entry(client, env):
    _client, path = env
    make_owner(client)
    inactive = client.seed_user("Inactive Manager", "manager", active=0)
    before = sqlite3.connect(path).execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
    with client.acting_as(inactive):
        response = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 100})
    assert response.status_code == 401
    after = sqlite3.connect(path).execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
    assert after == before


def test_opening_status_fails_closed_if_settings_attestation_is_missing_or_forged(client, env):
    _client, db_path = env
    make_owner(client)
    body = {"as_of": "2026-11-01", "cash": 100, "gst_opening": {"status": "unresolved"}}
    assert client.post("/api/opening", json=body).status_code == 201
    with sqlite3.connect(db_path) as con:
        con.execute("UPDATE settings SET value='verified' WHERE key='gst_opening_status'")
    status = client.get("/api/opening").json()
    assert status["gst_opening"]["status"] == "unresolved"
    with sqlite3.connect(db_path) as con:
        con.execute("DELETE FROM settings WHERE key='gst_opening_status'")
    assert client.get("/api/opening").json()["gst_opening"]["status"] == "unresolved"


def test_opening_can_only_be_posted_once(client):
    owner = make_owner(client)
    body = {"as_of": "2026-11-01", "user_id": owner, "cash": 100}
    assert client.post("/api/opening", json=body).status_code == 201
    assert client.post("/api/opening", json=body).status_code == 409


def test_opening_must_be_first_entry(client):
    owner = make_owner(client)
    sup = client.post("/api/suppliers", json={"code": "S1", "name": "S"}).json()["id"]
    item = make_item(client)
    d = client.post("/api/purchases", json={"supplier_id": sup, "bill_no": "B1", "bill_date": "2026-11-01",
                                            "supply_type": "intra", "payment_mode": "cash",
                                            "lines": [{"item_id": item, "qty_milli": 1000, "unit_cost": 100}]}).json()
    client.post(f"/api/purchases/{d['id']}/review", json={"user_id": owner})
    assert client.post(f"/api/purchases/{d['id']}/post", json={"user_id": owner}).status_code == 200
    r = client.post("/api/opening", json={"as_of": "2026-11-01", "user_id": owner, "cash": 100})
    assert r.status_code == 409 and "first entry" in r.json()["detail"]
    assert client.get("/api/opening").json()["can_post"] is False


def test_opening_line_rules(client):
    owner = make_owner(client)
    rice = make_item(client, "RICE")
    pack = make_item(client, "RICE5", base_item_id=rice, base_units_milli=5000)
    inactive = make_item(client, "OLD")
    client.post(f"/api/items/{inactive}/deactivate")
    base = {"as_of": "2026-11-01", "user_id": owner}

    def post(lines, **over):
        return client.post("/api/opening", json={**base, "lines": lines, **over})

    assert post([{"item_id": pack, "qty_milli": 1000}]).status_code == 400
    assert post([{"item_id": inactive, "qty_milli": 1000}]).status_code == 400
    assert post([{"item_id": 99, "qty_milli": 1000}]).status_code == 400
    assert post([{"item_id": rice, "qty_milli": 0}]).status_code == 422
    assert post([{"item_id": rice, "qty_milli": 1000, "unit_cost": 1.5}]).status_code == 422
    assert post([{"item_id": rice, "qty_milli": 1500}]).status_code == 400            # fraction on a count item
    assert client.post("/api/opening", json={"as_of": "2026-11-01", "user_id": 99, "cash": 1}).status_code == 401   # unknown user: cannot log in
    assert client.post("/api/opening", json={**base}).status_code == 400              # nothing to post
    assert client.post("/api/opening", json={**base, "cash": -1}).status_code == 422
    assert client.post("/api/opening", json={**base, "cash": 1, "equity_account": "5000"}).status_code == 422
    assert client.get("/api/stock/1").json()["qty_milli"] == 0                        # every refusal left no trace
    assert client.get("/api/opening").json()["posted"] is False


def test_opening_with_suspense_account_and_batches(env):
    client, db_path = env
    owner = make_owner(client)
    milk = make_item(client, "MILK", unit="Pkt", cost_price=2400, track_expiry=1)
    r = client.post("/api/opening", json={
        "as_of": "2026-11-01", "user_id": owner, "equity_account": "9990",
        "lines": [{"item_id": milk, "qty_milli": 5000, "batch_no": "M1", "expiry_date": "2026-11-05"},
                  {"item_id": milk, "qty_milli": 10000, "batch_no": "M2", "expiry_date": "2026-11-20"}]})
    assert r.status_code == 201, r.text
    assert r.json()["equity_account"] == "9990" and r.json()["inventory"] == 36000
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT batch_no, qty_milli FROM batch_stock ORDER BY batch_no").fetchall() == [("M1", 5000), ("M2", 10000)]
    con.close()


def test_opening_balances_are_locked_afterwards(client):
    owner = make_owner(client)
    cust = client.post("/api/customers", json={"code": "C1", "name": "A", "opening_balance": 50000}).json()["id"]
    sup = client.post("/api/suppliers", json={"code": "S1", "name": "B", "opening_balance": 70000}).json()["id"]
    # before posting they can still be corrected
    assert client.put(f"/api/customers/{cust}", json={"opening_balance": 60000}).status_code == 200
    assert client.post("/api/opening", json={"as_of": "2026-11-01", "user_id": owner, "cash": 1}).status_code == 201
    assert client.put(f"/api/customers/{cust}", json={"opening_balance": 1}).status_code == 409
    assert client.put(f"/api/suppliers/{sup}", json={"opening_balance": 1}).status_code == 409
    assert client.post("/api/customers", json={"code": "C2", "name": "New", "opening_balance": 5}).status_code == 409
    assert client.post("/api/suppliers", json={"code": "S2", "name": "New", "opening_balance": 5}).status_code == 409
    # unchanged value and other edits are fine; a new party with no balance is fine
    assert client.put(f"/api/customers/{cust}", json={"opening_balance": 60000, "phone": "9"}).status_code == 200
    assert client.put(f"/api/suppliers/{sup}", json={"name": "Renamed"}).status_code == 200
    assert client.post("/api/customers", json={"code": "C3", "name": "Walk-in"}).status_code == 201
    assert client.put("/api/customers/99", json={"opening_balance": 1}).status_code == 404


# ---------- V3 workbook import, end to end ----------
def test_import_reads_the_v3_test_pack_and_matches_its_opening_sheet():
    parsed = importer.read_workbook(str(PACK))
    assert parsed.errors == []
    assert (len(parsed.suppliers), len(parsed.customers), len(parsed.items)) == (5, 11, 40)
    assert parsed.cash == 500000 and parsed.bank == 2000000
    assert importer.stock_value(parsed) == 6237400                       # Rs 62,374.00, as on the V3 sheet
    assert all(line.endswith("OK") for line in parsed.checks) and len(parsed.checks) == 3
    assert any("BISC001" in w for w in parsed.warnings)                  # batch total 80 vs opening stock 50
    pack = next(i for i in parsed.items if i["sku"] == "EGG-H15")
    assert pack["_base_sku"] == "EGG-PC" and pack["base_units_milli"] == 15000 and pack["allow_fraction"] == 0
    ml = next(i for i in parsed.items if i["sku"] == "FLOOR-CLEAN-ML")
    assert ml["cost_price"] == 10 and ml["allow_fraction"] == 1          # Rs 0.10 per ml


def _workbook_with_gst_opening_rows(tmp_path, rows, equity_delta_rupees=0):
    import openpyxl

    wb = openpyxl.load_workbook(PACK)
    ws = wb["Opening_Balances"]
    headers = [cell.value for cell in ws[1]]
    code_col, debit_col, credit_col = (headers.index(name) + 1 for name in ("Account Code", "Opening Debit", "Opening Credit"))
    gst_codes = set(importer.GST_IMPORT_CODES)
    for row_no in range(ws.max_row, 1, -1):
        if str(ws.cell(row_no, code_col).value).strip() in gst_codes:
            ws.delete_rows(row_no)
    equity_row = next(row_no for row_no in range(2, ws.max_row + 1) if str(ws.cell(row_no, code_col).value).strip() == "3000")
    ws.cell(equity_row, credit_col).value -= equity_delta_rupees
    for code, (debit, credit) in rows.items():
        ws.append([code, importer.SUPPORTED_ACCOUNTS[code], debit, credit, "test GST opening"])
    path = tmp_path / "gst-opening.xlsx"
    wb.save(path)
    return path


def test_v3_importer_accepts_complete_gst_opening_schedule(tmp_path):
    rows = {"1201": (10, 0), "1202": (0, 0), "1203": (0, 0), "2100": (0, 20),
            "2101": (0, 0), "2102": (0, 0), "2200": (0, 10)}
    path = _workbook_with_gst_opening_rows(tmp_path, rows, equity_delta_rupees=20)
    parsed = importer.read_workbook(str(path))
    assert parsed.errors == []
    assert importer.GST_IMPORT_CODES.issubset(parsed.sheet_accounts)
    assert all("OK" in line for line in parsed.checks if any(code in line for code in importer.GST_IMPORT_CODES))


def test_v3_importer_rejects_partial_nonzero_gst_opening_schedule(tmp_path):
    path = _workbook_with_gst_opening_rows(tmp_path, {"1201": (10, 0)})
    parsed = importer.read_workbook(str(path))
    assert any("GST opening position is incomplete" in error for error in parsed.errors)


def test_v3_importer_accepts_complete_explicit_zero_gst_schedule(tmp_path):
    rows = {code: (0, 0) for code in importer.GST_IMPORT_CODES}
    path = _workbook_with_gst_opening_rows(tmp_path, rows)
    parsed = importer.read_workbook(str(path))
    assert parsed.errors == []
    assert not any("GST opening position is unresolved" in warning for warning in parsed.warnings)


def test_v3_importer_warns_for_incomplete_zero_gst_schedule(tmp_path):
    path = _workbook_with_gst_opening_rows(tmp_path, {"1201": (0, 0)})
    parsed = importer.read_workbook(str(path))
    assert parsed.errors == []
    assert any("GST opening position is unresolved" in warning for warning in parsed.warnings)


@pytest.mark.parametrize("blank_column", ("Opening Debit", "Opening Credit"))
@pytest.mark.parametrize("blank_value", (None, "", "   "))
def test_v3_importer_rejects_blank_gst_opening_amount_cells(tmp_path, blank_column, blank_value):
    import openpyxl

    rows = {code: (0, 0) for code in importer.GST_IMPORT_CODES}
    path = _workbook_with_gst_opening_rows(tmp_path, rows)
    wb = openpyxl.load_workbook(path)
    ws = wb["Opening_Balances"]
    headers = [cell.value for cell in ws[1]]
    code_col, debit_col, credit_col = (headers.index(name) + 1 for name in ("Account Code", "Opening Debit", "Opening Credit"))
    row_no = next(r for r in range(2, ws.max_row + 1) if str(ws.cell(r, code_col).value).strip() == "1201")
    blank_col = debit_col if blank_column == "Opening Debit" else credit_col
    ws.cell(row_no, blank_col).value = blank_value
    wb.save(path)
    parsed = importer.read_workbook(str(path))
    assert any("1201" in error and "blank" in error.lower() for error in parsed.errors)


def test_v3_importer_rejects_gst_opening_amount_above_c6_limit(tmp_path):
    path = _workbook_with_gst_opening_rows(tmp_path, {"1201": (1_000_000_001, 0)})
    parsed = importer.read_workbook(str(path))
    assert any("1201" in error and "limit" in error.lower() for error in parsed.errors)


def test_import_runs_end_to_end_and_reproduces_the_v3_opening_figures(env):
    client, db_path = env
    owner = make_owner(client)
    parsed = importer.read_workbook(str(PACK))
    result = importer.run_import(client, parsed, "2026-11-01", log=lambda _m: None)
    assert result["inventory"] == 6237400 and result["receivables"] == 170000 and result["payables"] == 300000
    assert result["equity_credit"] == 8607400                            # V3 sheet: Owner Capital 86,074.00
    assert client.get("/api/stock/reconciliation").json()["ok"] is True
    assert len(client.get("/api/items").json()) == 40
    assert len(client.get("/api/items?active=0").json()) == 1            # T-INACTIVE, deactivated after the opening
    assert len(client.get("/api/customers?active=0").json()) == 1        # C008
    assert client.get("/api/barcodes/890000000001").json()["item"]["sku"] == "RICE001"
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM item_batches").fetchone()[0] == 6
    assert con.execute("SELECT SUM(balance) FROM customer_balance").fetchone()[0] == 170000
    assert con.execute("SELECT SUM(balance) FROM supplier_balance").fetchone()[0] == 300000
    con.close()



def test_import_preflight_rejects_inactive_base_with_active_pack(tmp_path, capsys):
    import openpyxl

    wb = openpyxl.load_workbook(PACK)
    ws = wb["Product_Master"]
    headers = [cell.value for cell in ws[1]]
    active_col = headers.index("Active") + 1
    sku_col = headers.index("SKU") + 1
    row_by_sku = {ws.cell(row, sku_col).value: row for row in range(2, ws.max_row + 1)}
    ws.cell(row_by_sku["EGG-PC"], active_col).value = "No"
    ws.cell(row_by_sku["EGG-H15"], active_col).value = "Yes"
    path = tmp_path / "inactive-base-active-pack.xlsx"
    wb.save(path)

    parsed = importer.read_workbook(str(path))
    assert any("EGG-PC" in error and "EGG-H15" in error for error in parsed.errors)
    assert importer.main(["--workbook", str(path), "--as-of", "2026-11-01", "--dry-run"]) == 1
    assert "Nothing was loaded" in capsys.readouterr().out


def test_import_deactivates_inactive_pack_before_base(env):
    client, _db_path = env
    owner = make_owner(client)
    parsed = importer.read_workbook(str(PACK))
    for item in parsed.items:
        if item["sku"] in {"EGG-PC", "EGG-H15", "EGG-T30"}:
            item["_active"] = False
    importer.run_import(client, parsed, "2026-11-01", log=lambda _m: None)
    inactive = {row["sku"] for row in client.get("/api/items?active=0").json()}
    assert {"EGG-PC", "EGG-H15", "EGG-T30"}.issubset(inactive)

def test_import_stops_before_loading_when_the_workbook_has_errors(tmp_path):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Product_Master"
    ws.append(["SKU", "Product Name", "Unit", "Purchase Price", "Selling Price", "Supplier", "Opening Stock"])
    ws.append(["A1", "Item", "Pc", 10, 15, "SUPX", 1.2345])   # unknown supplier and 4 decimals
    ws.append(["A1", "Item again", "Pc", 10, 15, None, 1])    # duplicate SKU
    for name, header in (("Suppliers", ["Supplier ID", "Supplier Name"]), ("Customers", ["Customer ID", "Customer Name"])):
        wb.create_sheet(name).append(header)
    path = tmp_path / "bad.xlsx"
    wb.save(path)
    parsed = importer.read_workbook(str(path))
    assert any("SUPX" in e for e in parsed.errors) and any("Duplicate SKU" in e for e in parsed.errors)
    assert any("more than 3 decimals" in e for e in parsed.errors)



@pytest.mark.parametrize(("party_path", "party_code", "balance_path"), [
    ("customers", "RACE-C1", "receivables"),
    ("suppliers", "RACE-S1", "payables"),
])
def test_opening_post_serializes_party_balance_creation(env, monkeypatch, party_path, party_code, balance_path):
    """Customer and supplier balances cannot slip in during an opening post."""
    client = env[0]
    owner = make_owner(client)
    entered_opening_check = threading.Event()
    release_opening = threading.Event()
    original_is_posted = opening.is_posted
    opening_thread = []

    def pause_after_opening_lock(db):
        if not opening_thread:
            opening_thread.append(threading.get_ident())
            entered_opening_check.set()
            assert release_opening.wait(5), "opening test gate timed out"
        return original_is_posted(db)

    monkeypatch.setattr(opening, "is_posted", pause_after_opening_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        opening_future = pool.submit(client.post, "/api/opening", json={
            "as_of": "2026-11-01", "user_id": owner, "cash": 1,
        })
        assert entered_opening_check.wait(5), "opening post did not reach its locked check"
        party_started = threading.Event()
        def create_party():
            party_started.set()
            return client.post(f"/api/{party_path}", json={
                "code": party_code, "name": "Racing party", "opening_balance": 500,
            })
        party_future = pool.submit(create_party)
        assert party_started.wait(5)
        time.sleep(0.15)
        assert not party_future.done(), "party write did not wait for the opening transaction"
        release_opening.set()
        opening_response = opening_future.result(timeout=5)
        party_response = party_future.result(timeout=5)

    assert opening_response.status_code == 201, opening_response.text
    assert party_response.status_code == 409, party_response.text
    assert client.get(f"/api/{balance_path}/balances").json() == []


def test_party_balance_written_before_opening_is_included(env):
    """Regression check for the first-entry and party-balance read/write window."""
    client = env[0]
    owner = make_owner(client)
    # The concurrent test above verifies the lock's effect. This also protects the
    # opposite ordering: a party balance written first must be included in opening.
    party = client.post("/api/customers", json={
        "code": "BEFORE-C1", "name": "Existing balance", "opening_balance": 750,
    })
    assert party.status_code == 201, party.text
    result = client.post("/api/opening", json={
        "as_of": "2026-11-01", "user_id": owner, "cash": 750,
    })
    assert result.status_code == 201, result.text
    assert result.json()["receivables"] == 750
    assert client.get("/api/receivables/balances/1").json()["balance"] == 750



def test_busy_immediate_transaction_returns_retryable_error():
    class BusyDb:
        integrity_errors = ()
        operational_errors = (OperationalError,)

        def begin_immediate(self):
            raise OperationalError("BEGIN IMMEDIATE", {}, sqlite3.OperationalError("database is locked"))

        def rollback(self):
            self.rolled_back = True

        def commit(self):
            raise AssertionError("busy transaction must not commit")

        @staticmethod
        def error_text(exc):
            return str(exc.orig)

    db = BusyDb()
    with pytest.raises(ServiceError) as exc:
        with atomic(db, immediate=True):
            raise AssertionError("busy transaction must not enter the block")
    assert exc.value.status_code == 503
    assert "retry" in str(exc.value).lower()
    assert db.rolled_back is True
