"""Module 5: sales billing core. Every test uses a throwaway database built from schema.sql."""
import json
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.sales_math import bill_round_off, sale_line_amounts  # noqa: E402
from app.services import billing, purchasing  # noqa: E402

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
    return client.post("/api/bills", json=body, headers={"Idempotency-Key": f"sale-{uuid4()}"})


def journal(db_path, bill_id):
    rows = q(db_path, "SELECT a.code, SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                      "JOIN accounts a ON a.id=l.account_id WHERE e.source_type='sale' AND e.source_ref=? GROUP BY a.code",
             (str(bill_id),))
    return {code: (dr, cr) for code, dr, cr in rows}


def assert_books_ok(client, db_path):
    recon = client.get("/api/stock/reconciliation").json()
    assert recon["difference"] == 0 and recon["unbalanced_entries"] == [] and recon["ok"] is True, recon


# ---------- money maths ----------
def test_sale_line_amounts_inclusive_exclusive_and_discount():
    # Rs 105.00 inclusive of 5%: tax 5.00 -> 2.50 each, taxable 100.00
    assert sale_line_amounts(1000, 10500, 0, 500, "inclusive") == {
        "gross": 10500, "discount": 0, "taxable": 10000, "cgst": 250, "sgst": 250, "igst": 0, "line_total": 10500}
    # Rs 60.00 exclusive of 18%: 5.40 each, total 70.80
    ex = sale_line_amounts(2000, 3000, 0, 1800, "exclusive")
    assert (ex["taxable"], ex["cgst"], ex["sgst"], ex["line_total"]) == (6000, 540, 540, 7080)
    # 10% off Rs 100.00 -> line 90.00, discount 10.00 saved
    d = sale_line_amounts(1000, 10000, 1000, 0, "inclusive")
    assert d["gross"] == 10000 and d["discount"] == 1000 and d["line_total"] == 9000
    # Golden 1: 1.104 kg at Rs 140.00 = 154.56
    assert sale_line_amounts(1104, 14000, 0, 0, "inclusive")["line_total"] == 15456
    # Tea Rs 220 inclusive of 5%: 524 paise each side, taxable 209.52 (the odd paisa stays in taxable)
    tea = sale_line_amounts(1000, 22000, 0, 500, "inclusive")
    assert (tea["cgst"], tea["sgst"], tea["taxable"]) == (524, 524, 20952)


def test_bill_round_off_ties_go_up_and_it_can_be_negative():
    assert bill_round_off(15456, True) == 44        # golden 1: 154.56 -> 155.00
    assert bill_round_off(16850, True) == 50        # golden 2: .50 rounds up
    assert bill_round_off(16849, True) == -49 and bill_round_off(16851, True) == 49
    assert bill_round_off(16850, False) == 0 and bill_round_off(0, True) == 0


# ---------- preview ----------
def test_preview_shows_totals_and_saves_nothing(env):
    client, db = env
    r = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [{"item_id": 1, "qty_milli": 1104}]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sum_of_lines"] == 15456 and body["round_off"] == 44 and body["net_total"] == 15500
    assert body["lines"][0]["line_total"] == 15456 and body["tax_mode"] == "inclusive"
    assert q(db, "SELECT COUNT(*) FROM bills") == [(0,)] and q(db, "SELECT COUNT(*) FROM stock_movements") == [(0,)]


# ---------- the basic cash sale (golden tests 1 and 2) ----------
def test_cash_sale_posts_bill_stock_and_balanced_journal(env):
    client, db = env
    buy(client, 1, 10000, 10000, "P1")                       # 10 kg Toor Dal at Rs 100.00
    r = sale(client, [{"item_id": 1, "qty_milli": 1104}], [{"mode": "cash", "amount": 15500, "tendered": 20000}])
    assert r.status_code == 201, r.text
    bill = r.json()
    assert bill["status"] == "posted" and bill["invoice_no"] == "1001"
    assert (bill["taxable"], bill["round_off"], bill["net_total"], bill["credit_due"]) == (15456, 44, 15500, 0)
    assert bill["change_due"] == 4500 and bill["payments"][0]["change"] == 4500
    line = bill["lines"][0]
    assert line["qty_milli"] == 1104 and line["line_total"] == 15456 and line["cogs"] == 11040 and line["unit_cost"] == 10000
    assert q(db, "SELECT qty_milli, value_paise FROM stock_valuation WHERE item_id=1") == [(8896, 88960)]
    j = journal(db, bill["id"])
    assert j["1000"][0] == 15500
    assert j["4000"][1] == 15456 and j["4900"][1] == 44 and j["5000"][0] == 11040 and j["1100"][1] == 11040
    assert client.get(f"/api/bills/{bill['id']}").json() == bill
    assert_books_ok(client, db)


def test_two_lines_round_off_tie_and_consecutive_invoice_numbers(env):
    client, db = env
    buy(client, 1, 5000, 10000, "P1")
    buy(client, 2, 5000, 4000, "P2")
    lines = [{"item_id": 1, "qty_milli": 1000}, {"item_id": 2, "qty_milli": 475}]
    first = sale(client, lines, [{"mode": "cash", "amount": 16900}]).json()
    assert first["round_off"] == 50 and first["net_total"] == 16900 and first["invoice_no"] == "1001"
    second = sale(client, [{"item_id": 1, "qty_milli": 1000}], [{"mode": "cash", "amount": 14000}]).json()
    assert second["invoice_no"] == "1002"
    assert [b["id"] for b in client.get("/api/bills").json()] == [second["id"], first["id"]]
    assert_books_ok(client, db)


# ---------- GST modes ----------
def test_inclusive_gst_sale_journal_and_cost_share(env):
    client, db = env
    buy(client, 3, 15000, 18500, "T1")
    buy(client, 3, 10000, 19500, "T2")                       # 25 tea, value Rs 4,725.00, average Rs 189.00
    bill = sale(client, [{"item_id": 3, "qty_milli": 1000}], [{"mode": "cash", "amount": 22000}]).json()
    assert (bill["taxable"], bill["cgst"], bill["sgst"], bill["net_total"]) == (20952, 524, 524, 22000)
    assert bill["lines"][0]["cogs"] == 18900 and bill["lines"][0]["unit_cost"] == 18900
    j = journal(db, bill["id"])
    assert j["2100"][1] == 524 and j["2101"][1] == 524 and j["4000"][1] == 20952
    # spec 3b rule 10: sell one, then buy 10 at Rs 205.00 -> the Inventory ledger is exactly Rs 6,586.00
    buy(client, 3, 10000, 20500, "T3")
    assert q(db, "SELECT ledger_paise, stock_paise FROM inventory_reconciliation") == [(658600, 658600)]
    assert_books_ok(client, db)


def test_exclusive_gst_sale(env):
    client, db = env
    buy(client, 4, 10000, 2000, "B1")
    # lines add up to Rs 70.80; the bill is rounded to Rs 71.00 (round-off +0.20) even for UPI, as round_noncash_too is Yes
    bill = sale(client, [{"item_id": 4, "qty_milli": 2000}], [{"mode": "upi", "amount": 7100}], tax_mode="exclusive").json()
    assert (bill["taxable"], bill["cgst"], bill["sgst"], bill["round_off"], bill["net_total"], bill["tax_mode"]) == (
        6000, 540, 540, 20, 7100, "exclusive")
    j = journal(db, bill["id"])
    assert j["1010"][0] == 7100 and j["4900"][1] == 20
    assert_books_ok(client, db)


