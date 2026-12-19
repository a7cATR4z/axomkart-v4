"""Module 6: sales returns and voids. Every test uses a throwaway database built from schema.sql."""
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, BrokenBarrierError
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.sales_math import return_line_amounts  # noqa: E402

SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Viewer','viewer'),(4,'Manager','manager');
INSERT INTO users(id,name,role,active) VALUES (5,'Gone','cashier',0);
INSERT INTO customers(id,code,name) VALUES (1,'C001','Regular customer');
INSERT INTO customers(id,code,name,active) VALUES (2,'C002','Old customer',0);
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (1,'DAL','Toor Dal loose','kg',14000,0,1);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (2,'RICE','Rice loose','kg',6000,0,1);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (3,'TEA','Tea Gold','Pack',22000,500);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (4,'BISC','Biscuit','Pack',3000,1800);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,base_item_id,base_units_milli) VALUES (5,'DAL500','Dal 500g pack','Pack',7000,0,1,500);
INSERT INTO items(id,sku,name,unit,sell_price,active) VALUES (6,'OLD','Old item','Pack',100,0);
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp) VALUES (7,'NOCOST','No stock item','Pack',6000,4000,0);
"""


# ---------- fixtures (the only part that needs FastAPI) ----------
@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from fastapi.testclient import TestClient

    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "test.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(SEED)
    con.commit()
    con.close()
    test_engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with test_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    test_engine.dispose()


@pytest.fixture()
def client(env):
    return env[0]


# ---------- helpers ----------
def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def buy(client, item_id, qty_milli, unit_cost, bill_no, **line_extra):
    """Put stock in through a real purchase, so the stock value and the Inventory ledger move together."""
    body = {"supplier_id": 1, "bill_no": bill_no, "bill_date": "2026-11-01", "supply_type": "intra",
            "payment_mode": "cash", "lines": [{"item_id": item_id, "qty_milli": qty_milli, "unit_cost": unit_cost, **line_extra}]}
    pid = client.post("/api/purchases", json=body).json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
    assert client.post(f"/api/purchases/{pid}/post", json={"user_id": 1}).status_code == 200


def sale(client, lines, payments, **over):
    body = {"cashier_id": 2, "lines": lines, "payments": payments}
    body.update(over)
    return client.post("/api/bills", json=body, headers={"Idempotency-Key": f"m6-sale-{uuid4()}"})


def journal(db_path, bill_id):
    rows = q(db_path, "SELECT a.code, SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                      "JOIN accounts a ON a.id=l.account_id WHERE e.source_type='sale' AND e.source_ref=? GROUP BY a.code",
             (str(bill_id),))
    return {code: (dr, cr) for code, dr, cr in rows}


def assert_books_ok(client, db_path):
    recon = client.get("/api/stock/reconciliation").json()
    assert recon["difference"] == 0 and recon["unbalanced_entries"] == [] and recon["ok"] is True, recon


# ---------- helpers (return side) ----------
def ret(client, bill, qtys, mode="cash", approved_by=4, idempotency_key=None, **over):
    """qtys = {line_no: qty_milli}; line_no counts from 1 in bill order."""
    lines = [{"bill_line_id": bill["lines"][n - 1]["id"], "qty_milli": q_} for n, q_ in qtys.items()]
    body = {"bill_id": bill["id"], "cashier_id": 2, "refund_mode": mode, "approved_by": approved_by, "lines": lines}
    body.update(over)
    key = idempotency_key or f"m6-return-{uuid4()}"
    return client.post("/api/returns", json=body, headers={"Idempotency-Key": key})


def void(client, bill, mode="cash", idempotency_key=None, **over):
    body = {"voided_by": 2, "refund_mode": mode, "approved_by": 4, "reason": "Customer changed mind"}
    body.update(over)
    key = idempotency_key or f"m6-void-{uuid4()}"
    return client.post(f"/api/bills/{bill['id']}/void", json=body, headers={"Idempotency-Key": key})


def rjournal(db_path, return_id):
    rows = q(db_path, "SELECT a.code, SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                      "JOIN accounts a ON a.id=l.account_id WHERE e.source_type='sales_return' AND e.source_ref=? GROUP BY a.code",
             (str(return_id),))
    return {code: (dr, cr) for code, dr, cr in rows}


def tea_bill(client, qty=3000, **over):
    """3 tea (Rs 220.00 inclusive of 5%) paid in cash, on top of 10 tea bought at Rs 189.00."""
    buy(client, 3, 10000, 18900, "T1")
    return sale(client, [{"item_id": 3, "qty_milli": qty}], [{"mode": "cash", "amount": qty * 22}],
                **over).json()


# ---------- the return maths ----------
def test_return_line_amounts_partial_and_last_piece_absorbs_the_remainder():
    line = {"taxable": 62856, "cgst": 1572, "sgst": 1572, "line_total": 66000, "cogs": 56700}      # 3 tea
    none = {"qty": 0, "taxable": 0, "cgst": 0, "sgst": 0, "cogs": 0}
    one = return_line_amounts(3000, line, none, 1000)
    assert one == {"taxable": 20952, "cgst": 524, "sgst": 524, "igst": 0, "refund": 22000, "cogs": 18900}
    last = return_line_amounts(3000, line, {"qty": 2000, "taxable": 41904, "cgst": 1048, "sgst": 1048, "cogs": 37800}, 1000)
    assert last["refund"] == 22000 and last["taxable"] == 20952
    # Rs 100.00 line, 3 pieces, no GST: cumulative shares give 33.33 + 33.34 + 33.33 (A1)
    odd = {"taxable": 10000, "cgst": 0, "sgst": 0, "line_total": 10000, "cogs": 5000}
    first = return_line_amounts(3, odd, none, 1)
    second = return_line_amounts(3, odd, {"qty": 1, "taxable": first["taxable"], "cgst": 0, "sgst": 0, "cogs": first["cogs"]}, 1)
    prior2 = {"qty": 2, "taxable": first["taxable"] + second["taxable"], "cgst": 0, "sgst": 0, "cogs": first["cogs"] + second["cogs"]}
    third = return_line_amounts(3, odd, prior2, 1)
    assert (first["refund"], second["refund"], third["refund"]) == (3333, 3334, 3333)
    assert first["cogs"] + second["cogs"] + third["cogs"] == 5000


# ---------- partial return ----------
def test_partial_return_posts_refund_stock_and_journal(env):
    client, db = env
    bill = tea_bill(client)
    r = ret(client, bill, {1: 1000}, reason="Damaged")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["return_no"] == "SR-1" and body["status"] == "posted" and body["refund_amount"] == 22001
    assert (body["taxable"], body["cgst"], body["sgst"], body["cogs"]) == (20953, 524, 524, 18900)
    assert body["approved_by"] == 4 and body["reason"] == "Damaged"
    j = rjournal(db, body["id"])
    assert j["4100"][0] == 20953 and j["2100"][0] == 524 and j["2101"][0] == 524 and j["1000"][1] == 22001
    assert j["1100"][0] == 18900 and j["5000"][1] == 18900
    assert q(db, "SELECT qty_milli, value_paise FROM stock_valuation WHERE item_id=3") == [(8000, 151200)]
    assert q(db, "SELECT reason, qty_change_milli, value_change FROM stock_movements WHERE reason='sale_return'") == [("sale_return", 1000, 18900)]
    assert client.get(f"/api/returns/{body['id']}").json() == body
    assert [x["id"] for x in client.get(f"/api/returns?bill_id={bill['id']}").json()] == [body["id"]]
    assert_books_ok(client, db)


def test_returns_in_pieces_add_up_to_the_line_exactly(env):
    client, db = env
    buy(client, 3, 10000, 18900, "T1")
    # 0.01% discount makes the line Rs 659.93, which does not split evenly in three
    bill = sale(client, [{"item_id": 3, "qty_milli": 3000, "discount_bp": 1}], [{"mode": "cash", "amount": 66000}]).json()
    line = bill["lines"][0]
    assert line["line_total"] == 65993
    for _ in range(3):
        assert ret(client, bill, {1: 1000}).status_code == 201
    parts = q(db, "SELECT taxable, cgst, sgst FROM sales_return_lines")
    assert sum(sum(p) for p in parts) == 65993
    assert (sum(p[0] for p in parts), sum(p[1] for p in parts), sum(p[2] for p in parts)) == (line["taxable"], line["cgst"], line["sgst"])
    assert q(db, "SELECT SUM(cogs) FROM sales_return_lines") == [(line["cogs"],)]
    assert q(db, "SELECT qty_milli, value_paise FROM stock_valuation WHERE item_id=3") == [(10000, 189000)]
    assert_books_ok(client, db)



def test_returns_after_whole_bill_discount_reconcile_to_saved_tax_and_total(env):
    client, db = env
    buy(client, 3, 3000, 18900, "T-WHOLE-DISCOUNT-RETURN")
    body = {"lines": [{"item_id": 3, "qty_milli": 3000}], "whole_bill_discount_paise": 1001,
            "payments": [{"mode": "cash", "amount": 1}]}
    preview = client.post("/api/bills/preview", json=body)
    assert preview.status_code == 200, preview.text
    body["payments"] = [{"mode": "cash", "amount": preview.json()["net_total"]}]
    posted = sale(client, body["lines"], body["payments"], whole_bill_discount_paise=body["whole_bill_discount_paise"])
    assert posted.status_code == 201, posted.text
    line = posted.json()["lines"][0]
    assert line["discount"] == 1001
    refunds = [ret(client, posted.json(), {1: 1000}) for _ in range(3)]
    assert all(response.status_code == 201 for response in refunds)
    rows = [response.json() for response in refunds]
    assert sum(row["refund_amount"] for row in rows) == line["line_total"]
    assert sum(row["taxable"] for row in rows) == line["taxable"]
    assert sum(row["cgst"] for row in rows) == line["cgst"]
    assert sum(row["sgst"] for row in rows) == line["sgst"]
    assert_books_ok(client, db)

def test_cannot_return_more_than_was_sold_and_nothing_is_saved(env):
    client, db = env
    bill = tea_bill(client)
    assert ret(client, bill, {1: 2000}).status_code == 201
    r = ret(client, bill, {1: 2000})
    assert r.status_code == 400 and "left to return" in r.json()["detail"]
    assert q(db, "SELECT COUNT(*) FROM sales_returns") == [(1,)] and q(db, "SELECT COUNT(*) FROM sales_return_lines") == [(1,)]
    assert ret(client, bill, {1: 1000}).json()["return_no"] == "SR-2"        # the failed attempt used no number


def test_preview_matches_the_return_and_saves_nothing(env):
    client, db = env
    bill = tea_bill(client)
    body = {"bill_id": bill["id"], "cashier_id": 2, "refund_mode": "cash",
            "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]}
    p = client.post("/api/returns/preview", json=body)
    assert p.status_code == 200 and p.json()["refund_amount"] == 22001 and p.json()["cogs"] == 18900
    assert q(db, "SELECT COUNT(*) FROM sales_returns") == [(0,)]


# ---------- refund modes ----------
def test_refund_modes_and_credit_adjust(env):
    client, db = env
    bill = tea_bill(client)
    upi = ret(client, bill, {1: 1000}, mode="upi").json()
    assert rjournal(db, upi["id"])["1010"][1] == 22001
    assert ret(client, bill, {1: 1000}, mode="credit_adjust").status_code == 400       # cash bill has no customer
    buy(client, 3, 5000, 18900, "T2")
    credit_bill = sale(client, [{"item_id": 3, "qty_milli": 2000}], [{"mode": "credit", "amount": 44000}], customer_id=1).json()
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(44000,)]
    adj = ret(client, credit_bill, {1: 1000}, mode="credit_adjust")
    assert adj.status_code == 201, adj.text
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(22000,)]
    assert q(db, "SELECT party_type, party_id FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                 "JOIN accounts a ON a.id=l.account_id WHERE a.code='1200' AND e.source_type='sales_return'") == [("customer", 1)]
    assert_books_ok(client, db)


def test_credit_adjust_on_cash_paid_customer_bill_is_reported_as_customer_advance(env):
    client, db = env
    buy(client, 3, 2000, 18900, "STORE-CREDIT")
    bill = sale(client, [{"item_id": 3, "qty_milli": 2000}],
                [{"mode": "cash", "amount": 44000}], customer_id=1).json()
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(0,)]
    returned = ret(client, bill, {1: 1000}, mode="credit_adjust")
    assert returned.status_code == 201, returned.text
    balance = client.get("/api/receivables/balances/1").json()
    assert (balance["balance"], balance["ledger_balance"], balance["difference"], balance["ok"]) == (-22000, -22000, 0, True)
    assert_books_ok(client, db)


# ---------- approvals and people ----------
def test_approval_and_staff_rules(env):
    client, db = env
    bill = tea_bill(client)
    assert ret(client, bill, {1: 1000}, approved_by=None).status_code == 400          # setting require_pin_returns = Yes
    assert ret(client, bill, {1: 1000}, approved_by=2).status_code == 400             # a cashier cannot approve
    assert ret(client, bill, {1: 1000}, approved_by=99).status_code == 400
    assert ret(client, bill, {1: 1000}, cashier_id=3).status_code == 400              # viewer
    assert ret(client, bill, {1: 1000}, cashier_id=5).status_code == 401              # inactive: cannot log in
    assert q(db, "SELECT COUNT(*) FROM sales_returns") == [(0,)]
    con = sqlite3.connect(db)
    con.execute("UPDATE settings SET value='No' WHERE key='require_pin_returns'")
    con.commit()
    con.close()
    ok = ret(client, bill, {1: 1000}, approved_by=None)
    assert ok.status_code == 201 and ok.json()["approved_by"] is None


def test_bad_references_and_quantities(env):
    client, db = env
    bill = tea_bill(client)
    other = sale(client, [{"item_id": 3, "qty_milli": 1000}], [{"mode": "cash", "amount": 22000}]).json()
    assert ret(client, {**bill, "id": 999}, {1: 1000}).status_code == 404            # unknown bill
    wrong = {**bill, "lines": other["lines"]}                                         # a line of another bill
    assert ret(client, wrong, {1: 1000}).status_code == 400
    assert ret(client, bill, {1: 500}).status_code == 400                             # tea is a whole-unit item
    dup = client.post("/api/returns", json={"bill_id": bill["id"], "cashier_id": 2, "refund_mode": "cash", "approved_by": 4,
                                            "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}] * 2})
    assert dup.status_code == 422
    assert client.get("/api/returns/999").status_code == 404
    assert q(db, "SELECT COUNT(*) FROM sales_returns") == [(0,)]


# ---------- packs and batches ----------
def test_pack_return_restores_base_item_stock_at_the_saved_cost(env):
    client, db = env
    buy(client, 1, 10000, 10000, "P1")
    bill = sale(client, [{"item_id": 5, "qty_milli": 2000}], [{"mode": "cash", "amount": 14000}]).json()
    r = ret(client, bill, {1: 1000})
    assert r.status_code == 201, r.text
    assert r.json()["cogs"] == 5000 and r.json()["refund_amount"] == 7000
    assert q(db, "SELECT item_id, qty_change_milli, value_change FROM stock_movements WHERE reason='sale_return'") == [(1, 500, 5000)]
    assert q(db, "SELECT qty_milli, value_paise FROM stock_valuation WHERE item_id=1") == [(9500, 95000)]
    assert_books_ok(client, db)


def test_batch_sale_returns_to_the_same_batch(env):
    client, db = env
    buy(client, 3, 5000, 18900, "T-NEW", batch_no="NEW", expiry_date="2027-06-30")
    batch_id = q(db, "SELECT id FROM item_batches WHERE batch_no='NEW'")[0][0]
    bill = sale(client, [{"item_id": 3, "qty_milli": 2000, "batch_id": batch_id}], [{"mode": "cash", "amount": 44000}]).json()
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (batch_id,)) == [(3000,)]
    assert ret(client, bill, {1: 1000}).status_code == 201
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (batch_id,)) == [(4000,)]
    assert_books_ok(client, db)


# ---------- voids ----------
def test_void_returns_everything_and_records_the_void(env):
    client, db = env
    buy(client, 3, 10000, 18900, "T1")
    buy(client, 4, 10000, 2000, "B1")
    lines = [{"item_id": 3, "qty_milli": 2000}, {"item_id": 4, "qty_milli": 3000}]
    bill = sale(client, lines, [{"mode": "cash", "amount": 53000}]).json()        # 44000 + 9000
    stock_before = q(db, "SELECT item_id, qty_milli, value_paise FROM stock_valuation ORDER BY item_id")
    r = void(client, bill)
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["amount_reversed"] == 53000 and v["return"]["return_no"] == f"VD-{bill['invoice_no']}-1"
    assert v["return"]["refund_amount"] == 53000 and len(v["return"]["lines"]) == 2
    assert q(db, "SELECT bill_id, return_id, amount_reversed, reason FROM bill_voids") == [
        (bill["id"], v["return"]["id"], 53000, "Customer changed mind")]
    assert q(db, "SELECT item_id, qty_milli, value_paise FROM stock_valuation ORDER BY item_id") != stock_before
    assert q(db, "SELECT qty_milli, value_paise FROM stock_valuation WHERE item_id=3") == [(10000, 189000)]
    assert void(client, bill).status_code == 409                                  # already voided
    assert ret(client, bill, {1: 1000}).status_code == 400                        # nothing left to return
    assert_books_ok(client, db)


def test_void_after_a_partial_return_takes_only_what_is_left(env):
    client, db = env
    bill = tea_bill(client)
    assert ret(client, bill, {1: 1000}).status_code == 201
    v = void(client, bill).json()
    assert v["return"]["lines"][0]["qty_milli"] == 2000 and v["amount_reversed"] == 43999
    assert q(db, "SELECT SUM(refund_amount) FROM sales_returns") == [(66000,)]
    assert_books_ok(client, db)


def test_void_of_a_credit_bill_with_credit_adjust_clears_the_customer_balance(env):
    client, db = env
    buy(client, 3, 5000, 18900, "T1")
    bill = sale(client, [{"item_id": 3, "qty_milli": 1000}], [{"mode": "credit", "amount": 22000}], customer_id=1).json()
    assert void(client, bill, mode="credit_adjust").status_code == 201
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(0,)]
    assert_books_ok(client, db)


def test_void_of_a_rounded_bill_refunds_the_line_amounts_so_the_round_off_stays(env):
    client, db = env
    buy(client, 1, 10000, 10000, "P1")
    bill = sale(client, [{"item_id": 1, "qty_milli": 1104}], [{"mode": "cash", "amount": 15500}]).json()
    v = void(client, bill).json()
    assert v["amount_reversed"] == 15456                                           # lines, not the rounded Rs 155.00
    # cash kept from the sale and its void together = the round-off (Rs 0.44); the cash purchase is not counted
    assert q(db, "SELECT SUM(l.debit)-SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                 "JOIN accounts a ON a.id=l.account_id WHERE a.code='1000' AND e.source_type IN ('sale','sales_return')") == [(44,)]
    assert_books_ok(client, db)


def test_void_rules(env):
    client, db = env
    bill = tea_bill(client)
    assert void(client, bill, reason="   ").status_code == 422
    assert void(client, bill, approved_by=None).status_code == 400
    assert void(client, bill, mode="credit_adjust").status_code == 400            # no customer on this bill
    assert void(client, {**bill, "id": 999}).status_code == 404
    assert q(db, "SELECT COUNT(*) FROM bill_voids") == [(0,)] and q(db, "SELECT COUNT(*) FROM sales_returns") == [(0,)]


def test_posted_returns_and_voids_are_locked(env):
    client, db = env
    bill = tea_bill(client)
    v = void(client, bill).json()
    con = sqlite3.connect(db)
    for sql in ("UPDATE sales_returns SET refund_amount = 1", "DELETE FROM sales_returns", "UPDATE sales_return_lines SET qty_milli = 1",
                "UPDATE bill_voids SET reason = 'x'", "DELETE FROM bill_voids"):
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(sql)
    con.close()
    assert v["return"]["status"] == "posted"


def test_return_and_void_reverse_points_for_paid_bill(env):
    client, db = env
    bill = tea_bill(client, customer_id=1)
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO loyalty_ledger(customer_id, at, points, reason, ref_table, ref_id) "
        "VALUES (1, '2026-11-01 12:00:00', 6, 'earned', 'bills', ?)",
        (bill["id"],),
    )
    con.commit()
    con.close()

    partial = ret(client, bill, {1: 1000}).json()
    assert partial["loyalty_points_reversed"] == 2
    assert q(db, "SELECT points FROM loyalty_ledger WHERE reason='return_reversal' ORDER BY id") == [(-2,)]
    assert q(db, "SELECT SUM(points) FROM loyalty_ledger WHERE customer_id=1") == [(4,)]

    voided = void(client, bill).json()["return"]
    assert voided["loyalty_points_reversed"] == 4
    assert q(db, "SELECT points FROM loyalty_ledger WHERE reason='return_reversal' ORDER BY id") == [(-2,), (-4,)]
    assert q(db, "SELECT SUM(points) FROM loyalty_ledger WHERE customer_id=1") == [(0,)]


def test_concurrent_returns_use_current_rounding_remainder(env, monkeypatch):
    client, db = env
    buy(client, 1, 10000, 10000, "RACE")
    # Two units with a 1 bp discount produce an odd-paise line total. Two stale half-line
    # calculations would each round up and refund one paisa more than the saved line total.
    bill = sale(client, [{"item_id": 1, "qty_milli": 2000, "discount_bp": 1}],
                [{"mode": "cash", "amount": 28000}]).json()
    assert bill["lines"][0]["line_total"] == 27997

    from app.db.engine import build_engine
    from app.services.db import Db
    import app.services.sales_returns as returns_service

    barrier = Barrier(2)
    original_math = returns_service.return_line_amounts

    def synchronized_math(*args, **kwargs):
        try:
            barrier.wait(timeout=0.5)
        except BrokenBarrierError:
            pass
        return original_math(*args, **kwargs)

    monkeypatch.setattr(returns_service, "return_line_amounts", synchronized_math)
    engine = build_engine(f"sqlite:///{db.as_posix()}")
    from authkit import pin_for
    body = {"bill_id": bill["id"], "cashier_id": 2, "approved_by": 4, "approver_pin": pin_for(4), "refund_mode": "cash",
            "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]}

    def post_return():
        with engine.connect() as conn:
            return returns_service.create_return(Db(conn), body, f"m6-concurrent-{uuid4()}")

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _n: post_return(), range(2)))
    finally:
        engine.dispose()

    assert [document["status"] for document, _replayed in results] == ["posted", "posted"]
    assert q(db, "SELECT SUM(taxable+cgst+sgst+igst) FROM sales_return_lines") == [(27997,)]
    assert q(db, "SELECT SUM(qty_milli) FROM sales_return_lines") == [(2000,)]


def test_concurrent_same_key_posts_one_return_and_replays_the_other(env):
    client, db = env
    bill = tea_bill(client)
    from app.db.engine import build_engine
    from app.services.db import Db
    import app.services.sales_returns as returns_service
    from authkit import pin_for

    engine = build_engine(f"sqlite:///{db.as_posix()}")
    body = {"bill_id": bill["id"], "cashier_id": 2, "approved_by": 4, "approver_pin": pin_for(4), "refund_mode": "cash",
            "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]}

    def post_return(_):
        with engine.connect() as conn:
            return returns_service.create_return(Db(conn), body, "m6-concurrent-same-key")

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post_return, range(2)))
    finally:
        engine.dispose()
    assert sorted(replayed for _document, replayed in results) == [False, True]
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 1
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key='m6-concurrent-same-key'")[0][0] == 1


def test_return_requires_an_idempotency_key_and_writes_nothing(env):
    client, db = env
    bill = tea_bill(client)
    before_keys = q(db, "SELECT COUNT(*) FROM idempotency_keys")[0][0]
    with client.raw():
        response = client.post("/api/returns", headers={"X-AxomKart-Request": "1",
            "Cookie": f"axomkart_session={client.token_for(1)}"}, json={
        "bill_id": bill["id"], "refund_mode": "cash", "approved_by": 4,
        "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}],
        })
    assert response.status_code == 422
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys")[0][0] == before_keys


def test_committed_return_replays_after_approver_is_deactivated(env):
    client, db = env
    bill = tea_bill(client)
    key = "m6-return-replay-after-approver-deactivated"
    first = ret(client, bill, {1: 1000}, idempotency_key=key)
    assert first.status_code == 201, first.text
    con = sqlite3.connect(db)
    con.execute("UPDATE users SET active=0 WHERE id=4")
    con.commit()
    con.close()

    body = {"bill_id": bill["id"], "refund_mode": "cash", "approved_by": 4,
            "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]}
    with client.raw():
        replay = client.post("/api/returns", headers={"Idempotency-Key": key, "X-AxomKart-Request": "1",
                                "Cookie": f"axomkart_session={client.token_for(2)}"}, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json() == first.json()
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 1
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key=?", (key,))[0][0] == 1
    assert "approver_pin" not in "".join(str(row) for row in q(db, "SELECT details FROM audit_log"))


def test_return_key_is_bound_to_the_authenticated_actor(env):
    client, db = env
    bill = tea_bill(client)
    key = "m6-return-actor-binding"
    first = ret(client, bill, {1: 1000}, idempotency_key=key, approved_by=4)
    assert first.status_code == 201, first.text
    with client.acting_as(1):
        replay_as_other_user = ret(client, bill, {1: 1000}, idempotency_key=key, approved_by=4)
    assert replay_as_other_user.status_code == 409
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 1


def test_missing_bill_is_reported_before_approver_pin_is_checked(env):
    client, db = env
    bill = tea_bill(client)
    missing_id = bill["id"] + 1000
    body = {"bill_id": missing_id, "refund_mode": "cash", "approved_by": 4, "approver_pin": "wrong-pin",
            "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]}
    with client.raw():
        response = client.post("/api/returns", headers={"Idempotency-Key": "m6-missing-before-pin",
            "X-AxomKart-Request": "1", "Cookie": f"axomkart_session={client.token_for(2)}"}, json=body)
    assert response.status_code == 404, response.text
    assert q(db, "SELECT COUNT(*) FROM settings WHERE key='auth:lock:4'")[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key='m6-missing-before-pin'")[0][0] == 0


def test_missing_void_bill_is_reported_before_approver_pin_is_checked(env):
    client, db = env
    bill = tea_bill(client)
    missing_id = bill["id"] + 1000
    with client.raw():
        response = client.post(f"/api/bills/{missing_id}/void", headers={"Idempotency-Key": "m6-void-missing-before-pin",
            "X-AxomKart-Request": "1", "Cookie": f"axomkart_session={client.token_for(2)}"},
            json={"refund_mode": "cash", "approved_by": 4, "approver_pin": "wrong-pin", "reason": "test"})
    assert response.status_code == 404, response.text
    assert q(db, "SELECT COUNT(*) FROM settings WHERE key='auth:lock:4'")[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key='m6-void-missing-before-pin'")[0][0] == 0


def test_return_key_rejects_changed_request_without_a_second_post(env):
    client, db = env
    bill = tea_bill(client)
    key = "m6-return-changed-request"
    first = ret(client, bill, {1: 1000}, idempotency_key=key, reason="First intent")
    assert first.status_code == 201, first.text
    changed = ret(client, bill, {1: 1000}, idempotency_key=key, reason="Changed intent")
    assert changed.status_code == 409
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 1


def test_wrong_approver_pin_refuses_without_storing_key_then_same_key_can_succeed(env):
    client, db = env
    bill = tea_bill(client)
    key = "m6-return-wrong-pin-then-retry"
    body = {"bill_id": bill["id"], "refund_mode": "cash", "approved_by": 4, "approver_pin": "wrong-pin",
            "reason": None, "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]}
    with client.raw():
        refused = client.post("/api/returns", headers={"Idempotency-Key": key, "X-AxomKart-Request": "1",
            "Cookie": f"axomkart_session={client.token_for(2)}"}, json=body)
    assert refused.status_code == 403
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key=?", (key,))[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 0
    assert '"fails": 1' in q(db, "SELECT value FROM settings WHERE key='auth:lock:4'")[0][0]
    success = ret(client, bill, {1: 1000}, idempotency_key=key, approved_by=4)
    assert success.status_code == 201, success.text
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key=?", (key,))[0][0] == 1


@pytest.mark.parametrize("kind", ["return", "void"])
@pytest.mark.parametrize("pin_case", ["missing", "wrong", "someone_else"])
def test_returns_and_voids_reject_missing_wrong_and_wrong_person_approver_pins(env, kind, pin_case):
    client, db = env
    bill = tea_bill(client)
    key = f"m6-{kind}-pin-case-{pin_case}"
    from authkit import pin_for
    approver_pin = {"missing": None, "wrong": "incorrect", "someone_else": pin_for(1)}[pin_case]
    body = {"refund_mode": "cash", "approved_by": 4, "approver_pin": approver_pin, "reason": "PIN test"}
    path = f"/api/bills/{bill['id']}/void"
    if kind == "return":
        path = "/api/returns"
        body.update({"bill_id": bill["id"], "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]})
    with client.raw():
        response = client.post(path, headers={"Idempotency-Key": key, "X-AxomKart-Request": "1",
            "Cookie": f"axomkart_session={client.token_for(2)}"}, json=body)
    assert response.status_code == 403, response.text
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key=?", (key,))[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM bill_voids")[0][0] == 0
    lock = q(db, "SELECT value FROM settings WHERE key='auth:lock:4'")
    if pin_case == "missing":
        # An absent PIN is refused, but it is not a failed PIN attempt and must not
        # contribute to the approver's lockout counter.
        assert lock == []
    else:
        assert '"fails": 1' in lock[0][0]


@pytest.mark.parametrize("kind", ["return", "void"])
def test_returns_and_voids_lock_out_on_the_fifth_wrong_approver_pin(env, kind):
    client, db = env
    bill = tea_bill(client)
    key = f"m6-{kind}-pin-lockout"
    body = {"refund_mode": "cash", "approved_by": 4, "approver_pin": "incorrect", "reason": "PIN lockout test"}
    path = f"/api/bills/{bill['id']}/void"
    if kind == "return":
        path = "/api/returns"
        body.update({"bill_id": bill["id"], "lines": [{"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}]})
    statuses = []
    with client.raw():
        headers = {"Idempotency-Key": key, "X-AxomKart-Request": "1", "Cookie": f"axomkart_session={client.token_for(2)}"}
        statuses = [client.post(path, headers=headers, json=body).status_code for _ in range(5)]
    assert statuses == [403, 403, 403, 403, 429]
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key=?", (key,))[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM bill_voids")[0][0] == 0


def test_committed_void_replays_and_key_is_bound_to_bill_id(env):
    client, db = env
    first_bill = tea_bill(client)
    second_bill = sale(client, [{"item_id": 3, "qty_milli": 1000}], [{"mode": "cash", "amount": 22000}]).json()
    key = "m6-void-replay-bill-id"
    first = void(client, first_bill, idempotency_key=key)
    assert first.status_code == 201, first.text
    replay = void(client, first_bill, idempotency_key=key)
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json() == first.json()
    reused = void(client, second_bill, idempotency_key=key)
    assert reused.status_code == 409
    assert q(db, "SELECT COUNT(*) FROM bill_voids")[0][0] == 1
    assert q(db, "SELECT COUNT(*) FROM sales_returns")[0][0] == 1


# ---------- request validation (FastAPI) ----------
def test_request_validation_returns_422(env):
    client, db = env
    bill = tea_bill(client)
    line = {"bill_line_id": bill["lines"][0]["id"], "qty_milli": 1000}
    base = {"bill_id": bill["id"], "cashier_id": 2, "refund_mode": "cash", "approved_by": 4, "lines": [line]}
    for bad in ({"lines": []}, {"lines": [{**line, "qty_milli": 0}]}, {"lines": [{**line, "qty_milli": 1.5}]},
                {"refund_mode": "barter"}, {"surprise": 1}, {"bill_id": 0}):
        assert client.post("/api/returns", json={**base, **bad}).status_code == 422, bad
    assert client.post(f"/api/bills/{bill['id']}/void", json={"voided_by": 2, "refund_mode": "cash", "reason": ""}).status_code == 422
    assert client.post(f"/api/bills/{bill['id']}/void", json={"voided_by": 2, "refund_mode": "cash"}).status_code == 422
