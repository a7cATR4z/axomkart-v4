"""Module 9 master-data regression tests; written before the corresponding fixes."""
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402
from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import master_data  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    db_path = tmp_path / "module9.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript("INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier');")
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(env):
    return env[0]


def make_item(client, sku="RICE", **extra):
    body = {"sku": sku, "name": sku, "unit": "Bag", "sell_price": 65000, "cost_price": 50000}
    body.update(extra)
    response = client.post("/api/items", json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _seed_history(db_path, item_id, kind, related_item_id=None):
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA foreign_keys=ON")
    if kind == "stock_movements":
        con.execute("INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,value_change,reason,ref_table) VALUES (?, '2026-11-01 00:00:00',1000,50000,'opening','opening')", (item_id,))
    elif kind == "item_batches":
        con.execute("INSERT INTO item_batches(item_id,batch_no) VALUES (?, 'B1')", (item_id,))
    elif kind in ("bill_lines", "sales_return_lines"):
        bill = con.execute("INSERT INTO bills(invoice_no,bill_at,cashier_id,tax_mode,taxable,net_total,status) VALUES ('T1','2026-11-01 10:00:00',1,'inclusive',100,100,'open')").lastrowid
        parent_item_id = related_item_id if kind == "sales_return_lines" else item_id
        line = con.execute("INSERT INTO bill_lines(bill_id,line_no,item_id,product,qty_milli,unit_price,taxable,gst_rate_bp,line_total,unit_cost,cogs) VALUES (?,1,?,'Test',1000,100,100,0,100,0,0)", (bill,parent_item_id)).lastrowid
        if kind == "sales_return_lines":
            ret = con.execute("INSERT INTO sales_returns(return_no,return_at,bill_id,refund_mode,refund_amount,taxable,cashier_id) VALUES ('RT1','2026-11-01 11:00:00',?,'cash',100,100,1)", (bill,)).lastrowid
            con.execute("INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable) VALUES (?,?,?,1000,100)", (ret,line,item_id))
    elif kind in ("purchase_lines", "purchase_return_lines"):
        supplier = con.execute("INSERT INTO suppliers(code,name) VALUES ('SUPTEST','Test supplier')").lastrowid
        purchase = con.execute("INSERT INTO purchases(supplier_id,bill_no,bill_date,supply_type,payment_mode,taxable,total,status) VALUES (?, 'PB1','2026-11-01','intra','cash',100,100,'draft')", (supplier,)).lastrowid
        parent_item_id = related_item_id if kind == "purchase_return_lines" else item_id
        line = con.execute("INSERT INTO purchase_lines(purchase_id,item_id,qty_milli,unit_cost,taxable,line_total) VALUES (?,?,1000,100,100,100)", (purchase,parent_item_id)).lastrowid
        if kind == "purchase_return_lines":
            ret = con.execute("INSERT INTO purchase_returns(return_no,return_at,purchase_id,supplier_id,settlement_mode,taxable,total,cashier_id) VALUES ('PR1','2026-11-02 10:00:00',?,?,'cash',100,100,1)", (purchase,supplier)).lastrowid
            con.execute("INSERT INTO purchase_return_lines(return_id,purchase_line_id,item_id,qty_milli,taxable) VALUES (?,?,?,1000,100)", (ret,line,item_id))
    con.commit()
    con.close()


@pytest.mark.parametrize("rate", [-1, 10001])
def test_gst_rate_outside_zero_to_one_hundred_percent_is_rejected(client, rate):
    assert client.post("/api/items", json={"sku":"BAD","name":"Bad","unit":"Pc","sell_price":100,"gst_rate_bp":rate}).status_code == 422
    item_id = make_item(client)
    assert client.put(f"/api/items/{item_id}", json={"gst_rate_bp":rate}).status_code == 422


def test_gst_rate_boundaries_are_allowed(client):
    assert client.post("/api/items", json={"sku":"ZERO","name":"Zero","unit":"Pc","sell_price":100,"gst_rate_bp":0}).status_code == 201
    assert client.post("/api/items", json={"sku":"MAX","name":"Max","unit":"Pc","sell_price":100,"gst_rate_bp":10000}).status_code == 201


def test_customer_and_supplier_codes_autogenerate_and_skip_manual_collision(client):
    assert client.post("/api/customers", json={"code":"C001","name":"Manual"}).status_code == 201
    assert client.post("/api/customers", json={"name":"Auto"}).json()["code"] == "C002"
    assert client.post("/api/suppliers", json={"code":"SUP001","name":"Manual"}).status_code == 201
    assert client.post("/api/suppliers", json={"name":"Auto"}).json()["code"] == "SUP002"


def test_barcode_create_rolls_back_item_on_duplicate_barcode_or_sku(env):
    client, db_path = env
    first = client.post("/api/items", json={"sku":"FIRST","name":"First","unit":"Pc","sell_price":100,"barcode":"000123"})
    assert first.status_code == 201
    duplicate_barcode = client.post("/api/items", json={"sku":"NO-ROW","name":"No row","unit":"Pc","sell_price":100,"barcode":"000123"})
    assert duplicate_barcode.status_code == 409
    duplicate_sku = client.post("/api/items", json={"sku":"FIRST","name":"No row either","unit":"Pc","sell_price":100,"barcode":"000456"})
    assert duplicate_sku.status_code == 409
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM items WHERE sku='NO-ROW'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM item_barcodes WHERE barcode='000456'").fetchone()[0] == 0
    con.close()


@pytest.mark.parametrize("history", ["stock_movements","item_batches","bill_lines","purchase_lines","sales_return_lines","purchase_return_lines"])
def test_item_unit_cannot_change_after_any_history(env, history):
    client, db_path = env
    item_id = make_item(client)
    related = make_item(client, "UNRELATED-HISTORY-PARENT") if history in {"sales_return_lines", "purchase_return_lines"} else None
    _seed_history(db_path, item_id, history, related_item_id=related)
    response = client.put(f"/api/items/{item_id}", json={"unit":"kg"})
    assert response.status_code == 409, (history, response.text)


@pytest.mark.parametrize("field,payload", [
    ("sku", {"sku":"RICE-NEW"}),
    ("unit", {"unit":"kg"}),
    ("allow_fraction", {"allow_fraction":1}),
    ("track_expiry", {"track_expiry":1}),
])
def test_item_identity_changes_are_allowed_before_history(client, field, payload):
    item_id = make_item(client)
    response = client.put(f"/api/items/{item_id}", json=payload)
    assert response.status_code == 200, (field, response.text)


@pytest.mark.parametrize("field", ["sku","unit","allow_fraction","track_expiry","base_item_id","base_units_milli"])
def test_each_identity_field_is_refused_after_history(env, field):
    client, db_path = env
    if field in ("base_item_id","base_units_milli"):
        old_base = make_item(client, "OLD-BASE")
        new_base = make_item(client, "NEW-BASE")
        item_id = make_item(client, "PACK", base_item_id=old_base, base_units_milli=5000)
        payload = ({"base_item_id":new_base,"base_units_milli":6000}
                   if field == "base_item_id" else {"base_units_milli":6000})
    else:
        item_id = make_item(client)
        payload = {
            "sku":{"sku":"RICE-NEW"}, "unit":{"unit":"kg"},
            "allow_fraction":{"allow_fraction":1}, "track_expiry":{"track_expiry":1},
        }[field]
    _seed_history(db_path, item_id, "item_batches")
    response = client.put(f"/api/items/{item_id}", json=payload)
    assert response.status_code == 409, (field, response.text)


def test_pack_definition_can_be_corrected_before_history(client):
    first_base = make_item(client, "BASE-A")
    second_base = make_item(client, "BASE-B")
    pack = make_item(client, "PACK", base_item_id=first_base, base_units_milli=5000)
    response = client.put(f"/api/items/{pack}", json={"base_item_id":second_base,"base_units_milli":6000})
    assert response.status_code == 200, response.text


def test_pack_sale_history_locks_pack_and_its_base(env):
    client, db_path = env
    base = make_item(client, "BASE")
    pack = make_item(client, "PACK", base_item_id=base, base_units_milli=5000)
    assert client.post("/api/opening", json={
        "as_of":"2026-11-01","user_id":1,"lines":[{"item_id":base,"qty_milli":10000}]
    }).status_code == 201
    preview = client.post("/api/bills/preview", json={
        "cashier_id":2,"lines":[{"item_id":pack,"qty_milli":1000}]
    })
    assert preview.status_code == 200, preview.text
    sale = client.post("/api/bills", json={
        "cashier_id":2,"lines":[{"item_id":pack,"qty_milli":1000}],
        "payments":[{"mode":"cash","amount":preview.json()["net_total"]}],
    }, headers={"Idempotency-Key": f"m9-sale-{uuid4()}"})
    assert sale.status_code == 201, sale.text
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM stock_movements WHERE item_id=?", (pack,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM bill_lines WHERE item_id=?", (pack,)).fetchone()[0] == 1
    con.close()
    assert client.put(f"/api/items/{pack}", json={"base_units_milli":4000}).status_code == 409
    assert client.put(f"/api/items/{base}", json={"unit":"g"}).status_code == 409