def test_manual_line_discount_is_saved_and_reduces_tax_base(env):
    client, db = env
    buy(client, 3, 5000, 18900, "T1")
    bill = sale(client, [{"item_id": 3, "qty_milli": 1000, "discount_bp": 1000}], [{"mode": "cash", "amount": 19800}]).json()
    assert bill["net_total"] == 19800 and bill["lines"][0]["discount"] == 2200 and bill["lines"][0]["line_total"] == 19800
    assert q(db, "SELECT offer_id, offer_discount FROM bill_lines") == [(None, 0)]
    assert_books_ok(client, db)


# ---------- payments: split and credit ----------
def test_mixed_split_payment_with_change_on_the_cash_part(env):
    client, db = env
    buy(client, 3, 10000, 18900, "T1")
    pays = [{"mode": "upi", "amount": 33000, "ref": "UPI123"}, {"mode": "cash", "amount": 33000, "tendered": 50000}]
    bill = sale(client, [{"item_id": 3, "qty_milli": 3000}], pays).json()
    assert bill["net_total"] == 66000 and bill["change_due"] == 17000
    j = journal(db, bill["id"])
    assert j["1000"][0] == 33000 and j["1010"][0] == 33000          # drawer and bank use the amounts, not the tendered cash
    assert_books_ok(client, db)


def test_mixed_credit_remainder_and_credit_sale_goes_to_customer_balance(env):
    client, db = env
    buy(client, 3, 10000, 18900, "T1")
    bill = sale(client, [{"item_id": 3, "qty_milli": 1000}], [{"mode": "credit", "amount": 22000}], customer_id=1).json()
    assert bill["credit_due"] == 22000 and bill["customer_id"] == 1
    assert journal(db, bill["id"])["1200"][0] == 22000
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(22000,)]
    assert q(db, "SELECT party_type, party_id FROM journal_lines l JOIN accounts a ON a.id=l.account_id WHERE a.code='1200'") == [("customer", 1)]
    # split: part credit, part cash
    bill2 = sale(client, [{"item_id": 3, "qty_milli": 1000}],
                 [{"mode": "cash", "amount": 12000}, {"mode": "credit", "amount": 10000}], customer_id=1).json()
    assert bill2["credit_due"] == 10000
    assert [(p["mode"], p["amount"]) for p in bill2["payments"]] == [("cash", 12000), ("credit", 10000)]
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(32000,)]
    assert_books_ok(client, db)


def test_payment_rules(env):
    client, db = env
    buy(client, 3, 10000, 18900, "T1")
    one = [{"item_id": 3, "qty_milli": 1000}]
    assert sale(client, one, [{"mode": "credit", "amount": 22000}]).status_code == 400          # credit needs a customer
    assert sale(client, one, [{"mode": "cash", "amount": 21999}]).status_code == 400            # short
    assert sale(client, one, [{"mode": "cash", "amount": 22001}]).status_code == 400            # over
    assert sale(client, one, [{"mode": "cash", "amount": 11000}, {"mode": "cash", "amount": 11000}]).status_code == 422  # duplicate payment mode
    assert sale(client, one, [{"mode": "upi", "amount": 22000, "tendered": 22000}]).status_code == 422
    assert sale(client, one, [{"mode": "cash", "amount": 22000, "tendered": 21000}]).status_code == 422
    assert sale(client, one, None).status_code == 422 and sale(client, one, []).status_code == 422
    assert sale(client, one, [{"mode": "cash", "amount": 22000}], customer_id=2).status_code == 400   # inactive customer
    assert sale(client, one, [{"mode": "cash", "amount": 22000}], customer_id=99).status_code == 400
    assert q(db, "SELECT COUNT(*) FROM bills") == [(0,)] and q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='sale'") == [(0,)]
    ok = sale(client, one, [{"mode": "cash", "amount": 22000}])
    assert ok.status_code == 201 and ok.json()["invoice_no"] == "1001"     # failed attempts used no invoice number



# ---------- round-off settings ----------
def test_round_off_settings(env):
    client, db = env
    buy(client, 1, 10000, 10000, "P1")
    line = [{"item_id": 1, "qty_milli": 1104}]
    con = sqlite3.connect(db)
    con.execute("UPDATE settings SET value='No' WHERE key='round_noncash_too'")
    con.commit()
    con.close()
    upi = sale(client, line, [{"mode": "upi", "amount": 15456}])          # non-cash bill, not rounded
    assert upi.status_code == 201 and upi.json()["round_off"] == 0
    cash = sale(client, line, [{"mode": "cash", "amount": 15500}])
    assert cash.status_code == 201 and cash.json()["round_off"] == 44
    con = sqlite3.connect(db)
    con.execute("UPDATE settings SET value='No' WHERE key='round_bills_to_rupee'")
    con.commit()
    con.close()
    exact = sale(client, line, [{"mode": "cash", "amount": 15456}])
    assert exact.status_code == 201 and exact.json()["net_total"] == 15456
    assert_books_ok(client, db)


# ---------- stock rules ----------
def test_insufficient_stock_is_refused_and_saves_nothing(env):
    client, db = env
    buy(client, 3, 2000, 18900, "T1")
    r = sale(client, [{"item_id": 3, "qty_milli": 3000}], [{"mode": "cash", "amount": 66000}])
    assert r.status_code == 400 and "Insufficient stock" in r.json()["detail"]
    assert q(db, "SELECT COUNT(*) FROM bills") == [(0,)] and q(db, "SELECT SUM(qty_change_milli) FROM stock_movements") == [(2000,)]
    # two lines of the same item are checked against the running stock
    two = [{"item_id": 3, "qty_milli": 1000}, {"item_id": 3, "qty_milli": 2000}]
    assert sale(client, two, [{"mode": "cash", "amount": 66000}]).status_code == 400


def test_manager_override_allows_small_negative_stock_at_master_cost(env):
    client, db = env
    pay = [{"mode": "cash", "amount": 6000}]
    one = [{"item_id": 7, "qty_milli": 1000}]
    assert sale(client, one, pay).status_code == 400                        # no stock, no override
    assert sale(client, one, pay, override_by=2).status_code == 400         # a cashier cannot override
    assert sale(client, one, pay, override_by=3).status_code == 400         # nor a viewer
    r = sale(client, one, pay, override_by=4)
    assert r.status_code == 201, r.text
    assert r.json()["lines"][0]["cogs"] == 4000                             # master purchase price (spec 3b rule 10)
    assert q(db, "SELECT override_by FROM stock_movements") == [(4,)]
    j = journal(db, r.json()["id"])
    assert j["5000"][0] == 4000 and j["1100"][1] == 4000
    assert_books_ok(client, db)                                             # stock value -4000 equals ledger -4000
    big = [{"item_id": 7, "qty_milli": 5000}]
    r2 = sale(client, big, [{"mode": "cash", "amount": 30000}], override_by=4)   # would reach -6000, cap is -5000
    assert r2.status_code == 400 and "Insufficient stock" in r2.json()["detail"]


