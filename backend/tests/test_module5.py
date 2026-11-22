"""Module 5: sales billing core. Every test uses a throwaway database built from schema.sql."""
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
    from authkit import authed_client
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
def test_split_payment_with_change_on_the_cash_part(env):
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
    assert q(db, "SELECT balance FROM customer_balance WHERE customer_id=1") == [(32000,)]
    assert_books_ok(client, db)


def test_payment_rules(env):
    client, db = env
    buy(client, 3, 10000, 18900, "T1")
    one = [{"item_id": 3, "qty_milli": 1000}]
    assert sale(client, one, [{"mode": "credit", "amount": 22000}]).status_code == 400          # credit needs a customer
    assert sale(client, one, [{"mode": "cash", "amount": 21999}]).status_code == 400            # short
    assert sale(client, one, [{"mode": "cash", "amount": 22001}]).status_code == 400            # over
    assert sale(client, one, [{"mode": "cash", "amount": 11000}, {"mode": "cash", "amount": 11000}]).status_code == 422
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