def test_base_item_with_active_packs_cannot_be_deactivated_and_stock_survives(env):
    client, db_path = env
    base = make_item(client, "BASE")
    pack = make_item(client, "PACK", base_item_id=base, base_units_milli=5000)
    assert client.post(f"/api/items/{base}/deactivate").status_code == 409
    assert client.post(f"/api/items/{pack}/deactivate").status_code == 200
    _seed_history(db_path, base, "stock_movements")
    result = client.post(f"/api/items/{base}/deactivate")
    assert result.status_code == 200 and result.json()["active"] == 0
    stock = client.get(f"/api/stock/{base}").json()
    assert stock["qty_milli"] == 1000 and stock["active"] == 0


def test_inactive_customer_is_rejected_for_new_bill_but_can_pay_receipt(env):
    client, _ = env
    customer = client.post("/api/customers", json={"code":"OLD","name":"Old","opening_balance":10000}).json()["id"]
    assert client.post("/api/opening", json={"as_of":"2026-11-01","user_id":1,"cash":100000}).status_code == 201
    assert client.post(f"/api/customers/{customer}/deactivate").status_code == 200
    line = {"item_id": make_item(client), "qty_milli":1000}
    bill = {"cashier_id":2,"customer_id":customer,"lines":[line],"payments":[{"mode":"cash","amount":65000}]}
    assert client.post("/api/bills/preview", json=bill).status_code == 400
    assert client.post("/api/bills", json=bill,
                       headers={"Idempotency-Key": f"m9-inactive-customer-{uuid4()}"}).status_code == 400
    receipt = client.post("/api/customer-receipts", json={"customer_id":customer,"amount":1000,"mode":"cash","cashier_id":2},
                          headers={"Idempotency-Key": f"m9-receipt-{uuid4()}"})
    assert receipt.status_code == 201, receipt.text