def test_whole_unit_items_refuse_fractions_and_bad_references(env):
    client, db = env
    buy(client, 3, 5000, 18900, "T1")
    assert sale(client, [{"item_id": 3, "qty_milli": 1500}], [{"mode": "cash", "amount": 33000}]).status_code == 400
    assert sale(client, [{"item_id": 6, "qty_milli": 1000}], [{"mode": "cash", "amount": 100}]).status_code == 400   # inactive
    assert sale(client, [{"item_id": 99, "qty_milli": 1000}], [{"mode": "cash", "amount": 100}]).status_code == 400


def test_pack_sale_takes_stock_from_the_base_item(env):
    client, db = env
    buy(client, 1, 10000, 10000, "P1")                                       # 10 kg at Rs 100.00
    bill = sale(client, [{"item_id": 5, "qty_milli": 2000}], [{"mode": "cash", "amount": 14000}]).json()
    assert bill["lines"][0]["item_id"] == 5 and bill["lines"][0]["qty_milli"] == 2000
    assert q(db, "SELECT item_id, qty_change_milli, value_change FROM stock_movements WHERE reason='sale'") == [(1, -1000, -10000)]
    assert bill["lines"][0]["cogs"] == 10000 and bill["lines"][0]["unit_cost"] == 5000   # Rs 50.00 per pack
    assert_books_ok(client, db)


def test_batches_expired_wrong_item_and_batch_stock(env):
    client, db = env
    buy(client, 3, 5000, 18900, "T-OLD", batch_no="OLD", expiry_date="2026-01-01")
    buy(client, 3, 5000, 18900, "T-NEW", batch_no="NEW", expiry_date="2027-06-30")
    buy(client, 4, 5000, 2000, "B1", batch_no="BISC1", expiry_date="2027-06-30")
    ids = {row[0]: row[1] for row in q(db, "SELECT batch_no, id FROM item_batches")}
    one = [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["OLD"]}]
    pay = [{"mode": "cash", "amount": 22000}]
    assert sale(client, one, pay).status_code == 400                         # expired
    wrong = [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["BISC1"]}]
    assert sale(client, wrong, pay).status_code == 400                       # another item's batch
    good = [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["NEW"]}]
    assert sale(client, good, pay).status_code == 201
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (ids["NEW"],)) == [(4000,)]
    over = [{"item_id": 3, "qty_milli": 5000, "batch_id": ids["NEW"]}]
    assert sale(client, over, [{"mode": "cash", "amount": 110000}]).status_code == 400   # more than the batch holds
    assert_books_ok(client, db)


# ---------- who may bill ----------
def test_cashier_rules(env):
    client, db = env
    buy(client, 3, 5000, 18900, "T1")
    one, pay = [{"item_id": 3, "qty_milli": 1000}], [{"mode": "cash", "amount": 22000}]
    assert sale(client, one, pay, cashier_id=3).status_code == 400           # viewer
    assert sale(client, one, pay, cashier_id=5).status_code == 401           # inactive: cannot log in
    assert sale(client, one, pay, cashier_id=99).status_code == 401          # unknown: cannot log in
    assert sale(client, one, pay, cashier_id=4).status_code == 201


def test_get_unknown_bill_is_404_and_posted_bills_are_locked(env):
    client, db = env
    assert client.get("/api/bills/999").status_code == 404
    buy(client, 3, 5000, 18900, "T1")
    bill = sale(client, [{"item_id": 3, "qty_milli": 1000}], [{"mode": "cash", "amount": 22000}]).json()
    con = sqlite3.connect(db)
    for sql in ("UPDATE bills SET net_total = 1", "DELETE FROM bills", "UPDATE bill_lines SET qty_milli = 1",
                "DELETE FROM payments", "UPDATE payments SET amount = 1"):
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(sql)
    con.close()
    assert client.get(f"/api/bills/{bill['id']}").json() == bill


# ---------- request validation (FastAPI) ----------
def test_request_validation_returns_422(env):
    client, db = env
    pay = [{"mode": "cash", "amount": 100}]
    good = {"item_id": 3, "qty_milli": 1000}
    for bad_lines in ([], [{**good, "qty_milli": 0}], [{**good, "qty_milli": 1.5}], [{**good, "unit_price": 99.5}],
                      [{**good, "discount_bp": 10001}], [{**good, "surprise": 1}], [{"qty_milli": 1000}]):
        assert sale(client, bad_lines, pay).status_code == 422, bad_lines
    assert sale(client, [good], [{"mode": "barter", "amount": 100}]).status_code == 422
    assert sale(client, [good], [{"mode": "cash", "amount": 0}]).status_code == 422
    assert sale(client, [good], [{"mode": "cash", "amount": 10.5}]).status_code == 422
    assert sale(client, [good], pay, tax_mode="mixed").status_code == 422
    assert sale(client, [good], pay, surprise=1).status_code == 422


def test_inactive_customer_cannot_preview_or_post_a_new_sale(env):
    client, db_path = env
    body = {
        "cashier_id":2, "customer_id":2, "lines":[{"item_id":1,"qty_milli":1000}],
        "payments":[{"mode":"cash","amount":65000}],
    }
    preview = client.post("/api/bills/preview", json=body)
    posted = client.post("/api/bills", json=body, headers={"Idempotency-Key": "inactive-customer-bill"})
    assert preview.status_code == 400 and "not active" in preview.json()["detail"]
    assert posted.status_code == 400 and "not active" in posted.json()["detail"]
    assert q(db_path, "SELECT COUNT(*) FROM bills")[0][0] == 0



