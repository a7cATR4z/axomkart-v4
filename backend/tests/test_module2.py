"""Module 2: master-data API tests. Every test uses a throwaway database built from schema.sql."""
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
def client(tmp_path):
    from authkit import authed_client, stamp_revision
    db_path = tmp_path / "test.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.execute("INSERT INTO users(id,name,role,pin_hash) VALUES (1,'Owner','owner','secret-hash')")
    con.execute("INSERT INTO users(id,name,role) VALUES (2,'Cashier','cashier')")
    con.commit()
    con.close()

    test_engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with test_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    test_engine.dispose()


def item(**over):
    body = {"sku": "RICE001", "name": "Rice 10kg", "unit": "Bag", "sell_price": 65000,
            "cost_price": 50000, "gst_rate_bp": 500}
    body.update(over)
    return body


# ---------- health still works ----------
def test_health(client):
    # Module 1 health endpoint reads the real default engine, so only the route's existence is checked here.
    assert any(r.path == "/api/system/health" for r in app.routes)


# ---------- users ----------
def test_users_list_and_get_never_expose_pin_hash(client):
    r = client.get("/api/users")
    assert r.status_code == 200
    assert [u["name"] for u in r.json()] == ["Owner", "Cashier"]
    assert all("pin_hash" not in u for u in r.json())
    r = client.get("/api/users/1")
    assert r.status_code == 200 and r.json() == {"id": 1, "name": "Owner", "role": "owner", "active": 1}


def test_user_not_found(client):
    assert client.get("/api/users/99").status_code == 404


def test_users_cannot_be_deleted(client):
    # Module 4 added create and deactivate; deleting a user is still not possible.
    assert client.delete("/api/users/1").status_code == 405


# ---------- items ----------
def test_item_create_get_list(client):
    r = client.post("/api/items", json=item())
    assert r.status_code == 201
    body = r.json()
    assert body["sku"] == "RICE001" and body["sell_price"] == 65000 and body["active"] == 1
    assert client.get(f"/api/items/{body['id']}").json() == body
    assert len(client.get("/api/items").json()) == 1


def test_item_duplicate_sku_is_409(client):
    client.post("/api/items", json=item())
    r = client.post("/api/items", json=item(name="Other"))
    assert r.status_code == 409 and "UNIQUE" in r.json()["detail"]


def test_item_validation_failures_are_422(client):
    assert client.post("/api/items", json=item(sell_price=-1)).status_code == 422
    assert client.post("/api/items", json=item(sell_price=650.5)).status_code == 422  # no floats for money
    assert client.post("/api/items", json=item(name="  ")).status_code == 422
    assert client.post("/api/items", json=item(allow_fraction=2)).status_code == 422
    assert client.post("/api/items", json=item(surprise=1)).status_code == 422
    assert client.post("/api/items", json={"sku": "A"}).status_code == 422


def test_item_unknown_supplier_is_400(client):
    r = client.post("/api/items", json=item(default_supplier_id=999))
    assert r.status_code == 400 and "FOREIGN KEY" in r.json()["detail"]


def test_item_update_changes_only_sent_fields(client):
    new = client.post("/api/items", json=item()).json()
    r = client.put(f"/api/items/{new['id']}", json={"sell_price": 70000})
    assert r.status_code == 200
    assert r.json()["sell_price"] == 70000 and r.json()["name"] == "Rice 10kg"
    assert client.put(f"/api/items/{new['id']}", json={}).json()["sell_price"] == 70000


def test_item_update_cannot_set_active_directly(client):
    new = client.post("/api/items", json=item()).json()
    assert client.put(f"/api/items/{new['id']}", json={"active": 0}).status_code == 422


def test_item_update_schema_rules_come_back_as_400(client):
    new = client.post("/api/items", json=item()).json()
    # a pack of itself is blocked by the schema CHECK
    r = client.put(f"/api/items/{new['id']}", json={"base_item_id": new["id"], "base_units_milli": 1000})
    assert r.status_code == 400
    # base without pack size is blocked by the schema CHECK
    assert client.put(f"/api/items/{new['id']}", json={"base_item_id": new["id"]}).status_code == 400


def test_item_pack_of_pack_is_blocked_by_schema_trigger(client):
    base = client.post("/api/items", json=item()).json()
    pack = client.post("/api/items", json=item(sku="RICE5", name="Rice 5kg",
                                               base_item_id=base["id"], base_units_milli=500)).json()
    r = client.post("/api/items", json=item(sku="RICE1", name="Rice 1kg",
                                            base_item_id=pack["id"], base_units_milli=200))
    assert r.status_code == 400 and "pack" in r.json()["detail"].lower()