def test_inactive_supplier_with_payable_balance_can_be_paid(client):
    supplier = client.post("/api/suppliers", json={"code":"OLD-SUP","name":"Old supplier","opening_balance":10000}).json()["id"]
    assert client.post("/api/opening", json={"as_of":"2026-11-01","user_id":1,"cash":1}).status_code == 201
    assert client.post(f"/api/suppliers/{supplier}/deactivate").status_code == 200
    payment = client.post("/api/supplier-payments", json={"supplier_id":supplier,"amount":1000,"mode":"upi","cashier_id":2},
                          headers={"Idempotency-Key": "module9-inactive-supplier-payment"})
    assert payment.status_code == 201, payment.text
    assert client.get(f"/api/payables/balances/{supplier}").json()["balance"] == 9000


def test_master_payload_rejects_float_and_unknown_fields(client):
    assert client.post("/api/items", json={"sku":"FLOAT","name":"Float","unit":"Pc","sell_price":100.5}).status_code == 422
    assert client.post("/api/items", json={"sku":"EXTRA","name":"Extra","unit":"Pc","sell_price":100,"surprise":1}).status_code == 422




def test_inactive_base_cannot_be_used_for_a_new_pack(client):
    base = make_item(client, "INACTIVE-BASE")
    assert client.post(f"/api/items/{base}/deactivate").status_code == 200
    response = client.post("/api/items", json={
        "sku":"PACK-OF-INACTIVE","name":"Pack","unit":"Pack","sell_price":100,
        "base_item_id":base,"base_units_milli":5000,
    })
    assert response.status_code == 409



def test_unchanged_inactive_base_reference_is_allowed(client):
    base = make_item(client, "INACTIVE-BASE")
    pack = make_item(client, "INACTIVE-PACK", base_item_id=base, base_units_milli=5000)
    assert client.post(f"/api/items/{pack}/deactivate").status_code == 200
    assert client.post(f"/api/items/{base}/deactivate").status_code == 200
    result = client.put(f"/api/items/{pack}", json={"base_item_id": base, "name": "Renamed pack"})
    assert result.status_code == 200, result.text
    assert result.json()["base_item_id"] == base



@pytest.mark.parametrize(("party_path", "code_key", "prefix"), [
    ("customers", "code", "C"),
    ("suppliers", "code", "SUP"),
])
def test_concurrent_party_auto_codes_serialize_while_sequence_lock_is_held(client, monkeypatch, party_path, code_key, prefix):
    entered_lock = threading.Event()
    release_lock = threading.Event()
    first_thread = []
    original_atomic = master_data.atomic

    @contextmanager
    def pause_first_sequence_transaction(db, *, immediate=False):
        with original_atomic(db, immediate=immediate):
            if immediate and not first_thread:
                first_thread.append(threading.get_ident())
                entered_lock.set()
                assert release_lock.wait(5), "party code sequence gate timed out"
            yield

    monkeypatch.setattr(master_data, "atomic", pause_first_sequence_transaction)

    def create_party(name):
        return client.post(f"/api/{party_path}", json={"name": name})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(create_party, "Concurrent A")
        assert entered_lock.wait(5), "first create did not acquire the sequence write lock"
        second = pool.submit(create_party, "Concurrent B")
        time.sleep(0.15)
        assert not second.done(), "second auto-code create was not serialized behind sequence lock"
        release_lock.set()
        responses = [first.result(timeout=5), second.result(timeout=5)]

    assert [response.status_code for response in responses] == [201, 201]
    assert {response.json()[code_key] for response in responses} == {f"{prefix}001", f"{prefix}002"}



@pytest.mark.parametrize("kind", ["bill_lines", "sales_return_lines", "purchase_lines", "purchase_return_lines", "item_batches", "stock_movements"])
def test_pack_only_history_locks_its_base(env, kind):
    client, db_path = env
    base = make_item(client, "BASE-NO-HISTORY")
    pack = make_item(client, "PACK-HISTORY", base_item_id=base, base_units_milli=5000)
    related = make_item(client, "UNRELATED-HISTORY-PARENT")
    _seed_history(db_path, pack, kind, related_item_id=related)
    result = client.put(f"/api/items/{base}", json={"unit": "kg"})
    assert result.status_code == 409, result.text