def test_bill_pricing_and_history_write_serialize_item_identity_change(env, monkeypatch):
    """Item pack size cannot change between pricing and recording bill-line history."""
    client, _db_path = env
    entered_price = threading.Event()
    release_price = threading.Event()
    original_price = billing._price

    def pause_after_price(db, body, today):
        priced = original_price(db, body, today)
        if any(line["item_id"] == 5 for line in body["lines"]):
            entered_price.set()
            assert release_price.wait(5), "bill test gate timed out"
        return priced

    monkeypatch.setattr(billing, "_price", pause_after_price)
    bill_body = {
        "cashier_id": 2, "override_by": 1,
        "lines": [{"item_id": 5, "qty_milli": 1000}],
        "payments": [{"mode": "cash", "amount": 7000}],
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        bill_future = pool.submit(client.post, "/api/bills", json=bill_body,
                                  headers={"Idempotency-Key": "pack-identity-concurrency-sale"})
        assert entered_price.wait(5), "bill did not reach pricing gate"
        update_started = threading.Event()
        def update_pack():
            update_started.set()
            return client.put("/api/items/5", json={"base_units_milli": 1000})
        update_future = pool.submit(update_pack)
        assert update_started.wait(5)
        time.sleep(0.15)
        assert not update_future.done(), "item update was not serialized behind bill pricing"
        release_price.set()
        bill_response = bill_future.result(timeout=5)
        update_response = update_future.result(timeout=5)

    assert bill_response.status_code == 201, bill_response.text
    assert update_response.status_code == 409, update_response.text


def test_purchase_validation_and_draft_write_serialize_item_pack_change(env, monkeypatch):
    """A purchase cannot pass base-item validation before the item becomes a pack."""
    client, _db_path = env
    entered_prepare = threading.Event()
    release_prepare = threading.Event()
    original_prepare = purchasing._prepare

    def pause_after_prepare(db, body):
        prepared = original_prepare(db, body)
        if any(line["item_id"] == 3 for line in body["lines"]):
            entered_prepare.set()
            assert release_prepare.wait(5), "purchase test gate timed out"
        return prepared

    monkeypatch.setattr(purchasing, "_prepare", pause_after_prepare)
    purchase_body = {
        "supplier_id": 1, "bill_no": "RACE-P1", "bill_date": "2026-11-01",
        "supply_type": "intra", "payment_mode": "cash",
        "lines": [{"item_id": 3, "qty_milli": 1000, "unit_cost": 100}],
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        purchase_future = pool.submit(client.post, "/api/purchases", json=purchase_body)
        assert entered_prepare.wait(5), "purchase did not reach validation gate"
        update_started = threading.Event()
        def convert_item():
            update_started.set()
            return client.put("/api/items/3", json={"base_item_id": 2, "base_units_milli": 1000})
        update_future = pool.submit(convert_item)
        assert update_started.wait(5)
        time.sleep(0.15)
        assert not update_future.done(), "item update was not serialized behind purchase validation"
        release_prepare.set()
        purchase_response = purchase_future.result(timeout=5)
        update_response = update_future.result(timeout=5)

    assert purchase_response.status_code == 201, purchase_response.text
    assert update_response.status_code == 409, update_response.text


# ---------- Till P0 duplicate-sale protection ----------
def _sale_body(lines=None, payments=None):
    return {
        "lines": lines or [{"item_id": 1, "qty_milli": 1000}],
        "payments": payments or [{"mode": "cash", "amount": 14000}],
    }


def _sale_counts(db):
    return {
        "bills": q(db, "SELECT COUNT(*) FROM bills WHERE status='posted'")[0][0],
        "payments": q(db, "SELECT COUNT(*) FROM payments")[0][0],
        "journals": q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='sale'")[0][0],
        "stock": q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='sale'")[0][0],
        "idempotency_keys": q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint='POST /api/bills'")[0][0],
        "next_invoice_no": q(db, "SELECT value FROM settings WHERE key='next_invoice_no'")[0][0],
    }


def test_bill_creation_requires_idempotency_key_without_consuming_state(env):
    client, db = env
    buy(client, 1, 5000, 10000, "P-IDEM")
    before = _sale_counts(db)
    response = client.post("/api/bills", json=_sale_body())
    assert response.status_code == 422, response.text
    assert _sale_counts(db) == before


def test_same_bill_key_replays_snapshot_and_different_key_posts_distinct_sale(env):
    client, db = env
    buy(client, 1, 5000, 10000, "P-IDEM-REPLAY")
    body = _sale_body()
    with client.acting_as(2):
        first = client.post("/api/bills", json=body, headers={"Idempotency-Key": "sale-replay-one"})
        replay = client.post("/api/bills", json=body, headers={"Idempotency-Key": "sale-replay-one"})
        second_intent = client.post("/api/bills", json=body, headers={"Idempotency-Key": "sale-replay-two"})
    assert first.status_code == 201, first.text
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json() == first.json()
    assert second_intent.status_code == 201, second_intent.text
    assert second_intent.json()["id"] != first.json()["id"]
    assert (first.json()["invoice_no"], second_intent.json()["invoice_no"]) == ("1001", "1002")
    assert _sale_counts(db) == {"bills": 2, "payments": 2, "journals": 2, "stock": 2,
                                "idempotency_keys": 2, "next_invoice_no": "1003"}
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='sale'") == [(2,)]


def test_bill_idempotency_key_conflicts_on_changed_request_without_second_post(env):
    client, db = env
    buy(client, 1, 5000, 10000, "P-IDEM-CONFLICT")
    key = {"Idempotency-Key": "sale-changed-body"}
    with client.acting_as(2):
        first = client.post("/api/bills", json=_sale_body(), headers=key)
        changed = client.post("/api/bills", json=_sale_body(
            [{"item_id": 1, "qty_milli": 2000}], [{"mode": "cash", "amount": 28000}]), headers=key)
    assert first.status_code == 201, first.text
    assert changed.status_code == 409, changed.text
    assert _sale_counts(db) == {"bills": 1, "payments": 1, "journals": 1, "stock": 1,
                                "idempotency_keys": 1, "next_invoice_no": "1002"}


def test_bill_idempotency_key_reused_by_different_user_conflicts(env):
    client, db = env
    buy(client, 1, 5000, 10000, "P-IDEM-USER")
    body = _sale_body()
    headers = {"Idempotency-Key": "sale-cross-user"}
    with client.acting_as(1):
        first = client.post("/api/bills", json=body, headers=headers)
    with client.acting_as(2):
        other_user = client.post("/api/bills", json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert other_user.status_code == 409, other_user.text
    assert _sale_counts(db) == {"bills": 1, "payments": 1, "journals": 1, "stock": 1,
                                "idempotency_keys": 1, "next_invoice_no": "1002"}


def test_bill_idempotency_replay_skips_stock_recheck(env):
    client, db = env
    buy(client, 1, 1000, 10000, "P-IDEM-EMPTY-AFTER-SALE")
    body = _sale_body()
    headers = {"Idempotency-Key": "sale-replay-after-stock-empty"}
    with client.acting_as(2):
        first = client.post("/api/bills", json=body, headers=headers)
        assert first.status_code == 201, first.text
        assert q(db, "SELECT qty_milli FROM stock_valuation WHERE item_id=1") == [(0,)]
        replay = client.post("/api/bills", json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json() == first.json()
    assert _sale_counts(db) == {"bills": 1, "payments": 1, "journals": 1, "stock": 1,
                                "idempotency_keys": 1, "next_invoice_no": "1002"}


def test_concurrent_same_bill_key_posts_once(env):
    client, db = env
    buy(client, 1, 5000, 10000, "P-IDEM-RACE")
    # Keep actor derivation stable even if the two test threads overlap their request contexts.
    body = {**_sale_body(), "cashier_id": 2}
    headers = {"Idempotency-Key": "sale-concurrent-same-key"}
    barrier = threading.Barrier(2)

    def post_same_intent():
        barrier.wait(timeout=5)
        with client.acting_as(2):
            return client.post("/api/bills", json=body, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = [future.result(timeout=15) for future in [pool.submit(post_same_intent) for _ in range(2)]]
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert responses[0].json() == responses[1].json()
    assert responses[0].headers.get("Idempotent-Replay") == "true" or responses[1].headers.get("Idempotent-Replay") == "true"
    assert _sale_counts(db) == {"bills": 1, "payments": 1, "journals": 1, "stock": 1,
                                "idempotency_keys": 1, "next_invoice_no": "1002"}

# ---------- Till P1a discount and tender contract (tests only) ----------
def test_mixed_tender_rejects_zero_rows_sent_directly(env):
    client, db = env
    buy(client, 3, 1000, 18900, "P-ZERO-TENDER")
    before = _sale_counts(db)
    response = sale(client, [{"item_id": 3, "qty_milli": 1000}], [
        {"mode": "cash", "amount": 22000}, {"mode": "upi", "amount": 0},
    ])
    assert response.status_code == 422, response.text
    assert _sale_counts(db) == before


def test_split_tender_printed_receipt_shows_each_payment(env):
    client, _db = env
    buy(client, 3, 10000, 18900, "P-SPLIT-RECEIPT")
    posted = sale(client, [{"item_id": 3, "qty_milli": 3000}], [
        {"mode": "upi", "amount": 33000, "ref": "UPI123"},
        {"mode": "cash", "amount": 33000, "tendered": 50000},
    ])
    assert posted.status_code == 201, posted.text
    receipt = client.get(f"/api/bills/{posted.json()['id']}/print?format=80mm")
    assert receipt.status_code == 200
    assert "upi" in receipt.text and "₹330.00" in receipt.text
    assert "cash" in receipt.text and "Cash received ₹500.00 · Change ₹170.00" in receipt.text


def test_discounted_cash_upi_credit_sale_reconciles_journal_cogs_and_receipt(env):
    client, db = env
    buy(client, 3, 3000, 18900, "P-DISCOUNTED-MIXED-TENDER")
    posted = sale(client, [
        {"item_id": 3, "qty_milli": 1000},
        {"item_id": 3, "qty_milli": 1000},
    ], [
        {"mode": "cash", "amount": 8000},
        {"mode": "upi", "amount": 15000},
        {"mode": "credit", "amount": 20000},
    ], customer_id=1, whole_bill_discount_paise=1000)
    assert posted.status_code == 201, posted.text
    bill = posted.json()
    assert bill["net_total"] == 43000
    assert [(row["mode"], row["amount"]) for row in bill["payments"]] == [
        ("cash", 8000), ("upi", 15000), ("credit", 20000),
    ]
    assert [line["discount"] for line in bill["lines"]] == [500, 500]
    assert sum(line["discount"] for line in bill["lines"]) == 1000
    legs = journal(db, bill["id"])
    assert legs["1000"][0] == 8000
    assert legs["1010"][0] == 15000
    assert legs["1200"][0] == 20000
    assert legs["4000"][1] == 40952
    assert legs["2100"][1] == 1024
    assert legs["2101"][1] == 1024
    assert legs["5000"][0] == 37800
    assert legs["1100"][1] == 37800
    assert_books_ok(client, db)
    receipt = client.get(f"/api/bills/{bill['id']}/print?format=80mm")
    assert receipt.status_code == 200
    assert re.search(r'<div class="[^"]*\bamount-row\b[^"]*"><span>Discount</span>\s*<b>₹10\.00</b></div>', receipt.text)
    assert receipt.text.count("<span>Discount</span>") == 1
    assert receipt.text.count(" · Discount ₹5.00</div>") == 2          # P1G2 S3: compact 80 mm lines show the line discount
    assert '<div class="payment-row"><span>cash</span><b>₹80.00</b>' in receipt.text
    assert '<div class="payment-row"><span>upi</span><b>₹150.00</b>' in receipt.text
    assert '<div class="payment-row"><span>credit</span><b>₹200.00</b>' in receipt.text


def test_zero_discount_sale_receipt_has_no_bill_level_discount_row(env):
    client, _db = env
    buy(client, 3, 3000, 18900, "P-ZERO-DISCOUNT-RECEIPT")
    posted = sale(client, [{"item_id": 3, "qty_milli": 1000}], [{"mode": "cash", "amount": 22000}])
    assert posted.status_code == 201, posted.text
    bill = posted.json()
    assert sum(line["discount"] for line in bill["lines"]) == 0
    for print_format in ("80mm", "a5"):
        receipt = client.get(f"/api/bills/{bill['id']}/print?format={print_format}")
        assert receipt.status_code == 200
        # The receipt did render its totals, so the absence below is not an empty page.
        assert 'class="amount-row' in receipt.text
        assert "<span>Discount</span>" not in receipt.text


def test_whole_bill_discount_rounds_pro_rata_with_line_number_tie_break(env):
    client, db = env
    buy(client, 1, 5000, 10000, "P-WHOLE-DISC")
    con = sqlite3.connect(db)
    con.execute("UPDATE settings SET value='No' WHERE key='round_bills_to_rupee'")
    con.commit(); con.close()
    lines = [{"item_id": 1, "qty_milli": 1000} for _ in range(3)]
    body = {"lines": lines, "whole_bill_discount_paise": 2}
    preview = client.post("/api/bills/preview", json=body)
    assert preview.status_code == 200, preview.text
    priced = preview.json()
    assert priced["discount_total"] == 2
    assert [line["whole_bill_discount_paise"] for line in priced["lines"]] == [1, 1, 0]
    assert [line["discount"] for line in priced["lines"]] == [1, 1, 0]
    assert all(line["line_total"] >= 0 for line in priced["lines"])
    assert sum(line["whole_bill_discount_paise"] for line in priced["lines"]) == 2
    assert priced["net_total"] == 41998
    posted = client.post("/api/bills", json={**body, "payments": [{"mode": "cash", "amount": 41998}]},
                         headers={"Idempotency-Key": "sale-whole-discount-rounding"})
    assert posted.status_code == 201, posted.text
    assert [line["discount"] for line in posted.json()["lines"]] == [1, 1, 0]
    assert sum(line["line_total"] for line in posted.json()["lines"]) == posted.json()["net_total"] == 41998


def test_whole_bill_discount_at_or_above_bill_value_is_refused_without_writes(env):
    from authkit import pin_for

    client, db = env
    buy(client, 1, 5000, 10000, "P-WHOLE-DISC-LIMIT")
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    for discount in (14000, 14001):
        response = client.post("/api/bills/preview", json={
            "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": discount})
        assert response.status_code == 400, response.text
        posted = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000}],
            "whole_bill_discount_paise": discount,
            "payments": [{"mode": "cash", "amount": 1}],
            "discount_approved_by": 1,
            "approver_pin": pin_for(1),
        }, headers={"Idempotency-Key": f"whole-discount-at-or-above-{discount}"})
        assert posted.status_code == 400, posted.text
        assert "discount" in posted.json()["detail"].lower(), posted.text
    assert _sale_counts(db) == before
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_before,)]


