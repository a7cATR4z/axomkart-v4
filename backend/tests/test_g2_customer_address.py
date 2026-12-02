"""G2: a customer with a GSTIN must have an address. Regression tests written BEFORE any code (design section 5,
tests 1-5 and 9; owner decisions D1-D4, 1 Dec 2026).

Red/green policy for this file: a test that needs the new behaviour is RED until the code exists. Tests marked
GUARD pass today and must keep passing (they stop an over-strict implementation: legacy edits, every 409 case, the
importer). Legacy rows (GSTIN customer with a blank address) can only be made by SQL, because the new rule refuses
them through the API.

The lock check must run first: a forbidden change is 409 (LOCK_TEXT), never 422, even if the same request fills the address.
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from test_customer_lock import LOCK_TEXT, env, put, seed_bill  # noqa: E402,F401  (env is a fixture)

from app.main import app  # noqa: E402

MSG = "Enter the buyer's address: a customer with a GSTIN needs one for the tax invoice."
G = "18AAAAA0000A1Z5"
G_OTHER = "18BBBBB1111B1Z6"
ABSENT = "__absent__"                       # the key is left out of the request
BLANKS = [None, "", "   "]                  # NULL, empty and whitespace-only are the same blank value
NEW_ADDRESS = "7 New Street, Guwahati"


# ---------- helpers ----------
def sql_customer(db_path, address, gstin=G, name="Legacy Traders", code=None, phone=None):
    """Insert a customer straight into the throw-away database (bypasses every API rule, like legacy/imported rows)."""
    con = sqlite3.connect(db_path)
    try:
        code = code or f"LEG-{con.execute('SELECT COUNT(*) FROM customers').fetchone()[0] + 1}"
        cur = con.execute("INSERT INTO customers(code,name,phone,gstin,address,notes) VALUES (?,?,?,?,?,'n1')",
                          (code, name, phone, gstin, address))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def row(db_path, customer_id):
    con = sqlite3.connect(db_path)
    try:
        return con.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
    finally:
        con.close()


def columns(db_path):
    con = sqlite3.connect(db_path)
    try:
        return [r[1] for r in con.execute("PRAGMA table_info(customers)")]
    finally:
        con.close()


def create_body(gstin=ABSENT, address=ABSENT, **extra):
    body = {"name": "New Buyer", "phone": "9000000001"}
    if gstin != ABSENT:
        body["gstin"] = gstin
    if address != ABSENT:
        body["address"] = address
    body.update(extra)
    return body


def api_customer(client, gstin=ABSENT, address=ABSENT, **extra):
    response = client.post("/api/customers", json=create_body(gstin, address, **extra))
    assert response.status_code == 201, response.text
    return response.json()["id"]


def assert_g2_refused(response):
    assert response.status_code == 422, response.text
    assert MSG in str(response.json()["detail"]), response.text


def assert_lock_refused(response):
    """409 with the lock text: proves the lock check ran before any address validation."""
    assert response.status_code == 409, response.text
    assert LOCK_TEXT in response.json()["detail"], response.text


def locks(client, customer_id):
    response = client.get(f"/api/customers/{customer_id}/locks")
    assert response.status_code == 200, response.text
    return response.json()


def full_form(customer_row, cols, **override):
    """What the setup screen resends on Save: every field."""
    data = dict(zip(cols, customer_row))
    body = {k: data[k] for k in ("code", "name", "phone", "gstin", "address", "created_at", "notes")}
    body.update(override)
    return body


# ---------- 1. create ----------
@pytest.mark.parametrize("gstin", [G, f"  {G}  "])
@pytest.mark.parametrize("address", [ABSENT, None, "", "   "])
def test_create_with_a_gstin_and_no_address_is_refused_and_creates_nothing(env, gstin, address):    # RED
    client, _ = env
    with client.acting_as(1):
        assert_g2_refused(client.post("/api/customers", json=create_body(gstin, address)))
        assert client.get("/api/customers").json() == []


@pytest.mark.parametrize("gstin", [ABSENT, None, "", "   "])
def test_create_without_a_gstin_needs_no_address(env, gstin):                                       # GUARD
    client, db_path = env
    with client.acting_as(1):
        cid = api_customer(client, gstin=gstin)
    assert row(db_path, cid) is not None


def test_create_with_a_gstin_and_an_address_succeeds_and_keeps_the_address(env):                    # GUARD
    client, _ = env
    with client.acting_as(1):
        response = client.post("/api/customers", json=create_body(G, NEW_ADDRESS))
        assert response.status_code == 201, response.text
        assert response.json()["address"] == NEW_ADDRESS and response.json()["gstin"] == G


# ---------- 2. update, customer without bills ----------
@pytest.mark.parametrize("body", [
    {"gstin": G},
    {"gstin": G, "address": None},
    {"gstin": G, "address": ""},
    {"gstin": G, "address": "   "},
])
def test_adding_a_gstin_to_an_address_less_customer_without_an_address_is_refused(env, body):       # RED
    client, db_path = env
    with client.acting_as(1):
        cid = api_customer(client)
        before = row(db_path, cid)
        assert_g2_refused(put(client, cid, body))
    assert row(db_path, cid) == before


def test_adding_a_gstin_with_an_address_in_the_same_request_succeeds(env):                          # GUARD
    client, _ = env
    with client.acting_as(1):
        cid = api_customer(client)
        response = put(client, cid, {"gstin": G, "address": NEW_ADDRESS})
        assert response.status_code == 200, response.text
        assert (response.json()["gstin"], response.json()["address"]) == (G, NEW_ADDRESS)


def test_adding_a_gstin_to_a_customer_who_already_has_an_address_succeeds(env):                     # GUARD
    client, _ = env
    with client.acting_as(1):
        cid = api_customer(client, address="Old Road")           # the resulting record (stored address + request) is valid
        response = put(client, cid, {"gstin": G})
        assert response.status_code == 200, response.text


@pytest.mark.parametrize("address", BLANKS)
def test_clearing_the_address_of_an_unbilled_gstin_customer_is_refused(env, address):               # RED
    client, db_path = env
    with client.acting_as(1):
        cid = api_customer(client, G, "Old Road")
        before = row(db_path, cid)
        assert_g2_refused(put(client, cid, {"address": address}))
    assert row(db_path, cid) == before


@pytest.mark.parametrize("billed", [False, True])
@pytest.mark.parametrize("stored", BLANKS)
def test_legacy_blank_address_gstin_customer_keeps_phone_only_edits(env, stored, billed):           # GUARD
    client, db_path = env
    cid = sql_customer(db_path, stored)
    if billed:
        seed_bill(db_path, cid)
    with client.acting_as(1):
        response = put(client, cid, {"phone": "9222222222"})
        assert response.status_code == 200, response.text
    assert response.json()["phone"] == "9222222222"


@pytest.mark.parametrize("billed", [False, True])
@pytest.mark.parametrize("resent", BLANKS)
@pytest.mark.parametrize("stored", BLANKS)
def test_legacy_unchanged_blank_address_can_be_resent_by_the_setup_screen(env, stored, resent, billed):    # GUARD
    client, db_path = env
    cid = sql_customer(db_path, stored)
    if billed:
        seed_bill(db_path, cid)
    cols = columns(db_path)
    with client.acting_as(1):
        body = full_form(row(db_path, cid), cols, address=resent, phone="9333333333", notes="after edit")
        response = put(client, cid, body)
        assert response.status_code == 200, response.text
    assert (response.json()["phone"], response.json()["notes"]) == ("9333333333", "after edit")
    assert (response.json()["address"] or "").strip() == ""


def test_legacy_blank_address_gstin_customer_without_bills_can_still_be_renamed_and_completed(env):   # GUARD
    client, db_path = env
    cid = sql_customer(db_path, None)
    with client.acting_as(1):
        assert put(client, cid, {"name": "Renamed Traders"}).status_code == 200
        done = put(client, cid, {"address": NEW_ADDRESS})
        assert done.status_code == 200, done.text
    assert row(db_path, cid)[columns(db_path).index("address")] == NEW_ADDRESS


@pytest.mark.parametrize("stored", [None, "   "])
@pytest.mark.parametrize("new_gstin", [G_OTHER, G.lower()])        # a case-only edit is still a change (case-sensitive compare)
def test_changing_a_mistyped_gstin_on_an_unbilled_legacy_row_needs_an_address(env, stored, new_gstin):    # RED
    client, db_path = env
    cid = sql_customer(db_path, stored)
    before = row(db_path, cid)
    with client.acting_as(1):
        assert_g2_refused(put(client, cid, {"gstin": new_gstin}))
        assert row(db_path, cid) == before
        ok = put(client, cid, {"gstin": new_gstin, "address": NEW_ADDRESS})        # GUARD half: allowed with an address
        assert ok.status_code == 200, ok.text
        assert (ok.json()["gstin"], ok.json()["address"]) == (new_gstin, NEW_ADDRESS)


@pytest.mark.parametrize("cleared", ["", None, "   "])
def test_clearing_the_gstin_of_an_unbilled_legacy_row_needs_no_address(env, cleared):               # GUARD
    client, db_path = env
    cid = sql_customer(db_path, None)
    with client.acting_as(1):
        response = put(client, cid, {"gstin": cleared})
        assert response.status_code == 200, response.text


# ---------- 3. the lock: 409 always comes before 422 ----------
@pytest.mark.parametrize("body", [
    {"gstin": G},
    {"gstin": G, "address": ""},
    {"gstin": G, "address": "   "},
    {"gstin": G, "address": "9 Some Road"},
    {"gstin": G, "name": "Renamed"},
])
def test_billed_no_gstin_customer_adding_a_gstin_is_409_not_422(env, body):                         # GUARD
    client, db_path = env
    with client.acting_as(1):
        cid = api_customer(client)                                  # no GSTIN, no address
        seed_bill(db_path, cid)
        before = row(db_path, cid)
        assert_lock_refused(put(client, cid, body))
    assert row(db_path, cid) == before


@pytest.mark.parametrize("address", [None, "", "   ", "Another Road"])
def test_billed_gstin_customer_with_an_address_cannot_blank_or_change_it(env, address):             # GUARD
    client, db_path = env
    with client.acting_as(1):
        cid = api_customer(client, G, "Old Road")
        seed_bill(db_path, cid)
        before = row(db_path, cid)
        assert_lock_refused(put(client, cid, {"address": address}))
    assert row(db_path, cid) == before


@pytest.mark.parametrize("stored", [None, "   "])
@pytest.mark.parametrize("body", [
    {"name": "Changed"},
    {"name": "Changed", "address": NEW_ADDRESS},
    {"gstin": G_OTHER, "address": NEW_ADDRESS},
    {"gstin": G_OTHER},
    {"gstin": "", "address": NEW_ADDRESS},
    {"gstin": None, "address": NEW_ADDRESS},
    {"name": "Changed", "gstin": G_OTHER, "address": NEW_ADDRESS},
])
def test_billed_blank_address_gstin_customer_still_refuses_name_and_gstin_changes_and_saves_nothing(env, stored, body):   # GUARD
    client, db_path = env
    cid = sql_customer(db_path, stored)
    seed_bill(db_path, cid)
    before = row(db_path, cid)
    with client.acting_as(1):
        assert_lock_refused(put(client, cid, body))
    assert row(db_path, cid) == before


@pytest.mark.parametrize("stored", BLANKS)
def test_billed_blank_address_gstin_customer_can_get_its_address(env, stored):                      # RED
    client, db_path = env
    cid = sql_customer(db_path, stored)
    seed_bill(db_path, cid)
    with client.acting_as(1):
        response = put(client, cid, {"address": NEW_ADDRESS})
        assert response.status_code == 200, response.text
    assert response.json()["address"] == NEW_ADDRESS


@pytest.mark.parametrize("stored", BLANKS)
def test_the_setup_screens_full_resend_can_fill_the_address_of_a_billed_blank_address_customer(env, stored):   # RED
    client, db_path = env
    cid = sql_customer(db_path, stored)
    seed_bill(db_path, cid)
    cols = columns(db_path)
    with client.acting_as(1):
        response = put(client, cid, full_form(row(db_path, cid), cols, address=NEW_ADDRESS, phone="9444444444"))
        assert response.status_code == 200, response.text
    assert (response.json()["address"], response.json()["phone"]) == (NEW_ADDRESS, "9444444444")


def test_once_filled_the_address_is_locked_again_and_listed_as_locked(env):                          # RED
    client, db_path = env
    cid = sql_customer(db_path, None)
    seed_bill(db_path, cid)
    with client.acting_as(1):
        assert put(client, cid, {"address": NEW_ADDRESS}).status_code == 200
        for address in ("Different Road", None, "", "   "):
            assert_lock_refused(put(client, cid, {"address": address}))
        assert locks(client, cid) == {"has_bills": True, "locked_fields": ["gstin", "name", "address"]}
    assert row(db_path, cid)[columns(db_path).index("address")] == NEW_ADDRESS


# ---------- 4. /locks ----------
@pytest.mark.parametrize("stored", BLANKS)
def test_locks_leave_the_address_editable_while_it_is_blank(env, stored):                           # RED
    client, db_path = env
    cid = sql_customer(db_path, stored)
    seed_bill(db_path, cid)
    with client.acting_as(1):
        assert locks(client, cid) == {"has_bills": True, "locked_fields": ["gstin", "name"]}


def test_locks_list_the_address_once_it_is_filled(env):                                             # GUARD
    client, db_path = env
    with client.acting_as(1):
        cid = api_customer(client, G, "Old Road")
        seed_bill(db_path, cid)
        assert locks(client, cid) == {"has_bills": True, "locked_fields": ["gstin", "name", "address"]}


@pytest.mark.parametrize("address", [ABSENT, "Old Road"])
def test_locks_for_a_billed_no_gstin_customer_are_unchanged(env, address):                          # GUARD
    client, db_path = env
    with client.acting_as(1):
        cid = api_customer(client, address=address)
        seed_bill(db_path, cid)
        assert locks(client, cid) == {"has_bills": True, "locked_fields": ["gstin"]}


def test_locks_for_a_billed_whitespace_gstin_customer_are_unchanged(env):                           # GUARD
    client, db_path = env
    cid = sql_customer(db_path, None, gstin="   ")
    seed_bill(db_path, cid)
    with client.acting_as(1):
        assert locks(client, cid) == {"has_bills": True, "locked_fields": ["gstin"]}


def test_locks_for_an_unbilled_legacy_row_are_empty(env):                                           # GUARD
    client, db_path = env
    cid = sql_customer(db_path, None)
    with client.acting_as(1):
        assert locks(client, cid) == {"has_bills": False, "locked_fields": []}


# ---------- 5. completing the address changes only the address ----------
@pytest.mark.parametrize("stored", [None, "   "])
def test_completing_the_address_changes_only_the_address_column(env, stored):                       # RED
    client, db_path = env
    cid = sql_customer(db_path, stored, phone="9555555555")
    seed_bill(db_path, cid)
    cols = columns(db_path)
    before = row(db_path, cid)
    bills_before = sqlite3.connect(db_path).execute("SELECT * FROM bills ORDER BY id").fetchall()
    with client.acting_as(1):
        assert put(client, cid, {"address": NEW_ADDRESS}).status_code == 200
    after = row(db_path, cid)
    changed = [c for c, b, a in zip(cols, before, after) if b != a]
    assert changed == ["address"], changed
    assert after[cols.index("address")] == NEW_ADDRESS
    assert sqlite3.connect(db_path).execute("SELECT * FROM bills ORDER BY id").fetchall() == bills_before


# ---------- write-route inventory (audit pin) ----------
def test_the_only_customer_write_routes_are_the_audited_ones():                                     # GUARD
    """Design section 2: create, update and deactivate under /api/customers, plus the one-shot V3 importer.
    A new route that can write customer name, GSTIN or address must be reviewed against G2 before this list changes.
    Reviewed for master-record reactivation: POST .../reactivate sets only `active`; it cannot write name, GSTIN or address
    (test_master_reactivation.py compares every table before and after)."""
    seen = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        for method in getattr(route, "methods", None) or ():
            if method not in ("GET", "HEAD", "OPTIONS") and (path.startswith("/api/customers") or path.startswith("/api/migration")):
                seen.add((method, path))
    assert seen == {
        ("POST", "/api/customers"),
        ("PUT", "/api/customers/{customer_id}"),
        ("POST", "/api/customers/{customer_id}/deactivate"),
        ("POST", "/api/customers/{customer_id}/reactivate"),
        ("POST", "/api/migration/import"),
    }, sorted(seen)


# ---------- 9. importer pin ----------
def test_the_v3_importer_still_imports_a_gstin_customer_without_an_address(env):                    # GUARD
    client, db_path = env
    payload = {
        "as_of": "2026-11-01", "equity_account": "3000", "cash": 100,
        "workbook": {"accounts": [{"code": "1000", "debit": 100, "credit": 0}, {"code": "3000", "debit": 0, "credit": 100}]},
        "customers": [
            {"code": "IMP-1", "name": "Imported GST Buyer", "gstin": G},                       # address key absent
            {"code": "IMP-2", "name": "Imported GST Buyer Two", "gstin": G_OTHER, "address": None},
        ],
    }
    with client.acting_as(1):
        response = client.post("/api/migration/import", json=payload)
        assert response.status_code == 201, response.text
    con = sqlite3.connect(db_path)
    rows = con.execute("SELECT code, gstin, address FROM customers ORDER BY code").fetchall()
    con.close()
    assert rows == [("IMP-1", G, None), ("IMP-2", G_OTHER, None)], json.dumps(rows)
