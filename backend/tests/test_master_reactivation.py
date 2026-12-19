"""Master-record reactivation (items, customers, suppliers). Written before the feature: RED until the routes exist.

What the code enforced BEFORE this change, and what these tests preserve:
  * deactivate is POST /api/<kind>/{id}/deactivate, behind the logged-in-user check only (no role check, any signed-in user);
  * GET /api/<kind>?active=0 already lists inactive rows (this is pinned, not new);
  * PUT cannot change `active` (extra fields are forbidden); only the deactivate route does;
  * sku / code are UNIQUE over ALL rows, so an inactive row can never collide with an active one;
  * an inactive pack must not have an ACTIVE pack under an inactive base (create/update refuse an inactive base, the
    importer refuses it, and deactivating a base is refused while an active pack exists).
Reactivation changes ONLY the `active` column of the one selected row. Nothing else in the database may change.
"""
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402,F401
from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

KINDS = ["items", "customers", "suppliers"]
LABEL = {"items": "Item", "customers": "Customer", "suppliers": "Supplier"}


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    db_path = tmp_path / "reactivate.db"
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


def make_item(client, sku="RICE", **extra):
    body = {"sku": sku, "name": sku, "unit": "Bag", "sell_price": 65000, "cost_price": 50000}
    body.update(extra)
    response = client.post("/api/items", json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def snapshot(db_path):
    """Every row of every table, so a test can prove nothing but the selected row's `active` changed."""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {t: [dict(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in tables}
    finally:
        con.close()


def only_active_changed(before, after, table, row_id):
    """Assert the two snapshots differ in exactly one cell: table.row_id.active went 0 -> 1."""
    assert before.keys() == after.keys()
    for name in before:
        if name == "audit_log":
            # P1G1: a real reactivation writes exactly one audit row naming the actor; every earlier row is untouched.
            assert after[name][:len(before[name])] == before[name], "an existing audit row changed"
            added = after[name][len(before[name]):]
            assert len(added) == 1 and added[0]["action"] == "master_reactivated" and added[0]["reference"] == f"{table}:{row_id}", added
        elif name != table:
            assert before[name] == after[name], f"table {name} changed"
    assert len(before[table]) == len(after[table])
    changed = 0
    for old, new in zip(before[table], after[table]):
        if old["id"] == row_id:
            assert old["active"] == 0 and new["active"] == 1
            assert {k: v for k, v in old.items() if k != "active"} == {k: v for k, v in new.items() if k != "active"}
            changed += 1
        else:
            assert old == new
    assert changed == 1


@pytest.fixture()
def world(env):
    """One item, customer and supplier, each with history: opening stock and balances, a posted bill, a receipt, a payment."""
    client, db_path = env
    item = make_item(client, "RICE", barcode="890100000001")
    customer = client.post("/api/customers", json={"code": "C-HIST", "name": "History customer", "opening_balance": 10000}).json()["id"]
    supplier = client.post("/api/suppliers", json={"code": "S-HIST", "name": "History supplier", "opening_balance": 10000}).json()["id"]
    opening = client.post("/api/opening", json={"as_of": "2026-11-01", "user_id": 1, "cash": 1, "lines": [{"item_id": item, "qty_milli": 10000}]})
    assert opening.status_code == 201, opening.text
    bill = client.post("/api/bills", json={"cashier_id": 2, "customer_id": customer, "lines": [{"item_id": item, "qty_milli": 1000}],
                                           "payments": [{"mode": "cash", "amount": 65000}]},
                       headers={"Idempotency-Key": f"react-bill-{uuid4()}"})
    assert bill.status_code == 201, bill.text
    receipt = client.post("/api/customer-receipts", json={"customer_id": customer, "amount": 1000, "mode": "cash", "cashier_id": 2},
                          headers={"Idempotency-Key": f"react-receipt-{uuid4()}"})
    assert receipt.status_code == 201, receipt.text
    payment = client.post("/api/supplier-payments", json={"supplier_id": supplier, "amount": 1000, "mode": "upi", "cashier_id": 2},
                          headers={"Idempotency-Key": f"react-pay-{uuid4()}"})
    assert payment.status_code == 201, payment.text
    return {"items": item, "customers": customer, "suppliers": supplier}


# ---------- listing (the filter already exists; pinned here because the UI now depends on it) ----------
@pytest.mark.parametrize("kind", KINDS)
def test_inactive_records_are_listed_by_active_zero_and_move_back_after_reactivation(env, world, kind):
    client, _ = env
    rid = world[kind]
    ids = lambda flag: [r["id"] for r in client.get(f"/api/{kind}?active={flag}").json()]          # noqa: E731
    assert rid in ids(1) and rid not in ids(0)
    assert client.post(f"/api/{kind}/{rid}/deactivate").status_code == 200
    assert rid in ids(0) and rid not in ids(1)
    response = client.post(f"/api/{kind}/{rid}/reactivate")
    assert response.status_code == 200, response.text
    assert rid in ids(1) and rid not in ids(0)


# ---------- the change touches nothing but the one `active` cell ----------
@pytest.mark.parametrize("kind", KINDS)
def test_reactivation_changes_only_the_active_flag_of_the_selected_record(env, world, kind):
    client, db_path = env
    rid = world[kind]
    assert client.post(f"/api/{kind}/{rid}/deactivate").status_code == 200
    before = snapshot(db_path)
    response = client.post(f"/api/{kind}/{rid}/reactivate")
    assert response.status_code == 200, response.text
    assert response.json()["id"] == rid and response.json()["active"] == 1
    after = snapshot(db_path)
    only_active_changed(before, after, kind, rid)                          # history, stock, ledger, barcodes: identical; audit_log: one new row


@pytest.mark.parametrize("kind", KINDS)
def test_other_records_stay_as_they_were(env, world, kind):
    client, db_path = env
    other = (make_item(client, "OTHER-ITEM") if kind == "items"
             else client.post(f"/api/{kind}", json={"name": "Other"}).json()["id"])
    assert client.post(f"/api/{kind}/{other}/deactivate").status_code == 200
    rid = world[kind]
    assert client.post(f"/api/{kind}/{rid}/deactivate").status_code == 200
    assert client.post(f"/api/{kind}/{rid}/reactivate").status_code == 200
    assert client.get(f"/api/{kind}/{other}").json()["active"] == 0


def test_balances_and_stock_are_the_same_after_a_deactivate_reactivate_round_trip(env, world):
    client, _ = env
    read = lambda: (client.get(f"/api/receivables/balances/{world['customers']}").json(),          # noqa: E731
                    client.get(f"/api/payables/balances/{world['suppliers']}").json(),
                    client.get(f"/api/stock/{world['items']}").json())
    start = read()
    for kind in KINDS:
        assert client.post(f"/api/{kind}/{world[kind]}/deactivate").status_code == 200
    for kind in KINDS:
        assert client.post(f"/api/{kind}/{world[kind]}/reactivate").status_code == 200
    end = read()
    assert start[0] == end[0] and start[1] == end[1]
    assert {k: v for k, v in start[2].items() if k != "active"} == {k: v for k, v in end[2].items() if k != "active"}
    assert end[2]["active"] == 1
    assert client.get(f"/api/items/{world['items']}/barcodes").json()[0]["barcode"] == "890100000001"


# ---------- errors ----------
@pytest.mark.parametrize("kind", KINDS)
def test_unknown_record_is_404(env, kind):
    client, _ = env
    response = client.post(f"/api/{kind}/9999/reactivate")
    assert response.status_code == 404
    assert response.json()["detail"] == f"{LABEL[kind]} not found"


@pytest.mark.parametrize("kind", KINDS)
def test_reactivating_an_already_active_record_is_a_harmless_no_change(env, world, kind):
    """Same as deactivate, which is also a no-error repeat on an already inactive record."""
    client, db_path = env
    before = snapshot(db_path)
    response = client.post(f"/api/{kind}/{world[kind]}/reactivate")
    assert response.status_code == 200 and response.json()["active"] == 1
    assert snapshot(db_path) == before


@pytest.mark.parametrize("kind", KINDS)
def test_put_still_cannot_change_active(env, world, kind):
    client, _ = env
    assert client.post(f"/api/{kind}/{world[kind]}/deactivate").status_code == 200
    assert client.put(f"/api/{kind}/{world[kind]}", json={"active": 1}).status_code == 422
    assert client.get(f"/api/{kind}/{world[kind]}").json()["active"] == 0


# ---------- security: same rules as deactivate ----------
@pytest.mark.parametrize("kind", KINDS)
def test_reactivate_needs_a_session_and_the_csrf_header(env, world, kind):
    client, db_path = env
    assert client.post(f"/api/{kind}/{world[kind]}/deactivate").status_code == 200
    before = snapshot(db_path)
    with client.anonymous():
        assert client.post(f"/api/{kind}/{world[kind]}/reactivate").status_code == 401
    with client.raw():
        assert client.post(f"/api/{kind}/{world[kind]}/reactivate").status_code == 403          # no X-AxomKart-Request header
    assert snapshot(db_path) == before


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("role", ["cashier", "viewer"])
def test_deactivate_and_reactivate_share_one_role_rule_owner_or_manager_only(env, world, kind, role):
    """POLICY (owner decision, P1G1): Owner and Manager may deactivate and reactivate; Cashier and Viewer are refused (403) on both.
    The full role matrix, audit rows and no-change cases are in test_p1g1_master_roles.py."""
    client, db_path = env
    actor = 2 if role == "cashier" else client.seed_user("Viewer", "viewer")
    with client.acting_as(1):
        assert client.post(f"/api/{kind}/{world[kind]}/deactivate").status_code == 200
    before = snapshot(db_path)
    with client.acting_as(actor):
        assert client.post(f"/api/{kind}/{world[kind]}/reactivate").status_code == 403
    with client.acting_as(1):
        assert client.post(f"/api/{kind}/{world[kind]}/reactivate").status_code == 200
    with client.acting_as(actor):
        assert client.post(f"/api/{kind}/{world[kind]}/deactivate").status_code == 403
    assert client.get(f"/api/{kind}/{world[kind]}").json()["active"] == 1
    assert snapshot(db_path)["audit_log"][len(before["audit_log"]):][0]["action"] == "master_reactivated"


# ---------- item pack rule (the only dependency the current code enforces on the active flag) ----------
def test_a_pack_cannot_be_reactivated_while_its_base_is_inactive(env):
    client, db_path = env
    base = make_item(client, "BASE")
    pack = make_item(client, "PACK", base_item_id=base, base_units_milli=5000)
    assert client.post(f"/api/items/{pack}/deactivate").status_code == 200
    assert client.post(f"/api/items/{base}/deactivate").status_code == 200
    before = snapshot(db_path)
    response = client.post(f"/api/items/{pack}/reactivate")
    assert response.status_code == 409
    assert "base" in response.json()["detail"].lower() and "reactivate" in response.json()["detail"].lower()
    assert snapshot(db_path) == before                                                # nothing changed
    assert client.post(f"/api/items/{base}/reactivate").status_code == 200           # base first ...
    assert client.post(f"/api/items/{pack}/reactivate").status_code == 200           # ... then its pack
    assert client.get(f"/api/items/{pack}").json()["base_item_id"] == base


def test_a_base_can_be_reactivated_while_its_pack_stays_inactive(env):
    client, _ = env
    base = make_item(client, "BASE")
    pack = make_item(client, "PACK", base_item_id=base, base_units_milli=5000)
    assert client.post(f"/api/items/{pack}/deactivate").status_code == 200
    assert client.post(f"/api/items/{base}/deactivate").status_code == 200
    assert client.post(f"/api/items/{base}/reactivate").status_code == 200
    assert client.get(f"/api/items/{pack}").json()["active"] == 0


def test_a_pack_whose_base_is_active_reactivates_normally(env):
    client, _ = env
    base = make_item(client, "BASE")
    pack = make_item(client, "PACK", base_item_id=base, base_units_milli=5000)
    assert client.post(f"/api/items/{pack}/deactivate").status_code == 200
    assert client.post(f"/api/items/{pack}/reactivate").status_code == 200


# ---------- things the current code does NOT enforce, so reactivation must not invent them ----------
def test_item_with_an_inactive_default_supplier_can_be_reactivated_and_keeps_that_supplier(env):
    client, _ = env
    supplier = client.post("/api/suppliers", json={"name": "Gone supplier"}).json()["id"]
    item = make_item(client, "SUPPLIED", default_supplier_id=supplier)
    assert client.post(f"/api/items/{item}/deactivate").status_code == 200
    assert client.post(f"/api/suppliers/{supplier}/deactivate").status_code == 200
    response = client.post(f"/api/items/{item}/reactivate")
    assert response.status_code == 200 and response.json()["default_supplier_id"] == supplier


def test_legacy_gstin_customer_without_address_is_reactivated_unchanged(env):
    """G2 only checks the address when a GSTIN or address is edited; reactivation edits neither."""
    client, db_path = env
    con = sqlite3.connect(db_path)
    cid = con.execute("INSERT INTO customers(code,name,gstin,active) VALUES ('LEG-1','Legacy','18AAAAA0000A1Z5',0)").lastrowid
    con.commit()
    con.close()
    response = client.post(f"/api/customers/{cid}/reactivate")
    assert response.status_code == 200, response.text
    assert response.json()["gstin"] == "18AAAAA0000A1Z5" and response.json()["address"] is None


# ---------- the record is usable again ----------
def test_a_reactivated_item_and_customer_can_be_billed_again(env, world):
    client, _ = env
    bill = {"cashier_id": 2, "customer_id": world["customers"], "lines": [{"item_id": world["items"], "qty_milli": 1000}],
            "payments": [{"mode": "cash", "amount": 65000}]}
    assert client.post(f"/api/items/{world['items']}/deactivate").status_code == 200
    assert client.post(f"/api/customers/{world['customers']}/deactivate").status_code == 200
    assert client.post("/api/bills/preview", json=bill).status_code == 400
    assert client.post(f"/api/items/{world['items']}/reactivate").status_code == 200
    assert client.post("/api/bills/preview", json=bill).status_code == 400                     # customer still inactive
    assert client.post(f"/api/customers/{world['customers']}/reactivate").status_code == 200
    assert client.post("/api/bills/preview", json=bill).status_code == 200


def test_a_reactivated_supplier_can_take_a_new_purchase_again(env, world):
    client, _ = env
    body = {"supplier_id": world["suppliers"], "bill_no": "REACT-1", "bill_date": "2026-11-02", "supply_type": "intra",
            "payment_mode": "credit", "lines": [{"item_id": world["items"], "qty_milli": 1000, "unit_cost": 9000}]}
    assert client.post(f"/api/suppliers/{world['suppliers']}/deactivate").status_code == 200
    assert client.post("/api/purchases", json=body).status_code == 400
    assert client.post(f"/api/suppliers/{world['suppliers']}/reactivate").status_code == 200
    assert client.post("/api/purchases", json=body).status_code == 201


# ---------- route inventory (audit pin) ----------
def test_reactivate_routes_are_post_only_and_are_the_only_new_master_write_routes():
    seen = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        for method in getattr(route, "methods", None) or ():
            if method not in ("GET", "HEAD", "OPTIONS") and any(path.startswith(f"/api/{k}") for k in KINDS):
                seen.add((method, path))
    reactivate = {m_p for m_p in seen if m_p[1].endswith("/reactivate")}
    assert reactivate == {("POST", "/api/items/{item_id}/reactivate"),
                          ("POST", "/api/customers/{customer_id}/reactivate"),
                          ("POST", "/api/suppliers/{supplier_id}/reactivate")}, sorted(reactivate)