def test_full_line_discount_is_refused_without_writes(env):
    from authkit import pin_for

    client, db = env
    buy(client, 1, 5000, 10000, "P-LINE-DISC-LIMIT")
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    response = client.post("/api/bills", json={
        "lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 10000}],
        "payments": [{"mode": "cash", "amount": 1}],
        "discount_approved_by": 1,
        "approver_pin": pin_for(1),
    }, headers={"Idempotency-Key": "full-line-discount-post"})
    assert response.status_code == 400, response.text
    assert "discount" in response.json()["detail"].lower(), response.text
    assert _sale_counts(db) == before
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_before,)]


def test_whole_bill_discount_allocation_rounding_does_not_require_cashier_approval(env):
    client, db = env
    con = sqlite3.connect(db)
    con.execute("UPDATE items SET sell_price=999 WHERE id=1")
    con.execute("UPDATE items SET sell_price=1001 WHERE id=2")
    con.execute("UPDATE settings SET value='No' WHERE key='round_bills_to_rupee'")
    con.commit(); con.close()
    buy(client, 1, 1000, 10, "P-ROUND-ALLOWANCE-999")
    buy(client, 2, 1000, 10, "P-ROUND-ALLOWANCE-1001")
    body = {
        "lines": [{"item_id": 1, "qty_milli": 1000}, {"item_id": 2, "qty_milli": 1000}],
        "whole_bill_discount_paise": 200,
    }
    with client.acting_as(2):
        preview = client.post("/api/bills/preview", json=body)
        assert preview.status_code == 200, preview.text
        assert preview.json()["discount_total"] == 200
        assert [row["whole_bill_discount_paise"] for row in preview.json()["lines"]] == [100, 100]
        assert preview.json()["approval_required"] is False
        posted = client.post("/api/bills", json={
            **body,
            "payments": [{"mode": "cash", "amount": preview.json()["net_total"]}],
        }, headers={"Idempotency-Key": "whole-discount-rounded-10-percent"})
    assert posted.status_code == 201, posted.text
    assert [line["discount"] for line in posted.json()["lines"]] == [100, 100]
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='bill_discount_approved'") == [(0,)]


