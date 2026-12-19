"""Customer credit from credit-adjust sales returns: how much a return leaves unused, and how it settles later bills.

Every test uses a throwaway database built from schema.sql and posts documents through the real API. The fixture
buys stock through a real purchase. Bills are credit bills (credit_due = net total) or cash bills.
"""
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
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp) VALUES (3,'TEA','Tea Gold','Pack',22000,18900,500);
"""
UNIT = 22000          # 1 pack of Tea Gold at 5% inclusive = Rs 220.00


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "return-credit.db"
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
            buy(client, 20000)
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
    """Rows that a refused return must not touch."""
    tables = ("sales_returns", "sales_return_lines", "stock_movements", "journal_entries", "journal_lines",
              "sales_return_allocations", "document_sequences", "idempotency_keys", "audit_log")
    return {table: q(db_path, f"SELECT * FROM {table} ORDER BY 1") for table in tables}


def buy(client, qty_milli):
    body = {"supplier_id": 1, "bill_no": "T1", "bill_date": "2026-11-01", "supply_type": "intra",
            "payment_mode": "cash", "lines": [{"item_id": 3, "qty_milli": qty_milli, "unit_cost": 18900}]}
    pid = client.post("/api/purchases", json=body).json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
    assert client.post(f"/api/purchases/{pid}/post", json={"user_id": 1}).status_code == 200


def bill(client, units, mode="credit", customer_id=1, key=None):
    body = {"cashier_id": 2, "customer_id": customer_id, "lines": [{"item_id": 3, "qty_milli": units * 1000}],
            "payments": [{"mode": mode, "amount": units * UNIT}]}
    response = client.post("/api/bills", json=body, headers={"Idempotency-Key": key or f"credit-bill-{uuid4()}"})
    assert response.status_code == 201, response.text
    return body, response.json()


def receipt(client, amount, allocations=None, mode="upi"):
    response = client.post("/api/customer-receipts", json={
        "customer_id": 1, "amount": amount, "mode": mode, "cashier_id": 2, "allocations": allocations or [],
    }, headers={"Idempotency-Key": f"credit-receipt-{uuid4()}"})
    assert response.status_code == 201, response.text
    return response.json()


def ret(client, bill_document, units, mode="credit_adjust"):
    line = bill_document["lines"][0]
    response = client.post("/api/returns", json={
        "bill_id": bill_document["id"], "cashier_id": 2, "refund_mode": mode, "approved_by": 4,
        "lines": [{"bill_line_id": line["id"], "qty_milli": units * 1000}],
    }, headers={"Idempotency-Key": f"credit-return-{uuid4()}"})
    assert response.status_code == 201, response.text
    return response.json()


def void(client, bill_document, mode="credit_adjust"):
    response = client.post(f"/api/bills/{bill_document['id']}/void", json={
        "voided_by": 2, "refund_mode": mode, "approved_by": 4, "reason": "Customer cancelled",
    }, headers={"Idempotency-Key": f"credit-void-{uuid4()}"})
    assert response.status_code == 201, response.text
    return response.json()


def credit_row(db_path, return_id):
    rows = q(db_path, "SELECT refund_amount, consumed_by_original_bill, applied_to_bills, available_credit "
                      "FROM sales_return_credit WHERE return_id=?", (return_id,))
    assert len(rows) == 1
    return dict(zip(("refund", "consumed", "applied", "available"), rows[0]))


def outstanding(db_path, bill_id):
    rows = q(db_path, "SELECT allocated, credit_adjusted, outstanding FROM bill_outstanding WHERE bill_id=?", (bill_id,))
    return dict(zip(("allocated", "credit_adjusted", "outstanding"), rows[0])) if rows else None


def balance(db_path, customer_id=1):
    return q(db_path, "SELECT balance FROM customer_balance WHERE customer_id=?", (customer_id,))[0][0]


def return_credit(db_path, customer_id=1):
    rows = q(db_path, "SELECT available_credit, applied_to_bills FROM customer_return_credit WHERE customer_id=?",
             (customer_id,))
    return dict(zip(("available", "applied"), rows[0]))


def on_account(db_path, customer_id=1):
    rows = q(db_path, "SELECT on_account FROM customer_unallocated WHERE customer_id=?", (customer_id,))
    return rows[0][0] if rows else 0


def outstanding_total(db_path, customer_id=1):
    return q(db_path, "SELECT COALESCE(SUM(outstanding),0) FROM bill_outstanding WHERE customer_id=?",
             (customer_id,))[0][0]


def assert_reconciled(client, db_path, customer_id=1):
    """The balance equals the 1200 ledger, and equals what the bills, receipt money and return credit say."""
    detail = client.get(f"/api/receivables/balances/{customer_id}").json()
    assert detail["ok"] is True and detail["difference"] == 0, detail
    statement = client.get(f"/api/receivables/balances/{customer_id}/ledger").json()
    assert statement["ok"] is True and statement["closing_balance"] == detail["balance"], statement
    opening = q(db_path, "SELECT opening_balance FROM customers WHERE id=?", (customer_id,))[0][0]
    expected = opening + outstanding_total(db_path, customer_id) - on_account(db_path, customer_id) \
        - return_credit(db_path, customer_id)["available"]
    assert balance(db_path, customer_id) == expected
    return detail


def assert_books_ok(client, db_path):
    recon = client.get("/api/stock/reconciliation").json()
    assert recon["difference"] == 0 and recon["unbalanced_entries"] == [] and recon["ok"] is True, recon
    assert q(db_path, "SELECT COUNT(*) FROM unbalanced_entries") == [(0,)]


def assert_step(client, db_path, *, balance, outstanding, on_account, credit, applied):
    """Reconcile APIs, stock books, every return-credit identity and every bill after one API step."""
    detail = assert_reconciled(client, db_path)
    assert_books_ok(client, db_path)
    for return_id, refund, consumed, used, available in q(
            db_path, "SELECT return_id, refund_amount, consumed_by_original_bill, applied_to_bills, available_credit "
                     "FROM sales_return_credit ORDER BY return_id"):
        assert min(consumed, used, available) >= 0, (return_id, refund, consumed, used, available)
        assert consumed + used + available == refund, \
            f"return {return_id}: refund {refund} paise, consumed {consumed}, applied {used}, available {available}"
    for bill_id, due, allocated, adjusted, owed in q(
            db_path, "SELECT bill_id, credit_due, allocated, credit_adjusted, outstanding FROM bill_outstanding"):
        assert owed >= 0 and due - allocated - adjusted == owed, (bill_id, due, allocated, adjusted, owed)
    actual = ("balance", "outstanding", "on_account", "credit", "applied")
    expected = {"balance": balance, "outstanding": outstanding, "on_account": on_account,
                "credit": credit, "applied": applied}
    got = {"balance": detail["balance"], "outstanding": outstanding_total(db_path),
           "on_account": detail["on_account"], "credit": detail["return_credit"],
           "applied": detail["return_credit_applied"]}
    for label in actual:
        assert got[label] == expected[label], f"{label}: expected {expected[label]} paise, got {got[label]} paise"


# ---------- how much of a return is reusable ----------
def test_return_against_a_fully_paid_bill_leaves_all_of_it_as_credit(env):
    client, db = env
    _body, invoice = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": invoice["id"], "amount": 3 * UNIT}])
    assert outstanding(db, invoice["id"])["outstanding"] == 0

    returned = ret(client, invoice, 1)
    row = credit_row(db, returned["id"])
    assert row["consumed"] == 0 and row["applied"] == 0 and row["available"] == returned["refund_amount"]
    # The paid bill is never pushed into a negative outstanding: the excess is customer credit instead.
    assert outstanding(db, invoice["id"])["outstanding"] == 0
    detail = assert_reconciled(client, db)
    assert detail["balance"] == -returned["refund_amount"] and detail["return_credit"] == returned["refund_amount"]
    assert_books_ok(client, db)


def test_return_against_a_partly_unpaid_bill_absorbs_only_what_it_owed(env):
    client, db = env
    _body, invoice = bill(client, 3)
    receipt(client, 20000, [{"bill_id": invoice["id"], "amount": 20000}])

    returned = ret(client, invoice, 3)
    row = credit_row(db, returned["id"])
    assert row["consumed"] == 3 * UNIT - 20000          # the bill only owed Rs 460.00 after the receipt
    assert row["available"] == 20000                     # the receipt-paid part comes back as store credit
    assert outstanding(db, invoice["id"])["outstanding"] == 0
    assert balance(db) == -20000 and return_credit(db)["available"] == 20000
    assert_reconciled(client, db)
    assert_books_ok(client, db)


def test_credit_remaining_after_the_original_bill_is_settled_is_reusable(env):
    client, db = env
    _body, invoice = bill(client, 3)
    first = ret(client, invoice, 1)                      # while the bill is still unpaid: this credit is used up first
    assert credit_row(db, first["id"])["available"] == 0
    unpaid = outstanding(db, invoice["id"])["outstanding"]
    assert unpaid == 3 * UNIT - first["refund_amount"]
    receipt(client, unpaid, [{"bill_id": invoice["id"], "amount": unpaid}])
    assert outstanding(db, invoice["id"])["outstanding"] == 0

    second = ret(client, invoice, 1)                     # the bill is settled now, so this one is all credit
    row = credit_row(db, second["id"])
    assert row["consumed"] == 0 and row["available"] == second["refund_amount"]
    # the first return is absorbed by its bill; only the second one remains as customer credit
    assert balance(db) == -second["refund_amount"]
    assert return_credit(db)["available"] == second["refund_amount"]
    assert_reconciled(client, db)
    assert_books_ok(client, db)


# ---------- applying credit to later bills ----------
def test_multiple_credits_apply_oldest_first_and_never_exceed_the_bill(env):
    client, db = env
    receipt(client, 3 * UNIT)                            # money on account, applied when the bill posts
    _b1, older_bill = bill(client, 3)
    assert outstanding(db, older_bill["id"])["outstanding"] == 0
    older = ret(client, older_bill, 2)                   # fully paid bill: the whole refund is store credit
    receipt(client, 3 * UNIT)
    _b2, newer_bill = bill(client, 3)
    newer = ret(client, newer_bill, 1)
    assert credit_row(db, older["id"])["available"] == older["refund_amount"]
    assert credit_row(db, newer["id"])["available"] == newer["refund_amount"]

    entries_before = q(db, "SELECT COALESCE(MAX(id),0) FROM journal_entries")[0][0]
    _b3, target = bill(client, 2)                        # Rs 440.00 due, no receipt money left on account
    applications = q(db, "SELECT return_id, amount, applied_by, applied_at FROM sales_return_allocations "
                         "WHERE bill_id=? ORDER BY id", (target["id"],))
    assert [row[0] for row in applications] == [older["id"], newer["id"]]      # oldest return first
    assert applications[0][1] == older["refund_amount"]
    assert applications[1][1] == 2 * UNIT - older["refund_amount"]             # capped by what the bill still owed
    assert all(row[2] == 2 and row[3] for row in applications)
    assert credit_row(db, older["id"])["available"] == 0
    assert credit_row(db, newer["id"])["available"] == newer["refund_amount"] - applications[1][1]
    assert outstanding(db, target["id"])["outstanding"] == 0
    assert outstanding(db, target["id"])["credit_adjusted"] == 2 * UNIT

    # No journal entry is written for using the credit: only the new sale's own entry exists.
    new_entries = q(db, "SELECT id, source_type FROM journal_entries WHERE id > ? ORDER BY id", (entries_before,))
    assert new_entries == [(entries_before + 1, "sale")]
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='sales_return_credit_applied'") == [(2,)]
    assert_reconciled(client, db)
    assert_books_ok(client, db)


def test_partial_then_full_application_of_one_return(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    returned = ret(client, paid, 3)

    _b2, first_target = bill(client, 2)                  # partial: the credit is larger than this bill
    assert q(db, "SELECT amount FROM sales_return_allocations WHERE bill_id=?", (first_target["id"],)) == \
        [(2 * UNIT,)]
    assert outstanding(db, first_target["id"])["outstanding"] == 0
    assert credit_row(db, returned["id"])["available"] == returned["refund_amount"] - 2 * UNIT

    _b3, second_target = bill(client, 1)                 # full: the rest settles this bill
    assert q(db, "SELECT amount FROM sales_return_allocations WHERE bill_id=?", (second_target["id"],)) == \
        [(returned["refund_amount"] - 2 * UNIT,)]
    assert credit_row(db, returned["id"])["available"] == 0
    assert assert_reconciled(client, db)["return_credit"] == 0
    assert_books_ok(client, db)


def test_receipt_money_is_applied_before_return_credit(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    returned = ret(client, paid, 1)
    on_account_receipt = receipt(client, 10000)
    assert on_account_receipt["unallocated"] == 10000

    _b2, target = bill(client, 1)                        # Rs 220.00 due
    assert q(db, "SELECT amount FROM receipt_allocations WHERE bill_id=?", (target["id"],)) == [(10000,)]
    assert q(db, "SELECT amount FROM sales_return_allocations WHERE bill_id=?", (target["id"],)) == \
        [(UNIT - 10000,)]
    assert outstanding(db, target["id"])["outstanding"] == 0
    assert credit_row(db, returned["id"])["available"] == returned["refund_amount"] - (UNIT - 10000)
    assert q(db, "SELECT COALESCE(SUM(amount),0) FROM receipt_allocations WHERE receipt_id=?",
             (on_account_receipt["id"],)) == [(10000,)]
    assert_reconciled(client, db)
    assert_books_ok(client, db)


def test_balance_and_statement_reconcile_with_open_bills_on_account_and_credit(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    returned = ret(client, paid, 1)
    _b2, target = bill(client, 3)                        # Rs 660.00 bill, partly covered by the return credit
    assert outstanding(db, target["id"])["outstanding"] == 3 * UNIT - returned["refund_amount"]
    receipt(client, 5000)                                # received after the bill: money still on account

    # open bills less unapplied receipt money less unused return credit is the customer's net balance
    assert on_account(db) == 5000 and return_credit(db)["available"] == 0
    detail = assert_reconciled(client, db)
    assert detail["on_account"] == 5000
    assert detail["balance"] == 3 * UNIT - returned["refund_amount"] - 5000
    assert_books_ok(client, db)


# ---------- replay and void ----------
def test_bill_replay_does_not_apply_the_same_credit_twice(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    returned = ret(client, paid, 1)

    key = f"replay-credit-{uuid4()}"
    body, posted = bill(client, 3, key=key)
    amount_applied = q(db, "SELECT SUM(amount) FROM sales_return_allocations WHERE bill_id=?", (posted["id"],))[0][0]
    assert amount_applied == returned["refund_amount"]
    available_after = credit_row(db, returned["id"])["available"]

    replay = client.post("/api/bills", json=body, headers={"Idempotency-Key": key})
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json()["id"] == posted["id"]
    assert q(db, "SELECT COUNT(*) FROM sales_return_allocations WHERE bill_id=?", (posted["id"],)) == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM bill_lines WHERE bill_id=?", (posted["id"],)) == [(1,)]
    assert credit_row(db, returned["id"])["available"] == available_after
    assert_reconciled(client, db)
    assert_books_ok(client, db)


def test_voiding_a_bill_returns_its_applied_credit_to_the_customer(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    returned = ret(client, paid, 3)                      # the whole Rs 660.00 becomes store credit
    assert credit_row(db, returned["id"])["available"] == 3 * UNIT

    _b2, target = bill(client, 2)
    assert q(db, "SELECT amount FROM sales_return_allocations WHERE bill_id=?", (target["id"],)) == [(2 * UNIT,)]
    assert credit_row(db, returned["id"])["available"] == UNIT

    voided = void(client, target)
    assert voided["amount_reversed"] == 2 * UNIT
    assert q(db, "SELECT COUNT(*) FROM bill_voids WHERE bill_id=?", (target["id"],)) == [(1,)]
    # The application is released, not deleted: the voided bill no longer consumes the credit.
    assert q(db, "SELECT effective FROM sales_return_credit_application WHERE bill_id=?", (target["id"],)) == [(0,)]
    assert credit_row(db, returned["id"])["available"] == 3 * UNIT
    assert outstanding(db, target["id"])["outstanding"] == 0
    assert balance(db) == -3 * UNIT

    _b3, next_target = bill(client, 1)                   # the restored credit is usable again
    assert q(db, "SELECT amount FROM sales_return_allocations WHERE bill_id=?", (next_target["id"],)) == [(UNIT,)]
    assert credit_row(db, returned["id"])["available"] == 2 * UNIT
    assert_reconciled(client, db)
    assert_books_ok(client, db)


def test_sales_return_allocations_refuse_insert_or_replace_by_id_and_by_pair(env):
    client, db = env
    _body, target = bill(client, 2)                      # two unpaid credit bills, both can take the credit
    _body, other_target = bill(client, 2)
    _body, source_bill = bill(client, 3)
    receipt(client, 40000, [{"bill_id": source_bill["id"], "amount": 40000}])
    returned = ret(client, source_bill, 3)               # the partly paid bill leaves Rs 400.00 unused credit
    assert credit_row(db, returned["id"])["available"] == 40000

    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute("INSERT INTO sales_return_allocations(id, return_id, bill_id, amount, applied_at, applied_by) "
                    "VALUES (500, ?, ?, 10000, '2026-12-16 12:00:00', 2)", (returned["id"], target["id"]))
        con.commit()
        original = con.execute("SELECT id, return_id, bill_id, amount, applied_at, applied_by "
                               "FROM sales_return_allocations").fetchall()
        invalid = (
            ("INSERT OR REPLACE INTO sales_return_allocations"
             "(id, return_id, bill_id, amount, applied_at, applied_by) "
             "VALUES (500, ?, ?, 10000, '2026-12-16 12:01:00', 2)", (returned["id"], other_target["id"])),
            ("INSERT OR REPLACE INTO sales_return_allocations"
             "(id, return_id, bill_id, amount, applied_at, applied_by) "
             "VALUES (501, ?, ?, 10000, '2026-12-16 12:02:00', 2)", (returned["id"], target["id"])),
        )
        for sql, params in invalid:
            with pytest.raises(sqlite3.IntegrityError):
                con.execute(sql, params)
            con.rollback()
        assert con.execute("SELECT id, return_id, bill_id, amount, applied_at, applied_by "
                           "FROM sales_return_allocations").fetchall() == original
    finally:
        con.close()


def test_cash_and_upi_refunds_never_become_reusable_credit(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    assert ret(client, paid, 1, mode="cash")["refund_mode"] == "cash"
    assert ret(client, paid, 1, mode="upi")["refund_mode"] == "upi"
    assert return_credit(db)["available"] == 0
    assert q(db, "SELECT COUNT(*) FROM sales_return_credit") == [(0,)]
    _b2, target = bill(client, 1)
    assert q(db, "SELECT COUNT(*) FROM sales_return_allocations WHERE bill_id=?", (target["id"],)) == [(0,)]
    assert outstanding(db, target["id"])["outstanding"] == UNIT
    assert_reconciled(client, db)
    assert_books_ok(client, db)


@pytest.mark.parametrize("mode", ["cash", "upi", "card"])
def test_cash_upi_card_refunds_are_refused_when_return_credit_settled_the_bill(env, mode):
    client, db = env
    _body, source_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": source_bill["id"], "amount": 3 * UNIT}])
    source = ret(client, source_bill, 2)                 # Rs 439.99 store credit
    _body, target = bill(client, 3)                      # credit pays Rs 439.99, Rs 220.01 still due
    assert outstanding(db, target["id"]) == {"allocated": 0, "credit_adjusted": source["refund_amount"],
                                             "outstanding": 3 * UNIT - source["refund_amount"]}

    line = target["lines"][0]
    body = {"bill_id": target["id"], "refund_mode": mode, "approved_by": 4,
            "lines": [{"bill_line_id": line["id"], "qty_milli": 1000}]}
    for path in ("/api/returns/preview", "/api/returns"):
        before = snapshot(db)
        headers = {"Idempotency-Key": f"refused-{mode}-{uuid4()}"} if path == "/api/returns" else {}
        refusal = client.post(path, json=body, headers=headers)
        assert refusal.status_code == 409, refusal.text
        detail = refusal.json()["detail"].lower()
        assert "return credit" in detail and "credit adjustment" in detail
        assert snapshot(db) == before


def test_credit_adjust_restores_credit_and_books_balance_after_refund_refused(env):
    client, db = env
    _body, source_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": source_bill["id"], "amount": 3 * UNIT}])
    source = ret(client, source_bill, 2)                 # Rs 439.99 store credit
    _body, target = bill(client, 3)                      # credit pays Rs 439.99, Rs 220.01 still due
    receipt(client, 22001, [{"bill_id": target["id"], "amount": 22001}])
    assert_step(client, db, balance=0, outstanding=0, on_account=0, credit=0, applied=source["refund_amount"])

    refusal = client.post("/api/returns", json={
        "bill_id": target["id"], "refund_mode": "cash", "approved_by": 4,
        "lines": [{"bill_line_id": target["lines"][0]["id"], "qty_milli": 1000}],
    }, headers={"Idempotency-Key": f"refused-before-credit-adjust-{uuid4()}"})
    assert refusal.status_code == 409, refusal.text

    returned = ret(client, target, 1, mode="credit_adjust")
    assert returned["refund_amount"] == 22001
    assert credit_row(db, returned["id"]) == {"refund": 22001, "consumed": 22001, "applied": 0, "available": 0}
    assert credit_row(db, source["id"]) == {"refund": 43999, "consumed": 0, "applied": 21998, "available": 22001}
    assert outstanding(db, target["id"]) == {"allocated": 22001, "credit_adjusted": 43999, "outstanding": 0}
    assert_step(client, db, balance=-22001, outstanding=0, on_account=0, credit=22001, applied=21998)


def test_cash_refund_and_credit_adjust_still_work_when_credit_did_not_settle_the_bill(env):
    client, db = env
    _body, source_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": source_bill["id"], "amount": 3 * UNIT}])
    source = ret(client, source_bill, 1)                 # Rs 220.01 available return credit
    receipt(client, UNIT)                                # on-account money pays the next bill first
    _body, cash_target = bill(client, 1)
    assert outstanding(db, cash_target["id"]) == {"allocated": UNIT, "credit_adjusted": 0, "outstanding": 0}

    cash_returned = ret(client, cash_target, 1, mode="cash")
    assert cash_returned["refund_mode"] == "cash" and cash_returned["refund_amount"] == UNIT
    assert credit_row(db, source["id"])["available"] == source["refund_amount"]
    assert_step(client, db, balance=-source["refund_amount"], outstanding=0, on_account=0,
                credit=source["refund_amount"], applied=0)

    receipt(client, UNIT)
    _body, adjust_target = bill(client, 1)
    assert outstanding(db, adjust_target["id"]) == {"allocated": UNIT, "credit_adjusted": 0, "outstanding": 0}
    adjusted = ret(client, adjust_target, 1, mode="credit_adjust")
    assert adjusted["refund_mode"] == "credit_adjust"
    assert credit_row(db, adjusted["id"]) == {"refund": UNIT, "consumed": 0, "applied": 0, "available": UNIT}
    assert_step(client, db, balance=-(source["refund_amount"] + UNIT), outstanding=0, on_account=0,
                credit=source["refund_amount"] + UNIT, applied=0)


def test_a_receipt_allocation_cannot_settle_a_bill_twice(env):
    """Once return credit has reduced a bill, receipt money may only fill what is genuinely left."""
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    returned = ret(client, paid, 2)
    _b2, target = bill(client, 2)                        # Rs 440.00 due, Rs 439.99 covered by return credit
    assert outstanding(db, target["id"])["outstanding"] == 2 * UNIT - returned["refund_amount"]

    con = sqlite3.connect(db)
    try:
        receipt_id = con.execute(
            "INSERT INTO customer_receipts(receipt_no, received_at, customer_id, amount, mode, cashier_id) "
            "VALUES ('CR-DIRECT', '2026-12-15 12:00:00', 1, ?, 'upi', 2)", (3 * UNIT,)).lastrowid
        with pytest.raises(sqlite3.IntegrityError, match="still owed"):
            con.execute("INSERT INTO receipt_allocations(receipt_id, bill_id, amount, allocated_at, allocated_by) "
                        "VALUES (?, ?, ?, '2026-12-15 12:00:00', 2)", (receipt_id, target["id"], 3 * UNIT))
        con.execute("INSERT INTO receipt_allocations(receipt_id, bill_id, amount, allocated_at, allocated_by) "
                    "VALUES (?, ?, ?, '2026-12-15 12:00:00', 2)",
                    (receipt_id, target["id"], 2 * UNIT - returned["refund_amount"]))
    finally:
        con.rollback()
        con.close()


def test_credit_adjust_return_on_a_bill_that_used_credit_gives_it_back(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    source = ret(client, paid, 3)                        # the whole Rs 660.00 becomes store credit
    _b2, target = bill(client, 3)                        # settled entirely by that credit
    assert credit_row(db, source["id"])["available"] == 0

    returned = ret(client, target, 1, mode="credit_adjust")
    # The bill no longer needs that part of the credit, so it goes back to the source return.
    assert credit_row(db, source["id"])["available"] == returned["refund_amount"]
    assert q(db, "SELECT effective FROM sales_return_credit_application WHERE bill_id=? AND return_id=?",
             (target["id"], source["id"])) == [(3 * UNIT - returned["refund_amount"],)]
    assert outstanding(db, target["id"])["outstanding"] == 0
    assert balance(db) == -returned["refund_amount"]
    assert_reconciled(client, db)
    assert_books_ok(client, db)


def test_a_cash_void_is_refused_when_return_credit_settled_the_bill(env):
    client, db = env
    _body, paid = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": paid["id"], "amount": 3 * UNIT}])
    ret(client, paid, 3)
    _b2, target = bill(client, 2)

    refusal = client.post(f"/api/bills/{target['id']}/void", json={
        "voided_by": 2, "refund_mode": "cash", "approved_by": 4, "reason": "Customer cancelled",
    }, headers={"Idempotency-Key": f"credit-void-cash-{uuid4()}"})
    assert refusal.status_code == 409, refusal.text
    assert "credit adjustment" in refusal.json()["detail"]
    assert q(db, "SELECT COUNT(*) FROM bill_voids WHERE bill_id=?", (target["id"],)) == [(0,)]

    void(client, target, mode="credit_adjust")          # the safe path restores the credit
    assert credit_row(db, 1)["available"] == 3 * UNIT
    assert_reconciled(client, db)
    assert_books_ok(client, db)

# ---------- holdout scenarios: void, partial return, receipts, several returns ----------
def test_voiding_a_bill_partly_settled_by_return_credit_and_a_receipt_restores_all_credit(env):
    client, db = env

    _b, source_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": source_bill["id"], "amount": 3 * UNIT}])
    source = ret(client, source_bill, 2)                # Rs 439.99 becomes store credit
    assert source["refund_amount"] == 43999
    assert_step(client, db, balance=-43999, outstanding=0, on_account=0, credit=43999, applied=0)

    _b, target = bill(client, 3)                        # Rs 660.00: credit pays Rs 439.99, Rs 220.01 owed
    assert outstanding(db, target["id"]) == {"allocated": 0, "credit_adjusted": 43999, "outstanding": 22001}
    assert credit_row(db, source["id"]) == {"refund": 43999, "consumed": 0, "applied": 43999, "available": 0}
    assert_step(client, db, balance=22001, outstanding=22001, on_account=0, credit=0, applied=43999)

    receipt(client, 22001, [{"bill_id": target["id"], "amount": 22001}])
    assert outstanding(db, target["id"]) == {"allocated": 22001, "credit_adjusted": 43999, "outstanding": 0}
    assert_step(client, db, balance=0, outstanding=0, on_account=0, credit=0, applied=43999)

    voided = void(client, target)
    assert voided["amount_reversed"] == 3 * UNIT
    assert q(db, "SELECT a.amount, v.effective FROM sales_return_allocations a "
                 "JOIN sales_return_credit_application v ON v.id=a.id WHERE a.bill_id=? AND a.return_id=?",
             (target["id"], source["id"])) == [(43999, 0)]
    restored = credit_row(db, source["id"])
    assert restored == {"refund": 43999, "consumed": 0, "applied": 0, "available": 43999}
    void_return = credit_row(db, voided["return"]["id"])
    assert void_return == {"refund": 66000, "consumed": 43999, "applied": 0, "available": 22001}
    assert outstanding(db, target["id"]) == {"allocated": 22001, "credit_adjusted": 43999, "outstanding": 0}
    assert_step(client, db, balance=-66000, outstanding=0, on_account=0, credit=66000, applied=0)

    _b, next_bill = bill(client, 2)                     # Rs 440.00 uses oldest credit first and spills 1 paise
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (next_bill["id"],)) == [(source["id"], 43999), (voided["return"]["id"], 1)]
    assert credit_row(db, source["id"])["available"] == 0
    assert credit_row(db, voided["return"]["id"])["available"] == 22000
    assert outstanding(db, next_bill["id"])["outstanding"] == 0
    assert_step(client, db, balance=-22000, outstanding=0, on_account=0, credit=22000, applied=44000)


def test_partly_returning_a_bill_settled_by_return_credit_and_a_receipt_releases_credit(env):
    client, db = env

    _b, source_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": source_bill["id"], "amount": 3 * UNIT}])
    source = ret(client, source_bill, 2)                # Rs 439.99 credit
    _b, target = bill(client, 3)                        # uses Rs 439.99, owes Rs 220.01
    assert_step(client, db, balance=22001, outstanding=22001, on_account=0, credit=0, applied=43999)

    receipt(client, 22001, [{"bill_id": target["id"], "amount": 22001}])
    assert_step(client, db, balance=0, outstanding=0, on_account=0, credit=0, applied=43999)

    first = ret(client, target, 1, mode="credit_adjust")
    assert first["refund_amount"] == 22001
    assert credit_row(db, first["id"]) == {"refund": 22001, "consumed": 22001, "applied": 0, "available": 0}
    assert credit_row(db, source["id"]) == {"refund": 43999, "consumed": 0, "applied": 21998, "available": 22001}
    assert outstanding(db, target["id"]) == {"allocated": 22001, "credit_adjusted": 43999, "outstanding": 0}
    assert_step(client, db, balance=-22001, outstanding=0, on_account=0, credit=22001, applied=21998)

    second = ret(client, target, 2, mode="credit_adjust")
    assert second["refund_amount"] == 43999
    assert credit_row(db, second["id"]) == {"refund": 43999, "consumed": 21998, "applied": 0, "available": 22001}
    assert credit_row(db, source["id"]) == {"refund": 43999, "consumed": 0, "applied": 0, "available": 43999}
    assert outstanding(db, target["id"]) == {"allocated": 22001, "credit_adjusted": 43999, "outstanding": 0}
    assert_step(client, db, balance=-66000, outstanding=0, on_account=0, credit=66000, applied=0)

    _b, next_bill = bill(client, 2)
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (next_bill["id"],)) == [(source["id"], 43999), (second["id"], 1)]
    assert credit_row(db, source["id"])["available"] == 0
    assert credit_row(db, second["id"])["available"] == 22000
    assert_step(client, db, balance=-22000, outstanding=0, on_account=0, credit=22000, applied=44000)


def test_void_and_partial_return_after_an_on_account_receipt_keep_receipt_money_on_account(env):
    client, db = env

    _b, source_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": source_bill["id"], "amount": 3 * UNIT}])
    source = ret(client, source_bill, 3)                # Rs 660.00 credit
    assert_step(client, db, balance=-66000, outstanding=0, on_account=0, credit=66000, applied=0)

    on_account_receipt = receipt(client, 20000)         # taken after the credit, before the target bill posts
    assert on_account_receipt["unallocated"] == 20000
    assert_step(client, db, balance=-86000, outstanding=0, on_account=20000, credit=66000, applied=0)

    _b, target = bill(client, 3)                        # receipt money pays Rs 200.00 first, credit pays Rs 460.00
    assert outstanding(db, target["id"]) == {"allocated": 20000, "credit_adjusted": 46000, "outstanding": 0}
    assert credit_row(db, source["id"]) == {"refund": 66000, "consumed": 0, "applied": 46000, "available": 20000}
    assert_step(client, db, balance=-20000, outstanding=0, on_account=0, credit=20000, applied=46000)

    later_receipt = receipt(client, 5000)               # money on account recorded after the credit bill posted
    assert later_receipt["unallocated"] == 5000
    assert_step(client, db, balance=-25000, outstanding=0, on_account=5000, credit=20000, applied=46000)

    returned = ret(client, target, 1, mode="credit_adjust")
    assert returned["refund_amount"] == 22001
    assert credit_row(db, returned["id"]) == {"refund": 22001, "consumed": 22001, "applied": 0, "available": 0}
    assert credit_row(db, source["id"]) == {"refund": 66000, "consumed": 0, "applied": 23999, "available": 42001}
    assert outstanding(db, target["id"]) == {"allocated": 20000, "credit_adjusted": 46000, "outstanding": 0}
    assert_step(client, db, balance=-47001, outstanding=0, on_account=5000, credit=42001, applied=23999)

    voided = void(client, target)
    assert voided["amount_reversed"] == 43999
    assert credit_row(db, source["id"]) == {"refund": 66000, "consumed": 0, "applied": 0, "available": 66000}
    assert credit_row(db, voided["return"]["id"]) == {"refund": 43999, "consumed": 23999, "applied": 0, "available": 20000}
    assert outstanding(db, target["id"]) == {"allocated": 20000, "credit_adjusted": 46000, "outstanding": 0}
    assert_step(client, db, balance=-91000, outstanding=0, on_account=5000, credit=86000, applied=0)

    _b, next_bill = bill(client, 2)                     # Rs 500.00 receipt on account pays first, credit pays Rs 390.00
    assert q(db, "SELECT amount FROM receipt_allocations WHERE receipt_id=? AND bill_id=?",
             (later_receipt["id"], next_bill["id"])) == [(5000,)]
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (next_bill["id"],)) == [(source["id"], 39000)]
    assert credit_row(db, source["id"])["available"] == 27000
    assert credit_row(db, voided["return"]["id"])["available"] == 20000
    assert_step(client, db, balance=-47000, outstanding=0, on_account=0, credit=47000, applied=39000)


def test_several_returns_fund_several_bills_and_release_exactly_on_return_and_void(env):
    client, db = env

    _b, bill_a = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": bill_a["id"], "amount": 3 * UNIT}])
    _b, bill_b = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": bill_b["id"], "amount": 3 * UNIT}])
    assert_step(client, db, balance=0, outstanding=0, on_account=0, credit=0, applied=0)

    older = ret(client, bill_a, 2)                      # Rs 439.99 credit
    newer = ret(client, bill_b, 1)                      # Rs 220.01 credit
    assert (older["refund_amount"], newer["refund_amount"]) == (43999, 22001)
    assert_step(client, db, balance=-66000, outstanding=0, on_account=0, credit=66000, applied=0)

    _b, bill_c = bill(client, 2)                        # Rs 440.00: oldest credit Rs 439.99 + 1 paise from newer
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (bill_c["id"],)) == [(older["id"], 43999), (newer["id"], 1)]
    assert credit_row(db, older["id"])["available"] == 0
    assert credit_row(db, newer["id"])["available"] == 22000
    assert outstanding(db, bill_c["id"]) == {"allocated": 0, "credit_adjusted": 44000, "outstanding": 0}
    assert_step(client, db, balance=-22000, outstanding=0, on_account=0, credit=22000, applied=44000)

    _b, bill_d = bill(client, 3)                        # Rs 660.00: uses the rest of newer (Rs 220.00), owes Rs 440.00
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (bill_d["id"],)) == [(newer["id"], 22000)]
    assert credit_row(db, newer["id"])["available"] == 0
    assert outstanding(db, bill_d["id"]) == {"allocated": 0, "credit_adjusted": 22000, "outstanding": 44000}
    assert_step(client, db, balance=44000, outstanding=44000, on_account=0, credit=0, applied=66000)

    receipt(client, 44000, [{"bill_id": bill_d["id"], "amount": 44000}])
    assert outstanding(db, bill_d["id"]) == {"allocated": 44000, "credit_adjusted": 22000, "outstanding": 0}
    assert_step(client, db, balance=0, outstanding=0, on_account=0, credit=0, applied=66000)

    returned_d = ret(client, bill_d, 1, mode="credit_adjust")
    assert returned_d["refund_amount"] == 22001
    assert credit_row(db, returned_d["id"]) == {"refund": 22001, "consumed": 22000, "applied": 0, "available": 1}
    assert credit_row(db, older["id"]) == {"refund": 43999, "consumed": 0, "applied": 43999, "available": 0}
    assert credit_row(db, newer["id"]) == {"refund": 22001, "consumed": 0, "applied": 1, "available": 22000}
    assert outstanding(db, bill_d["id"]) == {"allocated": 44000, "credit_adjusted": 22000, "outstanding": 0}
    assert_step(client, db, balance=-22001, outstanding=0, on_account=0, credit=22001, applied=44000)

    voided_c = void(client, bill_c)
    assert voided_c["amount_reversed"] == 44000
    assert credit_row(db, older["id"]) == {"refund": 43999, "consumed": 0, "applied": 0, "available": 43999}
    assert credit_row(db, newer["id"]) == {"refund": 22001, "consumed": 0, "applied": 0, "available": 22001}
    assert credit_row(db, returned_d["id"]) == {"refund": 22001, "consumed": 22000, "applied": 0, "available": 1}
    assert outstanding(db, bill_c["id"]) == {"allocated": 0, "credit_adjusted": 44000, "outstanding": 0}
    assert_step(client, db, balance=-66001, outstanding=0, on_account=0, credit=66001, applied=0)

    _b, bill_f = bill(client, 3)                        # Rs 660.00 uses restored older + newer exactly, leaving 1 paise
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (bill_f["id"],)) == [(older["id"], 43999), (newer["id"], 22001)]
    assert credit_row(db, older["id"])["available"] == 0
    assert credit_row(db, newer["id"])["available"] == 0
    assert credit_row(db, returned_d["id"])["available"] == 1
    assert_step(client, db, balance=-1, outstanding=0, on_account=0, credit=1, applied=66000)

    _b, bill_g = bill(client, 1)                        # Rs 220.00 takes the remaining 1 paise, owes Rs 219.99
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (bill_g["id"],)) == [(returned_d["id"], 1)]
    assert credit_row(db, returned_d["id"])["available"] == 0
    assert outstanding(db, bill_g["id"]) == {"allocated": 0, "credit_adjusted": 1, "outstanding": 21999}
    assert_step(client, db, balance=21999, outstanding=21999, on_account=0, credit=0, applied=66001)


def test_two_source_returns_funding_a_bill_then_partial_return_match_exactly(env):
    client, db = env

    _b, first_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": first_bill["id"], "amount": 3 * UNIT}])
    _b, second_bill = bill(client, 3)
    receipt(client, 3 * UNIT, [{"bill_id": second_bill["id"], "amount": 3 * UNIT}])

    first = ret(client, first_bill, 1)
    second = ret(client, second_bill, 1)
    assert (first["refund_amount"], second["refund_amount"]) == (22001, 22001)
    assert credit_row(db, first["id"]) == {"refund": 22001, "consumed": 0, "applied": 0, "available": 22001}
    assert credit_row(db, second["id"]) == {"refund": 22001, "consumed": 0, "applied": 0, "available": 22001}

    _b, new_bill = bill(client, 3)
    assert q(db, "SELECT return_id, amount FROM sales_return_allocations WHERE bill_id=? ORDER BY id",
             (new_bill["id"],)) == [(first["id"], 22001), (second["id"], 22001)]
    assert outstanding(db, new_bill["id"]) == {"allocated": 0, "credit_adjusted": 44002, "outstanding": 21998}

    returned = ret(client, new_bill, 1, mode="credit_adjust")
    assert returned["refund_amount"] == 22001
    assert q(db, "SELECT COALESCE(SUM(a.effective), 0) FROM sales_return_credit_application a "
                 "WHERE a.bill_id=? AND a.return_id IN (?, ?)",
             (new_bill["id"], first["id"], second["id"]))[0][0] == 43999
    assert outstanding(db, new_bill["id"]) == {"allocated": 0, "credit_adjusted": 3 * UNIT, "outstanding": 0}
    assert_reconciled(client, db)
    assert_books_ok(client, db)
