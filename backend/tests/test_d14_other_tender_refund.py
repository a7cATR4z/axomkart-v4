"""D14: an `other` payment is not cash, UPI or card money received.

Owner rule (2026-12-20): for any bill that has an `other` payment, automated cash / UPI / card refunds are refused
(sales return, return preview and bill void). Such refunds are handled outside the app and recorded manually with an audit
note. Pure cash / UPI / card bills keep their refund path. Business rule only: no schema, migration or database change,
and RULES_VERSION stays 1.

Every test uses a throwaway database built from schema.sql and posts documents through the real API.
"""
import hashlib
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
INSERT INTO customers(id,code,name) VALUES (1,'C001','Regular customer');
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp) VALUES (3,'TEA','Tea Gold','Pack',22000,18900,500);
"""
UNIT = 22000
MODES = ("cash", "upi", "card")
ALL_MODES = MODES + ("credit_adjust",)          # credit_adjust is refused on Other bills too (owner decision F1/N1)
TABLES = ("bills", "bill_lines", "payments", "sales_returns", "sales_return_lines", "stock_movements", "journal_entries",
          "journal_lines", "document_sequences", "idempotency_keys", "audit_log", "bill_voids")


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "d14.db"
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
            buy(client)
            yield client, db_path
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def snapshot(db_path):
    return {table: q(db_path, f"SELECT * FROM {table} ORDER BY 1") for table in TABLES}


def buy(client):
    body = {"supplier_id": 1, "bill_no": "T1", "bill_date": "2026-11-01", "supply_type": "intra",
            "payment_mode": "cash", "lines": [{"item_id": 3, "qty_milli": 20000, "unit_cost": 18900}]}
    pid = client.post("/api/purchases", json=body).json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
    assert client.post(f"/api/purchases/{pid}/post", json={"user_id": 1}).status_code == 200


def sale(client, payments, units=1, customer_id=None):
    body = {"cashier_id": 2, "lines": [{"item_id": 3, "qty_milli": units * 1000}], "payments": payments}
    if customer_id is not None:
        body["customer_id"] = customer_id
    response = client.post("/api/bills", json=body, headers={"Idempotency-Key": f"d14-sale-{uuid4()}"})
    assert response.status_code == 201, response.text
    return response.json()


def other_bill(client):
    return sale(client, [{"mode": "other", "amount": UNIT, "ref": "CHQ-0001"}], customer_id=1)


def split_bill(client):
    return sale(client, [{"mode": "upi", "amount": 10000}, {"mode": "other", "amount": UNIT - 10000, "ref": "CHQ-0002"}],
                customer_id=1)


def return_body(bill, mode, units=1):
    return {"bill_id": bill["id"], "cashier_id": 2, "refund_mode": mode, "approved_by": 4,
            "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": units * 1000}]}


def post_return(client, bill, mode, units=1):
    return client.post("/api/returns", json=return_body(bill, mode, units), headers={"Idempotency-Key": f"d14-return-{uuid4()}"})


def post_void(client, bill, mode):
    return client.post(f"/api/bills/{bill['id']}/void", json={
        "voided_by": 2, "refund_mode": mode, "approved_by": 4, "reason": "Customer cancelled",
    }, headers={"Idempotency-Key": f"d14-void-{uuid4()}"})


def assert_refused(response):
    assert response.status_code == 409, response.text
    text = response.text.lower()
    assert "other" in text and "outside" in text       # says why, and where the refund is handled


# ---------- refused: bills with an other payment ----------

@pytest.mark.parametrize("mode", ALL_MODES)
def test_full_other_bill_refuses_automated_return_with_no_writes(env, mode):
    client, db_path = env
    bill = other_bill(client)
    before = snapshot(db_path)
    assert_refused(post_return(client, bill, mode))
    assert snapshot(db_path) == before


@pytest.mark.parametrize("mode", ALL_MODES)
def test_split_upi_plus_other_bill_refuses_automated_return_with_no_writes(env, mode):
    client, db_path = env
    bill = split_bill(client)
    before = snapshot(db_path)
    assert_refused(post_return(client, bill, mode))
    assert snapshot(db_path) == before


@pytest.mark.parametrize("mode", ALL_MODES)
def test_return_preview_is_refused_too(env, mode):
    client, db_path = env
    bill = other_bill(client)
    before = snapshot(db_path)
    response = client.post("/api/returns/preview", json=return_body(bill, mode))
    assert_refused(response)
    assert snapshot(db_path) == before


@pytest.mark.parametrize("mode", ALL_MODES)
def test_void_of_an_other_bill_is_refused_with_no_writes(env, mode):
    client, db_path = env
    bill = split_bill(client)
    before = snapshot(db_path)
    assert_refused(post_void(client, bill, mode))
    assert snapshot(db_path) == before


def seed_legacy_other_bill(db_path):
    """A bill from before references were required: an `other` payment whose ref is NULL (payments are immutable once posted)."""
    con = sqlite3.connect(db_path)
    try:
        bill_id = con.execute(
            "INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,igst,round_off,"
            "net_total,credit_due) VALUES ('LEGACY-OTHER-1','2026-11-01 10:00:00',NULL,2,'inclusive',20952,524,524,0,0,22000,0)"
        ).lastrowid
        line_id = con.execute(
            "INSERT INTO bill_lines(bill_id,line_no,item_id,product,qty_milli,unit_price,discount,taxable,gst_rate_bp,"
            "cgst,sgst,igst,line_total,unit_cost,cogs) VALUES (?,1,3,'Tea Gold',1000,22000,0,20952,500,524,524,0,22000,18900,18900)",
            (bill_id,)).lastrowid
        con.execute("INSERT INTO payments(bill_id,mode,amount,ref) VALUES (?,'other',22000,NULL)", (bill_id,))
        con.execute("UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
        con.commit()
        return {"id": bill_id, "lines": [{"id": line_id}]}
    finally:
        con.close()


def test_note_first_then_credit_adjust_is_refused_so_the_customer_is_not_paid_twice(env):
    client, db_path = env
    bill = other_bill(client)
    assert post_note(client, bill, amount=UNIT).status_code == 201
    before = snapshot(db_path)
    assert_refused(post_return(client, bill, "credit_adjust"))
    assert_refused(post_void(client, bill, "credit_adjust"))
    assert snapshot(db_path) == before


def test_credit_adjust_on_an_other_bill_with_no_customer_is_refused_by_d14(env):
    client, db_path = env
    bill = sale(client, [{"mode": "other", "amount": UNIT, "ref": "CHQ-0004"}])
    before = snapshot(db_path)
    assert_refused(post_return(client, bill, "credit_adjust"))
    assert snapshot(db_path) == before


def test_credit_adjust_on_a_pure_cash_bill_with_a_customer_is_unaffected(env):
    client, _ = env
    bill = sale(client, [{"mode": "cash", "amount": UNIT}], customer_id=1)
    assert post_return(client, bill, "credit_adjust").status_code == 201


def test_legacy_other_bill_without_a_reference_is_refused_too(env):
    client, db_path = env
    bill = seed_legacy_other_bill(db_path)
    before = snapshot(db_path)
    assert_refused(post_return(client, bill, "cash"))
    assert snapshot(db_path) == before


def test_refusal_does_not_burn_the_idempotency_key_or_the_return_number(env):
    client, db_path = env
    bill = other_bill(client)
    key = "d14-same-key"
    before = snapshot(db_path)
    first = client.post("/api/returns", json=return_body(bill, "cash"), headers={"Idempotency-Key": key})
    second = client.post("/api/returns", json=return_body(bill, "cash"), headers={"Idempotency-Key": key})
    assert first.status_code == second.status_code == 409
    assert snapshot(db_path) == before


# ---------- unaffected: pure cash / UPI / card bills ----------

@pytest.mark.parametrize("mode", MODES)
def test_pure_bill_refund_path_is_unaffected(env, mode):
    client, db_path = env
    bill = sale(client, [{"mode": mode, "amount": UNIT}])
    response = post_return(client, bill, mode)
    assert response.status_code == 201, response.text
    assert response.json()["refund_mode"] == mode


def test_split_cash_plus_upi_bill_refund_and_void_are_unaffected(env):
    client, db_path = env
    bill = sale(client, [{"mode": "cash", "amount": 12000}, {"mode": "upi", "amount": UNIT - 12000}], units=1)
    assert post_return(client, bill, "cash").status_code == 201
    other = sale(client, [{"mode": "cash", "amount": 12000}, {"mode": "upi", "amount": UNIT - 12000}], units=1)
    assert post_void(client, other, "upi").status_code == 201


# ---------- manual / external refund record ----------

def note_body(**changes):
    body = {"user_id": 1, "bill_id": 0, "amount": UNIT, "reason": "Refunded by cheque at the counter", "reference": "CHQ-0001 returned"}
    body.update(changes)
    return body


def post_note(client, bill, key=None, **changes):
    headers = {"Idempotency-Key": key or f"d14-note-{uuid4()}"}
    return client.post("/api/returns/external-refund-note", json=note_body(bill_id=bill["id"], **changes), headers=headers)


def test_owner_records_an_external_refund_note_as_one_audit_row_and_nothing_else(env):
    client, db_path = env
    bill = other_bill(client)
    before = snapshot(db_path)
    response = post_note(client, bill)
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["bill_id"] == bill["id"] and document["amount"] == UNIT and document["invoice_no"] == bill["invoice_no"]
    assert document["reason"] == "Refunded by cheque at the counter" and document["reference"] == "CHQ-0001 returned"
    after = snapshot(db_path)
    new_audit = [row for row in after["audit_log"] if row not in before["audit_log"]]
    assert len(new_audit) == 1
    assert new_audit[0][3] == "external_refund_note"
    for table in TABLES:
        if table not in ("audit_log", "idempotency_keys"):
            assert after[table] == before[table], table      # no return, journal, stock, payment or sequence change
    assert len(after["idempotency_keys"]) == len(before["idempotency_keys"]) + 1


def test_manager_may_record_the_note(env):
    client, _ = env
    assert post_note(client, other_bill(client), user_id=4).status_code == 201


@pytest.mark.parametrize("user_id", (2, 3))
def test_cashier_and_viewer_may_not_record_the_note(env, user_id):
    client, db_path = env
    bill = other_bill(client)
    before = snapshot(db_path)
    assert post_note(client, bill, user_id=user_id).status_code == 403
    assert snapshot(db_path) == before


def test_note_replay_returns_the_same_document_once(env):
    client, db_path = env
    bill = other_bill(client)
    first = post_note(client, bill, key="d14-note-key")
    second = post_note(client, bill, key="d14-note-key")
    assert first.status_code == 201 and second.status_code == 200
    assert second.headers.get("Idempotent-Replay") == "true" and second.json() == first.json()
    assert len([r for r in q(db_path, "SELECT action FROM audit_log") if r[0] == "external_refund_note"]) == 1


def test_same_key_with_a_different_note_is_refused(env):
    client, _ = env
    bill = other_bill(client)
    assert post_note(client, bill, key="d14-key-2").status_code == 201
    assert post_note(client, bill, key="d14-key-2", amount=1000).status_code == 409


def test_note_needs_an_idempotency_key(env):
    client, db_path = env
    bill = other_bill(client)
    before = snapshot(db_path)
    response = client.post("/api/returns/external-refund-note", json=note_body(bill_id=bill["id"]))
    assert response.status_code == 422
    assert snapshot(db_path) == before


@pytest.mark.parametrize("changes", (
    {"reason": ""}, {"reason": "   "}, {"reference": ""}, {"reference": "   "}, {"reason": "x" * 201},
    {"reference": "x" * 101}, {"amount": 0}, {"amount": -5}, {"amount": UNIT + 1}, {"amount": 10.5}, {"amount": "100"},
))
def test_note_with_missing_or_invalid_fields_is_rejected_with_no_writes(env, changes):
    client, db_path = env
    bill = other_bill(client)
    before = snapshot(db_path)
    assert post_note(client, bill, **changes).status_code in (400, 422)
    assert snapshot(db_path) == before


def test_notes_for_one_bill_cannot_add_up_to_more_than_its_net_total(env):
    client, db_path = env
    bill = other_bill(client)
    assert post_note(client, bill, amount=15000).status_code == 201
    before = snapshot(db_path)
    assert post_note(client, bill, amount=7001).status_code == 422
    assert snapshot(db_path) == before
    assert post_note(client, bill, amount=7000).status_code == 201


def seed_posted_return(db_path, bill, refund_amount):
    """A return already posted on the bill (for example from before D14), made directly so the test does not depend on
    which refund modes the app currently allows for Other bills."""
    taxable = refund_amount * 20952 // 22000
    cgst = (refund_amount - taxable) // 2
    sgst = refund_amount - taxable - cgst
    con = sqlite3.connect(db_path)
    try:
        return_id = con.execute(
            "INSERT INTO sales_returns(return_no,return_at,bill_id,refund_mode,refund_amount,taxable,cgst,sgst,cashier_id,status) "
            "VALUES ('SR-LEGACY-1','2026-11-02 10:00:00',?,'cash',?,?,?,?,2,'open')",
            (bill["id"], refund_amount, taxable, cgst, sgst)).lastrowid
        con.execute(
            "INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable,cgst,sgst) VALUES (?,?,3,?,?,?,?)",
            (return_id, bill["lines"][0]["id"], max(1, refund_amount * 1000 // UNIT), taxable, cgst, sgst))
        con.execute("UPDATE sales_returns SET status='posted' WHERE return_no='SR-LEGACY-1'")
        con.commit()
    finally:
        con.close()


def test_note_cannot_exceed_what_is_left_after_returns_already_made_in_the_app(env):
    client, db_path = env
    bill = other_bill(client)
    seed_posted_return(db_path, bill, 12000)
    before = snapshot(db_path)
    assert post_note(client, bill, amount=10001).status_code == 422
    assert snapshot(db_path) == before
    assert post_note(client, bill, amount=10000).status_code == 201


def test_note_is_refused_on_a_bill_that_is_already_fully_returned(env):
    client, db_path = env
    bill = other_bill(client)
    seed_posted_return(db_path, bill, UNIT)
    before = snapshot(db_path)
    assert post_note(client, bill, amount=1).status_code == 422
    assert snapshot(db_path) == before


def test_note_cap_is_what_was_paid_not_the_net_total_when_part_of_the_bill_is_on_credit(env):
    client, db_path = env
    bill = sale(client, [{"mode": "other", "amount": 10000, "ref": "CHQ-0003"}, {"mode": "credit", "amount": UNIT - 10000}],
                units=1, customer_id=1)
    assert bill["credit_due"] == UNIT - 10000
    assert post_note(client, bill, amount=UNIT).status_code == 422
    assert post_note(client, bill, amount=10001).status_code == 422
    assert post_note(client, bill, amount=10000).status_code == 201


def test_note_with_an_unknown_field_is_rejected_with_no_writes(env):
    client, db_path = env
    bill = other_bill(client)
    before = snapshot(db_path)
    assert post_note(client, bill, status="CLEARED").status_code == 422
    assert snapshot(db_path) == before


def test_audit_row_holds_the_recorded_user_bill_amount_reason_and_reference(env):
    import json

    client, db_path = env
    bill = other_bill(client)
    assert post_note(client, bill, user_id=4, amount=5000, reason="Cheque handed back", reference="CHQ-9").status_code == 201
    rows = q(db_path, "SELECT user_id, reference, amount, details FROM audit_log WHERE action = 'external_refund_note'")
    assert len(rows) == 1
    user_id, reference, amount, details = rows[0]
    assert (user_id, reference, amount) == (4, bill["invoice_no"], 5000)
    details = json.loads(details)
    assert details["bill_id"] == bill["id"] and details["amount"] == 5000
    assert details["reason"] == "Cheque handed back" and details["reference"] == "CHQ-9" and details["recorded_by"] == 4


def test_note_is_only_for_bills_that_have_an_other_payment(env):
    client, db_path = env
    pure = sale(client, [{"mode": "cash", "amount": UNIT}])
    before = snapshot(db_path)
    assert post_note(client, pure).status_code == 409
    assert snapshot(db_path) == before


def test_note_for_an_unknown_bill_is_404(env):
    client, _ = env
    response = client.post("/api/returns/external-refund-note", json=note_body(bill_id=99999),
                           headers={"Idempotency-Key": "d14-unknown"})
    assert response.status_code == 404


# ---------- guard rails: no schema change, rules version untouched ----------

def test_no_schema_or_rules_version_change(env):
    from app.services import gst_supply

    assert gst_supply.RULES_VERSION == 1
    digest = hashlib.sha256((ROOT / "schema.sql").read_bytes()).hexdigest()
    assert digest == "626d7bd4ef94d27a2291d89b37a1c6ee7b1a4b855d536d3ed7f1c0104655d96e"