def test_whole_bill_discount_refuses_when_allocation_would_zero_a_line(env):
    from authkit import pin_for

    client, db = env
    con = sqlite3.connect(db)
    con.execute("UPDATE items SET sell_price=60 WHERE id=1")
    con.execute("UPDATE items SET sell_price=14000 WHERE id=2")
    con.execute("UPDATE settings SET value='No' WHERE key='round_bills_to_rupee'")
    con.commit(); con.close()
    buy(client, 1, 1000, 1, "P-ZERO-LINE-60")
    buy(client, 2, 1000, 9000, "P-ZERO-LINE-14000")
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    with client.acting_as(2):
        posted = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000}, {"item_id": 2, "qty_milli": 1000}],
            "whole_bill_discount_paise": 14050,
            "payments": [{"mode": "cash", "amount": 10}],
            "discount_approved_by": 1,
            "approver_pin": pin_for(1),
        }, headers={"Idempotency-Key": "whole-discount-zero-line-refusal"})
    assert posted.status_code == 400, posted.text
    assert "line 1" in posted.json()["detail"].lower(), posted.text
    assert _sale_counts(db) == before
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_before,)]


def test_whole_bill_discount_13999_posts_but_14000_is_refused(env):
    from authkit import pin_for

    client, db = env
    buy(client, 1, 2000, 10000, "P-WHOLE-DISC-13999")
    con = sqlite3.connect(db)
    con.execute("UPDATE settings SET value='No' WHERE key='round_bills_to_rupee'")
    con.commit(); con.close()
    with client.acting_as(2):
        allowed = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": 13999,
            "payments": [{"mode": "cash", "amount": 1}], "discount_approved_by": 1,
            "approver_pin": pin_for(1),
        }, headers={"Idempotency-Key": "whole-discount-13999"})
        before_refusal = _sale_counts(db)
        refused = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": 14000,
            "payments": [{"mode": "cash", "amount": 1}], "discount_approved_by": 1,
            "approver_pin": pin_for(1),
        }, headers={"Idempotency-Key": "whole-discount-14000"})
    assert allowed.status_code == 201, allowed.text
    assert sum(line["discount"] for line in allowed.json()["lines"]) == 13999
    assert allowed.json()["net_total"] == 1
    assert allowed.json()["lines"][0]["line_total"] == 1
    assert refused.status_code == 400, refused.text
    assert _sale_counts(db) == before_refusal


def test_small_line_manual_discount_cannot_round_to_zero_payable(env):
    from authkit import pin_for

    client, db = env
    con = sqlite3.connect(db)
    con.execute("UPDATE items SET sell_price=60 WHERE id=1")
    con.commit(); con.close()
    buy(client, 1, 1000, 1, "P-SMALL-LINE-9999")
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    with client.acting_as(2):
        response = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 9999}],
            "payments": [{"mode": "cash", "amount": 1}],
            "discount_approved_by": 1,
            "approver_pin": pin_for(1),
        }, headers={"Idempotency-Key": "sale-small-line-9999"})
    assert response.status_code == 400, response.text
    assert "discount" in response.json()["detail"].lower(), response.text
    assert _sale_counts(db) == before
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_before,)]


def test_explicit_zero_whole_bill_discount_matches_omission_and_negative_is_rejected(env):
    client, db = env
    buy(client, 1, 2000, 10000, "P-WHOLE-DISC-ZERO")
    implicit = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000}]})
    explicit = client.post("/api/bills/preview", json={
        "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": 0})
    assert implicit.status_code == explicit.status_code == 200
    assert explicit.json()["discount_total"] == 0
    assert explicit.json()["net_total"] == implicit.json()["net_total"]
    posted = client.post("/api/bills", json={
        "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": 0,
        "payments": [{"mode": "cash", "amount": explicit.json()["net_total"]}],
    }, headers={"Idempotency-Key": "sale-explicit-zero-discount"})
    assert posted.status_code == 201, posted.text
    assert sum(line["discount"] for line in posted.json()["lines"]) == 0
    after_post = _sale_counts(db)
    audit_after_post = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    negative = client.post("/api/bills", json={
        "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": -1,
        "payments": [{"mode": "cash", "amount": explicit.json()["net_total"]}],
    }, headers={"Idempotency-Key": "sale-negative-whole-discount"})
    assert negative.status_code == 422, negative.text
    assert _sale_counts(db) == after_post
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_after_post,)]


def test_cashier_approval_required_when_one_line_exceeds_limit_but_bill_does_not(env):
    client, db = env
    con = sqlite3.connect(db)
    con.execute("UPDATE items SET sell_price=1000 WHERE id=1")
    con.execute("UPDATE items SET sell_price=10000 WHERE id=2")
    con.commit(); con.close()
    buy(client, 1, 1000, 1, "P-ANY-LINE-10")
    buy(client, 2, 1000, 1, "P-ANY-LINE-100")
    body = {"lines": [
        {"item_id": 1, "qty_milli": 1000, "discount_bp": 2000},
        {"item_id": 2, "qty_milli": 1000},
    ]}
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    with client.acting_as(2):
        preview = client.post("/api/bills/preview", json=body)
        assert preview.status_code == 200, preview.text
        assert preview.json()["discount_total"] < 1100
        assert preview.json()["approval_required"] is True
        refused = client.post("/api/bills", json={
            **body, "payments": [{"mode": "cash", "amount": preview.json()["net_total"]}],
        }, headers={"Idempotency-Key": "sale-any-line-over-limit"})
    assert refused.status_code == 400, refused.text
    assert "approval" in refused.json()["detail"].lower(), refused.text
    assert _sale_counts(db) == before
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_before,)]


