"""Customer tax-identity lock (V4 GST invoice step 1); written before the route change.

Rule: once any bill references a customer (open, posted or later voided), GSTIN may not change,
including adding or clearing it. If the customer has a GSTIN, name and address are locked too.
Phone, notes and the other fields stay editable. Blank, whitespace and NULL are the same value.
"""
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

LOCK_TEXT = "Create a new customer code for a changed GSTIN"


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    db_path = tmp_path / "customer-lock.db"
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


def make_customer(client, **extra):
    body = {"name": "Ranjit Traders", "phone": "9000000001", "address": "Fancy Bazar, Guwahati", "notes": "n1"}
    body.update(extra)
    response = client.post("/api/customers", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def seed_bill(db_path, customer_id, status="posted", invoice_no="LOCK-1"):
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(
        "INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,net_total,status) "
        "VALUES (?, '2026-11-01 10:00:00', ?, 1, 'inclusive', 100, 100, ?)",
        (invoice_no, customer_id, status),
    )
    con.commit()
    con.close()


def put(client, customer_id, body):
    return client.put(f"/api/customers/{customer_id}", json=body)


def assert_locked(response):
    assert response.status_code == 409, response.text
    assert LOCK_TEXT in response.json()["detail"]


def test_customer_without_bills_is_fully_editable(env):
    client, _ = env
    with client.acting_as(1):
        c = make_customer(client, gstin="18AAAAA0000A1Z5")
        response = put(client, c["id"], {"gstin": "18BBBBB1111B1Z6", "name": "New name", "address": "New address"})
        assert response.status_code == 200, response.text
        assert response.json()["gstin"] == "18BBBBB1111B1Z6"
        cleared = put(client, c["id"], {"gstin": ""})
        assert cleared.status_code == 200, cleared.text
        locks = client.get(f"/api/customers/{c['id']}/locks")
    assert locks.status_code == 200
    assert locks.json() == {"has_bills": False, "locked_fields": []}


@pytest.mark.parametrize("status", ["open", "posted"])
@pytest.mark.parametrize("field,value", [
    ("gstin", "18BBBBB1111B1Z6"),
    ("gstin", ""),
    ("gstin", None),
    ("name", "Different Traders"),
    ("address", "Paltan Bazar"),
    ("address", None),
])
def test_gstin_customer_identity_is_locked_after_any_bill(env, status, field, value):
    client, db_path = env
    with client.acting_as(1):
        c = make_customer(client, gstin="18AAAAA0000A1Z5")
        seed_bill(db_path, c["id"], status=status)
        assert_locked(put(client, c["id"], {field: value}))
        after = client.get(f"/api/customers/{c['id']}").json()
    assert (after["gstin"], after["name"], after["address"]) == ("18AAAAA0000A1Z5", "Ranjit Traders", "Fancy Bazar, Guwahati")


def test_gstin_customer_keeps_phone_notes_and_unchanged_values_editable(env):
    client, db_path = env
    with client.acting_as(1):
        c = make_customer(client, gstin="18AAAAA0000A1Z5")
        seed_bill(db_path, c["id"])
        # The setup screen resends every field; unchanged identity values must pass.
        response = put(client, c["id"], {
            "name": "Ranjit Traders", "gstin": " 18AAAAA0000A1Z5 ", "address": "Fancy Bazar, Guwahati",
            "phone": "9000000002", "notes": "credit customer",
        })
        assert response.status_code == 200, response.text
        locks = client.get(f"/api/customers/{c['id']}/locks").json()
    assert (response.json()["phone"], response.json()["notes"]) == ("9000000002", "credit customer")
    assert locks == {"has_bills": True, "locked_fields": ["gstin", "name", "address"]}


def test_customer_without_gstin_keeps_name_and_address_but_cannot_add_gstin(env):
    client, db_path = env
    with client.acting_as(1):
        c = make_customer(client)
        seed_bill(db_path, c["id"])
        assert_locked(put(client, c["id"], {"gstin": "18AAAAA0000A1Z5"}))
        ok = put(client, c["id"], {"name": "Ranjit Store", "address": "Zoo Road", "gstin": None, "phone": None})
        assert ok.status_code == 200, ok.text
        blank = put(client, c["id"], {"gstin": "   "})   # whitespace is still "no GSTIN"
        assert blank.status_code == 200, blank.text
        locks = client.get(f"/api/customers/{c['id']}/locks").json()
    assert (ok.json()["name"], ok.json()["address"]) == ("Ranjit Store", "Zoo Road")
    assert locks == {"has_bills": True, "locked_fields": ["gstin"]}


def test_whitespace_gstin_customer_is_treated_as_no_gstin(env):
    client, db_path = env
    with client.acting_as(1):
        c = make_customer(client)
        con = sqlite3.connect(db_path)
        con.execute("UPDATE customers SET gstin = '   ' WHERE id = ?", (c["id"],))
        con.commit()
        con.close()
        seed_bill(db_path, c["id"])
        assert put(client, c["id"], {"name": "Renamed", "gstin": None}).status_code == 200
        assert_locked(put(client, c["id"], {"gstin": "18AAAAA0000A1Z5"}))


def test_inactive_customer_follows_the_same_lock(env):
    client, db_path = env
    with client.acting_as(1):
        c = make_customer(client, gstin="18AAAAA0000A1Z5")
        seed_bill(db_path, c["id"])
        assert client.post(f"/api/customers/{c['id']}/deactivate").json()["active"] == 0
        assert_locked(put(client, c["id"], {"gstin": "18BBBBB1111B1Z6"}))
        assert_locked(put(client, c["id"], {"name": "Other"}))
        assert put(client, c["id"], {"phone": "9111111111"}).status_code == 200


def test_another_customers_bill_does_not_lock(env):
    client, db_path = env
    with client.acting_as(1):
        billed = make_customer(client, gstin="18AAAAA0000A1Z5")
        fresh = make_customer(client, name="Fresh", gstin="18CCCCC2222C1Z7")
        seed_bill(db_path, billed["id"])
        assert put(client, fresh["id"], {"gstin": "18DDDDD3333D1Z8", "name": "Fresh 2"}).status_code == 200


def test_new_code_is_the_path_for_a_changed_gstin(env):
    client, db_path = env
    with client.acting_as(1):
        old = make_customer(client, gstin="18AAAAA0000A1Z5")
        seed_bill(db_path, old["id"])
        new = make_customer(client, gstin="18BBBBB1111B1Z6")
        assert new["code"] != old["code"]
        assert client.get(f"/api/customers/{old['id']}").json()["gstin"] == "18AAAAA0000A1Z5"


def test_lock_endpoint_and_put_return_404_for_missing_customer(env):
    client, _ = env
    with client.acting_as(1):
        assert client.get("/api/customers/999/locks").status_code == 404
        assert put(client, 999, {"gstin": "18AAAAA0000A1Z5"}).status_code == 404