def test_item_update_duplicate_sku_is_409_and_nothing_changes(client):
    client.post("/api/items", json=item())
    other = client.post("/api/items", json=item(sku="DAL001", name="Dal")).json()
    r = client.put(f"/api/items/{other['id']}", json={"sku": "RICE001", "name": "Changed"})
    assert r.status_code == 409
    assert client.get(f"/api/items/{other['id']}").json()["name"] == "Dal"


def test_item_deactivate_and_filter(client):
    a = client.post("/api/items", json=item()).json()
    client.post("/api/items", json=item(sku="DAL001", name="Dal"))
    r = client.post(f"/api/items/{a['id']}/deactivate")
    assert r.status_code == 200 and r.json()["active"] == 0
    assert [i["sku"] for i in client.get("/api/items?active=1").json()] == ["DAL001"]
    assert [i["sku"] for i in client.get("/api/items?active=0").json()] == ["RICE001"]
    assert len(client.get("/api/items").json()) == 2  # nothing is ever deleted


def test_item_not_found_and_no_delete(client):
    assert client.get("/api/items/99").status_code == 404
    assert client.put("/api/items/99", json={"name": "x"}).status_code == 404
    assert client.post("/api/items/99/deactivate").status_code == 404
    new = client.post("/api/items", json=item()).json()
    assert client.delete(f"/api/items/{new['id']}").status_code == 405


# ---------- customers ----------
def test_customer_create_get_update_deactivate(client):
    r = client.post("/api/customers", json={"code": "C001", "name": "Rahul Das", "opening_balance": 5000})
    assert r.status_code == 201
    cid = r.json()["id"]
    assert r.json()["opening_balance"] == 5000 and r.json()["active"] == 1
    assert client.put(f"/api/customers/{cid}", json={"phone": "9000000000"}).json()["phone"] == "9000000000"
    assert client.post(f"/api/customers/{cid}/deactivate").json()["active"] == 0
    assert client.get("/api/customers?active=1").json() == []
    assert len(client.get("/api/customers").json()) == 1


def test_customer_duplicate_code_is_409_and_bad_input_is_422(client):
    client.post("/api/customers", json={"code": "C001", "name": "A"})
    assert client.post("/api/customers", json={"code": "C001", "name": "B"}).status_code == 409
    assert client.post("/api/customers", json={"code": "C002"}).status_code == 422
    assert client.post("/api/customers", json={"code": "C002", "name": "B", "opening_balance": 1.5}).status_code == 422


def test_customer_not_found(client):
    assert client.get("/api/customers/99").status_code == 404
    assert client.put("/api/customers/99", json={"name": "x"}).status_code == 404
    assert client.post("/api/customers/99/deactivate").status_code == 404


# ---------- suppliers ----------
def test_supplier_create_get_update_deactivate(client):
    r = client.post("/api/suppliers", json={"code": "SUP001", "name": "Grocery Distributor",
                                            "state_code": "18", "credit_days": 15})
    assert r.status_code == 201 and r.json()["credit_days"] == 15
    sid = r.json()["id"]
    assert client.put(f"/api/suppliers/{sid}", json={"credit_days": 30}).json()["credit_days"] == 30
    assert client.post(f"/api/suppliers/{sid}/deactivate").json()["active"] == 0
    assert client.get(f"/api/suppliers/{sid}").status_code == 200


def test_supplier_rules(client):
    client.post("/api/suppliers", json={"code": "SUP001", "name": "A"})
    assert client.post("/api/suppliers", json={"code": "SUP001", "name": "B"}).status_code == 409
    assert client.post("/api/suppliers", json={"code": "SUP002", "name": "B", "credit_days": -1}).status_code == 422
    new = client.post("/api/suppliers", json={"code": "SUP003", "name": "C"}).json()
    assert client.put(f"/api/suppliers/{new['id']}", json={"credit_days": -5}).status_code == 422


def test_supplier_not_found(client):
    assert client.get("/api/suppliers/99").status_code == 404
    assert client.put("/api/suppliers/99", json={"name": "x"}).status_code == 404
    assert client.post("/api/suppliers/99/deactivate").status_code == 404


def test_item_can_point_at_a_created_supplier(client):
    sid = client.post("/api/suppliers", json={"code": "SUP001", "name": "A"}).json()["id"]
    r = client.post("/api/items", json=item(default_supplier_id=sid))
    assert r.status_code == 201 and r.json()["default_supplier_id"] == sid