def test_cashier_discount_limit_checks_unsplit_line_when_auto_batched(env):
    client, db = env
    con = sqlite3.connect(db)
    con.execute("UPDATE items SET sell_price=1000, track_expiry=1 WHERE id=1")
    con.execute("UPDATE items SET sell_price=9000 WHERE id=2")
    con.commit(); con.close()
    buy(client, 1, 333, 1000, "P-BATCH-LIMIT-1", batch_no="LIMIT-1", expiry_date="2027-01-01")
    buy(client, 1, 333, 1000, "P-BATCH-LIMIT-2", batch_no="LIMIT-2", expiry_date="2027-02-01")
    buy(client, 1, 334, 1000, "P-BATCH-LIMIT-3", batch_no="LIMIT-3", expiry_date="2027-03-01")
    buy(client, 2, 1000, 1000, "P-BATCH-LIMIT-4")
    body = {"lines": [
        {"item_id": 1, "qty_milli": 1000, "discount_bp": 1010, "auto_batch": True},
        {"item_id": 2, "qty_milli": 1000},
    ]}
    with client.acting_as(2):
        preview = client.post("/api/bills/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert len(preview.json()["lines"]) == 4
    assert sum(line["discount"] for line in preview.json()["lines"][:3]) == 101
    assert preview.json()["approval_required"] is True, preview.text


def test_cashier_discount_limit_and_approved_high_discount(env):
    from authkit import pin_for
    client, db = env
    buy(client, 1, 5000, 10000, "P-DISC-APPROVAL")
    at_limit_lines = [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1000}]
    above_lines = [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1001}]
    with client.acting_as(2):
        at_limit = client.post("/api/bills/preview", json={"lines": at_limit_lines})
        above = client.post("/api/bills/preview", json={"lines": above_lines})
        combined = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 500}],
                                                              "whole_bill_discount_paise": 701})
        assert above.json()["net_total"] == 12600
        before = _sale_counts(db); audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
        refused = client.post("/api/bills", json={"lines": above_lines,
             "payments": [{"mode": "cash", "amount": above.json()["net_total"]}]}, headers={"Idempotency-Key": "sale-discount-no-approval"})
        after = _sale_counts(db); audit_after = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
        approved = client.post("/api/bills", json={"lines": above_lines,
             "payments": [{"mode": "cash", "amount": above.json()["net_total"]}], "discount_approved_by": 1,
             "approver_pin": pin_for(1)}, headers={"Idempotency-Key": "sale-discount-approved"})
    assert at_limit.status_code == 200 and at_limit.json()["approval_required"] is False, at_limit.text
    assert above.status_code == 200 and above.json()["approval_required"] is True, above.text
    assert combined.status_code == 200 and combined.json()["discount_total"] == 1401, combined.text
    assert combined.json()["approval_required"] is True
    assert refused.status_code == 400 and "approval" in refused.json()["detail"].lower(), refused.text
    assert after == before and audit_after == audit_before
    assert approved.status_code == 201, approved.text
    audit_rows = q(db, "SELECT action, reference, amount, details FROM audit_log WHERE action='bill_discount_approved'")
    assert len(audit_rows) == 1
    action, reference, amount, details = audit_rows[0]
    assert action == "bill_discount_approved" and reference == approved.json()["invoice_no"] and amount == 1401
    assert json.loads(details) == {"approved_by": 1, "cashier_id": 2, "discount_paise": 1401}


def test_whole_bill_discount_allocates_uneven_mixed_rate_lines(env):
    client, db = env
    buy(client, 3, 1000, 18000, "P-MIXED-DISC-5")
    buy(client, 4, 2000, 2000, "P-MIXED-DISC-18")
    body = {"lines": [{"item_id": 3, "qty_milli": 1000}, {"item_id": 4, "qty_milli": 2000}],
            "whole_bill_discount_paise": 1400}
    preview = client.post("/api/bills/preview", json=body)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert [line["whole_bill_discount_paise"] for line in data["lines"]] == [1100, 300]
    assert data["discount_total"] == 1400
    assert (data["lines"][0]["gst_rate_bp"], data["lines"][0]["cgst"], data["lines"][0]["sgst"]) == (500, 498, 498)
    assert (data["lines"][1]["gst_rate_bp"], data["lines"][1]["cgst"], data["lines"][1]["sgst"]) == (1800, 435, 435)
    assert sum(line["line_total"] for line in data["lines"]) + data["round_off"] == data["net_total"]


def test_discount_absolute_limit_cannot_be_approved(env):
    from authkit import pin_for
    client, db = env
    buy(client, 1, 1000, 10000, "P-DISC-ABSOLUTE")
    con = sqlite3.connect(db); con.execute("UPDATE settings SET value='No' WHERE key='round_bills_to_rupee'"); con.commit(); con.close()
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    with client.acting_as(2):
        refused = client.post("/api/bills", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 10000}],
             "payments": [{"mode": "cash", "amount": 1}], "discount_approved_by": 1, "approver_pin": pin_for(1)},
             headers={"Idempotency-Key": "sale-discount-100-percent"})
        maximum = client.post("/api/bills", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 9999}],
             "payments": [{"mode": "cash", "amount": 1}], "discount_approved_by": 1, "approver_pin": pin_for(1)},
             headers={"Idempotency-Key": "sale-discount-99-99-percent"})
    assert refused.status_code == 400, refused.text
    assert "discount" in refused.json()["detail"].lower()
    assert maximum.status_code == 201, maximum.text
    assert maximum.json()["lines"][0]["discount"] == 13999
    assert maximum.json()["net_total"] == 1
    assert _sale_counts(db)["bills"] == before["bills"] + 1


def test_configured_manual_discount_maximum_is_enforced_even_with_approval(env):
    from authkit import pin_for

    client, db = env
    buy(client, 1, 2000, 10000, "P-DISC-MAX-SETTING")
    con = sqlite3.connect(db)
    con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('discount_max_bp','500')")
    con.commit(); con.close()
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    sale_audit_before = q(db, "SELECT COUNT(*) FROM audit_log WHERE action='sale'")[0][0]
    with client.acting_as(2):
        too_high = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 501}],
            "payments": [{"mode": "cash", "amount": 13299}],
            "discount_approved_by": 1, "approver_pin": pin_for(1),
        }, headers={"Idempotency-Key": "sale-discount-max-501"})
        after_refusal = _sale_counts(db)
        audit_after_refusal = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
        at_max = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 500}],
            "payments": [{"mode": "cash", "amount": 13300}],
        }, headers={"Idempotency-Key": "sale-discount-max-500"})
    assert too_high.status_code == 400, too_high.text
    assert "discount" in too_high.json()["detail"].lower(), too_high.text
    assert after_refusal == before
    assert audit_after_refusal == audit_before
    assert _sale_counts(db)["bills"] == before["bills"] + 1
    assert at_max.status_code == 201, at_max.text
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='bill_discount_approved'") == [(0,)]
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='sale'")[0][0] == sale_audit_before + 1


def test_discount_approval_refuses_cashier_approver_and_wrong_pin(env):
    client, db = env
    buy(client, 1, 1000, 10000, "P-DISC-WRONG-APPROVER")
    preview = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1100}]})
    amount = preview.json()["net_total"]
    body = {"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1100}], "payments": [{"mode": "cash", "amount": amount}]}
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    with client.acting_as(2):
        cashier_approver = client.post("/api/bills", json={**body, "discount_approved_by": 2}, headers={"Idempotency-Key": "sale-discount-cashier-approver"})
        missing_pin = client.post("/api/bills", json={**body, "discount_approved_by": 1}, headers={"Idempotency-Key": "sale-discount-missing-pin"})
        wrong_pin = client.post("/api/bills", json={**body, "discount_approved_by": 1, "approver_pin": "000000"}, headers={"Idempotency-Key": "sale-discount-wrong-pin"})
    assert cashier_approver.status_code == 403, cashier_approver.text
    assert missing_pin.status_code == 403, missing_pin.text
    assert wrong_pin.status_code == 403, wrong_pin.text
    assert _sale_counts(db) == before
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_before,)]


def test_discount_setting_changes_cashier_approval_boundary(env):
    client, db = env
    con = sqlite3.connect(db)
    con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('discount_cashier_limit_bp','500')")
    con.commit(); con.close()
    with client.acting_as(2):
        at_limit = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 500}]})
        over_limit = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 501}]})
    assert at_limit.status_code == 200 and at_limit.json()["approval_required"] is False, at_limit.text
    assert over_limit.status_code == 200 and over_limit.json()["approval_required"] is True, over_limit.text


def test_negative_discount_is_rejected_as_unprocessable(env):
    client, _db = env
    response = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": -1}]})
    assert response.status_code == 422, response.text


def test_approved_discount_replay_ignores_a_changed_pin(env):
    from authkit import pin_for
    client, db = env
    buy(client, 1, 1000, 10000, "P-DISC-PIN-REPLAY")
    preview = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1100}]})
    body = {"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1100}],
            "payments": [{"mode": "cash", "amount": preview.json()["net_total"]}],
            "discount_approved_by": 1, "approver_pin": pin_for(1)}
    key = {"Idempotency-Key": "sale-discount-pin-replay"}
    with client.acting_as(2):
        first = client.post("/api/bills", json=body, headers=key)
        body["approver_pin"] = "not-the-original-pin"
        replay = client.post("/api/bills", json=body, headers=key)
    assert first.status_code == 201, first.text
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    assert _sale_counts(db)["bills"] == 1


def test_sale_key_conflicts_when_whole_bill_discount_changes(env):
    client, db = env
    buy(client, 1, 2000, 10000, "P-DISC-IDEM-WHOLE")
    key = {"Idempotency-Key": "sale-idem-whole-discount"}
    with client.acting_as(2):
        first = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": 100,
            "payments": [{"mode": "cash", "amount": 13900}],
        }, headers=key)
        changed = client.post("/api/bills", json={
            "lines": [{"item_id": 1, "qty_milli": 1000}], "whole_bill_discount_paise": 200,
            "payments": [{"mode": "cash", "amount": 13900}],
        }, headers=key)
    after_first = _sale_counts(db)
    audit_after_first = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    assert first.status_code == 201, first.text
    assert changed.status_code == 409, changed.text
    assert after_first["bills"] == 1 and _sale_counts(db) == after_first
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_after_first,)]


def test_sale_key_conflicts_when_discount_approver_changes(env):
    from authkit import pin_for

    client, db = env
    buy(client, 1, 2000, 10000, "P-DISC-IDEM-APPROVER")
    key = {"Idempotency-Key": "sale-idem-discount-approver"}
    body = {
        "lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1100}],
        "payments": [{"mode": "cash", "amount": 12500}],
    }
    with client.acting_as(2):
        first = client.post("/api/bills", json={
            **body, "discount_approved_by": 1, "approver_pin": pin_for(1),
        }, headers=key)
        changed = client.post("/api/bills", json={
            **body, "discount_approved_by": 4, "approver_pin": pin_for(4),
        }, headers=key)
    after_first = _sale_counts(db)
    audit_after_first = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    assert first.status_code == 201, first.text
    assert changed.status_code == 409, changed.text
    assert after_first["bills"] == 1 and _sale_counts(db) == after_first
    assert q(db, "SELECT COUNT(*) FROM audit_log") == [(audit_after_first,)]


@pytest.mark.parametrize(("user_id", "role"), [(1, "owner"), (4, "manager")])
def test_owner_and_manager_can_post_eleven_percent_discount_without_second_approver(env, user_id, role):
    client, db = env
    buy(client, 1, 1000, 10000, f"P-DISC-{role.upper()}")
    lines = [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1100}]
    with client.acting_as(user_id):
        preview = client.post("/api/bills/preview", json={"lines": lines})
        assert preview.status_code == 200, preview.text
        assert preview.json()["approval_required"] is False, preview.text
        posted = client.post("/api/bills", json={"lines": lines,
            "payments": [{"mode": "cash", "amount": preview.json()["net_total"]}]},
            headers={"Idempotency-Key": f"sale-discount-{role}-self"})
    assert posted.status_code == 201, posted.text
    audit_row = q(db, "SELECT user_id, action, details FROM audit_log WHERE action='bill_discount_approved'")
    assert len(audit_row) == 1
    actor, action, details = audit_row[0]
    assert actor == user_id and action == "bill_discount_approved"
    assert json.loads(details)["approved_by"] == user_id


@pytest.mark.parametrize("configured_limit", [None, "malformed"])
def test_missing_or_malformed_cashier_discount_limit_fails_closed_to_ten_percent(env, configured_limit):
    client, db = env
    con = sqlite3.connect(db)
    if configured_limit is None:
        con.execute("DELETE FROM settings WHERE key='discount_cashier_limit_bp'")
    else:
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('discount_cashier_limit_bp','malformed')")
    con.commit(); con.close()
    with client.acting_as(2):
        at_limit = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1000}]})
        above_limit = client.post("/api/bills/preview", json={"lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1001}]})
    assert at_limit.status_code == 200 and at_limit.json()["approval_required"] is False, at_limit.text
    assert above_limit.status_code == 200 and above_limit.json()["approval_required"] is True, above_limit.text


def test_mixed_sale_atomic_failure_rolls_back_entire_sale(env):
    from authkit import pin_for

    client, db = env
    buy(client, 1, 2000, 10000, "P-SALE-ATOMIC-FAIL")
    body = {
        "lines": [{"item_id": 1, "qty_milli": 1000, "discount_bp": 1100}],
        "payments": [{"mode": "cash", "amount": 12500}],
        "discount_approved_by": 1,
        "approver_pin": pin_for(1),
    }
    with client.acting_as(2):
        control = client.post("/api/bills", json=body, headers={"Idempotency-Key": "sale-atomic-control"})
    assert control.status_code == 201, control.text
    before = _sale_counts(db)
    audit_before = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    discount_audit_before = q(db, "SELECT COUNT(*) FROM audit_log WHERE action='bill_discount_approved'")[0][0]
    assert discount_audit_before == 1
    con = sqlite3.connect(db)
    con.execute("CREATE TRIGGER fail_sale_idempotency BEFORE INSERT ON idempotency_keys WHEN NEW.endpoint='POST /api/bills' BEGIN SELECT RAISE(ABORT,'forced sale finish failure'); END")
    con.commit(); con.close()
    with client.acting_as(2):
        response = client.post("/api/bills", json=body, headers={"Idempotency-Key": "sale-atomic-rollback"})
    assert response.status_code == 400, response.text
    assert "forced sale finish failure" in response.json()["detail"], response.text
    assert _sale_counts(db) == before
    assert q(db, "SELECT COUNT(*) FROM audit_log")[0][0] == audit_before
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='bill_discount_approved'")[0][0] == discount_audit_before
