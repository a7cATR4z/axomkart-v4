"""Purchase returns (prompt-pack C3). Every test uses a throwaway database built from schema.sql.

The schema has NO triggers on purchase_returns / purchase_return_lines (no over-return guard, no immutability, no
header-equals-lines check), so these tests are the only protection for those rules. The pure maths tests need no FastAPI.
"""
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

from app.services.purchase_returns import return_line_amounts  # noqa: E402

SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Viewer','viewer'),(4,'Manager','manager');
INSERT INTO users(id,name,role,active) VALUES (5,'Gone','cashier',0);
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15),(2,'SUP002','Other supplier','18',0);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (1,'DAL','Dal loose','kg',14000,0,1);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (2,'TEA','Tea Gold','Pack',22000,500,0);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (3,'BISC','Biscuit','Pack',3000,1800,0);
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


def buy(client, lines, *, mode="cash", supply="intra", bill_no="B1", supplier_id=1):
    """A real, posted purchase, so stock, value and the Inventory ledger move together."""
    body = {"supplier_id": supplier_id, "bill_no": bill_no, "bill_date": "2026-11-01", "supply_type": supply,
            "payment_mode": mode, "lines": lines}
    created = client.post("/api/purchases", json=body)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
    posted = client.post(f"/api/purchases/{pid}/post", json={"user_id": 1})
    assert posted.status_code == 200, posted.text
    return posted.json()


def tea(qty=4000, cost=18900):
    return {"item_id": 2, "qty_milli": qty, "unit_cost": cost}      # 5% GST from the item


def dal(qty=10000, cost=10000):
    return {"item_id": 1, "qty_milli": qty, "unit_cost": cost}      # 0% GST


def pret(client, purchase, qtys, mode="cash", *, idempotency_key=None, **over):
    """qtys = {line_no: qty_milli}; line_no counts from 1 in purchase order."""
    lines = [{"purchase_line_id": purchase["lines"][n - 1]["id"], "qty_milli": v} for n, v in qtys.items()]
    body = {"purchase_id": purchase["id"], "cashier_id": 2, "settlement_mode": mode, "lines": lines}
    body.update(over)
    return client.post("/api/purchase-returns", json=body,
                       headers={"Idempotency-Key": idempotency_key or f"pret-{uuid4()}"})


def rjournal(db_path, return_id):
    rows = q(db_path, "SELECT a.code, SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                      "JOIN accounts a ON a.id=l.account_id WHERE e.source_type='purchase_return' AND e.source_ref=? GROUP BY a.code",
             (str(return_id),))
    return {code: (dr, cr) for code, dr, cr in rows}


def assert_books_ok(client):
    recon = client.get("/api/stock/reconciliation").json()
    assert recon["difference"] == 0 and recon["unbalanced_entries"] == [] and recon["ok"] is True, recon


def snapshot(db_path):
    """Everything a failed return must leave untouched (including the document number)."""
    counts = tuple(q(db_path, f"SELECT COUNT(*) FROM {t}")[0][0]
                   for t in ("purchase_returns", "purchase_return_lines", "stock_movements", "journal_entries", "journal_lines"))
    return counts + (q(db_path, "SELECT COALESCE(SUM(next_number),0) FROM document_sequences WHERE document_type='purchase_return'")[0][0],)


# ---------- the return maths (no FastAPI needed) ----------
def _line(taxable, cgst, sgst, igst=0):
    return {"taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": igst}


def _zero_prior():
    return {"qty": 0, "taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}


def test_full_return_equals_the_saved_line_exactly():
    line = _line(75600, 1890, 1890)
    amounts = return_line_amounts(4000, line, _zero_prior(), 4000)
    assert amounts == {"taxable": 75600, "cgst": 1890, "sgst": 1890, "igst": 0, "total": 79380}


def test_partial_return_is_the_saved_share_rounded_half_up():
    line = _line(75600, 1890, 1890)
    # 1/4 of 1890 is 472.5 paise: half-up gives 473 on each side.
    amounts = return_line_amounts(4000, line, _zero_prior(), 1000)
    assert amounts == {"taxable": 18900, "cgst": 473, "sgst": 473, "igst": 0, "total": 19846}


def test_inter_state_line_returns_igst_only():
    line = _line(100000, 0, 0, 5000)
    amounts = return_line_amounts(2000, line, _zero_prior(), 1000)
    assert amounts == {"taxable": 50000, "cgst": 0, "sgst": 0, "igst": 2500, "total": 52500}


def _compositions(n):
    if n == 0:
        yield []
        return
    for first in range(1, n + 1):
        for rest in _compositions(n - first):
            yield [first] + rest


def test_any_way_of_returning_a_line_adds_up_to_the_line_and_never_goes_negative():
    """Every split of every small line: no piece is negative, the running total never passes the line, the last piece closes it."""
    for sold in range(1, 7):
        for taxable in (0, 1, 2, 3, 7, 12, 99):
            for cgst in (0, 1, 3):
                line = _line(taxable, cgst, cgst)
                for parts in _compositions(sold):
                    prior = _zero_prior()
                    for part in parts:
                        piece = return_line_amounts(sold, line, prior, part)
                        assert min(piece["taxable"], piece["cgst"], piece["sgst"], piece["igst"]) >= 0, (sold, line, parts)
                        assert piece["total"] == piece["taxable"] + piece["cgst"] + piece["sgst"] + piece["igst"]
                        prior = {"qty": prior["qty"] + part, **{k: prior[k] + piece[k] for k in ("taxable", "cgst", "sgst", "igst")}}
                        assert all(prior[k] <= line[k] for k in ("taxable", "cgst", "sgst", "igst")), (sold, line, parts)
                    assert {k: prior[k] for k in ("taxable", "cgst", "sgst", "igst")} == line, (sold, line, parts)


# ---------- posting a return ----------
def test_cash_purchase_returned_in_full_in_cash(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")                       # 4 tea at Rs 189.00 + 5% = Rs 793.80
    assert p["total"] == 79380
    r = pret(client, p, {1: 4000}, "cash", reason="  Damaged in transit ")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["return_no"] == "PR-1" and body["status"] == "posted" and body["reason"] == "Damaged in transit"
    assert (body["purchase_id"], body["supplier_id"], body["settlement_mode"], body["cashier_id"]) == (p["id"], 1, "cash", 2)
    assert (body["taxable"], body["cgst"], body["sgst"], body["igst"], body["total"]) == (75600, 1890, 1890, 0, 79380)
    assert len(body["lines"]) == 1 and body["lines"][0]["purchase_line_id"] == p["lines"][0]["id"]
    assert body["lines"][0]["qty_milli"] == 4000 and body["lines"][0]["item_id"] == 2
    assert client.get("/api/stock/2").json()["qty_milli"] == 0
    assert client.get("/api/stock/2").json()["value_paise"] == 0
    # Dr Cash (total); Cr Inventory (taxable), Input CGST, Input SGST.
    assert rjournal(db, body["id"]) == {"1000": (79380, 0), "1100": (0, 75600), "1201": (0, 1890), "1202": (0, 1890)}
    assert q(db, "SELECT qty_change_milli, value_change, reason, ref_table, ref_id FROM stock_movements WHERE reason='purchase_return'") \
        == [(-4000, -75600, "purchase_return", "purchase_returns", body["id"])]
    assert_books_ok(client)
    assert client.get(f"/api/purchases/{p['id']}").json() == p          # the original purchase is untouched


def test_partial_returns_add_up_to_the_original_line(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    first = pret(client, p, {1: 1000}).json()
    second = pret(client, p, {1: 1000}).json()
    assert (first["taxable"], first["cgst"], first["sgst"], first["total"]) == (18900, 473, 473, 19846)
    assert (second["taxable"], second["cgst"], second["sgst"], second["total"]) == (18900, 473, 473, 19846)
    last = pret(client, p, {1: 2000}).json()                     # brings the line fully back: takes the remainder
    assert (last["taxable"], last["cgst"], last["sgst"], last["total"]) == (37800, 944, 944, 39688)
    assert [first["return_no"], second["return_no"], last["return_no"]] == ["PR-1", "PR-2", "PR-3"]
    assert q(db, "SELECT SUM(taxable), SUM(cgst), SUM(sgst), SUM(taxable+cgst+sgst+igst) FROM purchase_return_lines") \
        == [(75600, 1890, 1890, 79380)]
    assert client.get("/api/stock/2").json()["qty_milli"] == 0
    assert_books_ok(client)
    assert pret(client, p, {1: 1000}).status_code == 400          # nothing is left to return


def test_credit_purchase_returned_by_credit_adjust_reduces_what_we_owe(env):
    client, db = env
    p = buy(client, [tea(2000, 50000)], mode="credit")          # Rs 1,050.00 owed
    assert client.get("/api/payables/balances/1").json()["balance"] == 105000
    r = pret(client, p, {1: 2000}, "credit_adjust")
    assert r.status_code == 201, r.text
    assert client.get("/api/payables/balances/1").json()["balance"] == 0
    outstanding = [row for row in client.get("/api/payables/outstanding?supplier_id=1").json() if row["purchase_id"] == p["id"]][0]
    assert outstanding["credit_adjusted"] == 105000 and outstanding["outstanding"] == 0
    assert rjournal(db, r.json()["id"]) == {"2000": (105000, 0), "1100": (0, 100000), "1201": (0, 2500), "1202": (0, 2500)}
    assert q(db, "SELECT a.code, l.party_type, l.party_id FROM journal_lines l JOIN accounts a ON a.id=l.account_id "
                 "JOIN journal_entries e ON e.id=l.entry_id WHERE e.source_type='purchase_return' AND a.code='2000'") \
        == [("2000", "supplier", 1)]
    # The Supplier Payables ledger agrees with the supplier balance view.
    assert q(db, "SELECT SUM(l.credit - l.debit) FROM journal_lines l JOIN accounts a ON a.id=l.account_id "
                 "JOIN journal_entries e ON e.id=l.entry_id WHERE a.code='2000' AND e.status='posted'") == [(0,)]
    assert_books_ok(client)


def test_inter_state_purchase_returns_input_igst(env):
    client, db = env
    p = buy(client, [tea(2000, 50000)], mode="bank", supply="inter")
    assert (p["cgst"], p["sgst"], p["igst"]) == (0, 0, 5000)
    r = pret(client, p, {1: 1000}, "bank")
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["taxable"], body["cgst"], body["sgst"], body["igst"], body["total"]) == (50000, 0, 0, 2500, 52500)
    assert rjournal(db, body["id"]) == {"1010": (52500, 0), "1100": (0, 50000), "1203": (0, 2500)}
    assert_books_ok(client)


@pytest.mark.parametrize("first_cost, second_cost, expected", [
    # Stock on hand is 20 kg worth Rs 2,200 (average Rs 110.00). 5 kg of the second bill goes back: stock leaves at the
    # average (Rs 550.00), the supplier refunds the bill's own price, and the gap goes to Purchase Price Variance (5700).
    (10000, 12000, {"1000": (60000, 0), "1100": (0, 55000), "5700": (0, 5000)}),
    (12000, 10000, {"1000": (50000, 0), "1100": (0, 55000), "5700": (5000, 0)}),
])
def test_stock_leaves_at_weighted_average_and_the_price_gap_goes_to_variance(env, first_cost, second_cost, expected):
    client, db = env
    buy(client, [dal(10000, first_cost)], bill_no="A")
    second = buy(client, [dal(10000, second_cost)], bill_no="B")
    r = pret(client, second, {1: 5000}, "cash")
    assert r.status_code == 201, r.text
    assert rjournal(db, r.json()["id"]) == expected
    stock = client.get("/api/stock/1").json()
    assert (stock["qty_milli"], stock["value_paise"]) == (15000, 165000)
    assert_books_ok(client)


def test_return_comes_out_of_the_purchase_batch(env):
    client, db = env
    p = buy(client, [{**tea(2000, 10000), "batch_no": "L1", "expiry_date": "2027-06-30"}], mode="cash")
    buy(client, [{**tea(1000, 10000), "batch_no": "L2", "expiry_date": "2027-09-30"}], mode="cash", bill_no="B2")
    assert pret(client, p, {1: 2000}).status_code == 201
    assert q(db, "SELECT batch_no, qty_milli FROM batch_stock ORDER BY batch_no") == [("L1", 0), ("L2", 1000)]
    assert q(db, "SELECT b.batch_no FROM stock_movements m JOIN item_batches b ON b.id=m.batch_id WHERE m.reason='purchase_return'") == [("L1",)]
    assert_books_ok(client)


def test_two_lines_of_the_same_item_are_valued_one_after_the_other(env):
    client, db = env
    # 2 kg worth Rs 240.01 on one bill. The first line leaves at half the value, 12000.5 -> 12001; the second takes
    # what is left (12000). Valuing both against the starting figure would take 24002 and leave the stock at -1.
    p = buy(client, [dal(1000, 10001), dal(1000, 14000)], mode="cash")
    r = pret(client, p, {1: 1000, 2: 1000}, "cash")
    assert r.status_code == 201, r.text
    stock = client.get("/api/stock/1").json()
    assert (stock["qty_milli"], stock["value_paise"]) == (0, 0)
    assert rjournal(db, r.json()["id"]) == {"1000": (24001, 0), "1100": (0, 24001)}
    assert_books_ok(client)


def test_returning_a_free_line_moves_the_stock_and_needs_no_journal(env):
    client, db = env
    p = buy(client, [tea(1000, 10000), dal(1000, 0)], mode="cash")          # the dal came free with the tea
    r = pret(client, p, {2: 1000}, "cash")
    assert r.status_code == 201, r.text
    assert r.json()["total"] == 0 and client.get("/api/stock/1").json()["qty_milli"] == 0
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='purchase_return'") == [(0,)]
    assert_books_ok(client)


def test_inactive_supplier_and_item_can_still_be_returned(env):
    client, db = env
    p = buy(client, [tea(1000, 10000)], mode="cash")
    assert client.post("/api/items/2/deactivate").status_code == 200
    assert client.post("/api/suppliers/1/deactivate").status_code == 200
    assert pret(client, p, {1: 1000}).status_code == 201


# ---------- which settlement is allowed ----------
# Settlement mode is how the SUPPLIER refunds, not how we paid. Cash, UPI and bank work on every purchase.
REFUND_ACCOUNT = {"cash": "1000", "upi": "1010", "bank": "1010"}


@pytest.mark.parametrize("purchase_mode", ["cash", "upi", "card", "bank", "credit"])
@pytest.mark.parametrize("settlement", ["cash", "upi", "bank"])
def test_cash_upi_or_bank_refund_is_allowed_whatever_the_purchase_payment_mode(env, purchase_mode, settlement):
    client, db = env
    p = buy(client, [tea(1000, 10000)], mode=purchase_mode)               # Rs 105.00 with 5% GST
    r = pret(client, p, {1: 1000}, settlement)
    assert r.status_code == 201, r.text
    assert r.json()["settlement_mode"] == settlement
    assert rjournal(db, r.json()["id"]) == {REFUND_ACCOUNT[settlement]: (10500, 0), "1100": (0, 10000), "1201": (0, 250), "1202": (0, 250)}
    assert_books_ok(client)


@pytest.mark.parametrize("purchase_mode", ["cash", "upi", "card", "bank"])
def test_credit_adjust_needs_a_credit_purchase(env, purchase_mode):
    """Frozen-schema limitation: no supplier credit note against a cash/UPI/card/bank purchase."""
    client, db = env
    p = buy(client, [tea(1000, 10000)], mode=purchase_mode)
    before = snapshot(db)
    r = pret(client, p, {1: 1000}, "credit_adjust")
    assert r.status_code == 400 and "only possible on a credit purchase" in r.json()["detail"], r.text
    assert snapshot(db) == before


def test_credit_adjust_on_a_non_credit_purchase_is_refused_even_for_a_free_line(env):
    client, db = env
    p = buy(client, [tea(1000, 10000), dal(1000, 0)], mode="cash")
    before = snapshot(db)
    assert pret(client, p, {2: 1000}, "credit_adjust").status_code == 400
    assert snapshot(db) == before


def supplier_payment(client, body):
    return client.post("/api/supplier-payments", json=body, headers={"Idempotency-Key": f"purchase-return-{uuid4()}"})


def _pay_in_full(client, purchase):
    pay = supplier_payment(client, {"supplier_id": purchase["supplier_id"], "amount": purchase["total"], "mode": "upi",
                                    "cashier_id": 2, "allocations": [{"purchase_id": purchase["id"], "amount": purchase["total"]}]})
    assert pay.status_code == 201, pay.text


@pytest.mark.parametrize("settlement", ["cash", "upi", "bank"])
def test_fully_paid_credit_purchase_is_returned_by_a_cash_upi_or_bank_refund(env, settlement):
    client, db = env
    p = buy(client, [tea(2000, 50000)], mode="credit")                      # Rs 1,050.00
    _pay_in_full(client, p)
    assert client.get("/api/payables/balances/1").json()["balance"] == 0
    r = pret(client, p, {1: 2000}, settlement)
    assert r.status_code == 201, r.text
    assert rjournal(db, r.json()["id"]) == {REFUND_ACCOUNT[settlement]: (105000, 0), "1100": (0, 100000), "1201": (0, 2500), "1202": (0, 2500)}
    # Nothing was owed, so Supplier Payables and the purchase's outstanding are untouched.
    assert client.get("/api/payables/balances/1").json()["balance"] == 0
    row = [x for x in client.get("/api/payables/outstanding?supplier_id=1").json() if x["purchase_id"] == p["id"]]
    assert all(x["credit_adjusted"] == 0 for x in row)
    assert client.get("/api/stock/2").json()["qty_milli"] == 0
    assert_books_ok(client)


def test_fully_paid_credit_purchase_cannot_be_credit_adjusted(env):
    client, db = env
    p = buy(client, [tea(2000, 50000)], mode="credit")
    _pay_in_full(client, p)
    before = snapshot(db)
    r = pret(client, p, {1: 1000}, "credit_adjust")
    assert r.status_code == 400 and "still owed" in r.json()["detail"], r.text
    assert snapshot(db) == before


def test_cash_refund_on_a_partly_unpaid_credit_purchase_leaves_the_outstanding_unchanged(env):
    """Owner decision 2 permits this. The refund does not reduce what is owed; use credit_adjust for the unpaid part."""
    client, db = env
    p = buy(client, [dal(10000, 10000)], mode="credit")                     # Rs 1,000.00 owed
    assert supplier_payment(client, {"supplier_id": 1, "amount": 60000, "mode": "upi", "cashier_id": 2,
                                     "allocations": [{"purchase_id": p["id"], "amount": 60000}]}).status_code == 201
    assert pret(client, p, {1: 2000}, "cash").status_code == 201
    row = [x for x in client.get("/api/payables/outstanding?supplier_id=1").json() if x["purchase_id"] == p["id"]][0]
    assert row["outstanding"] == 40000 and row["credit_adjusted"] == 0
    assert_books_ok(client)


# ---------- credit_adjust against what is still owed ----------
def test_credit_adjust_cannot_exceed_what_is_still_owed_on_the_purchase(env):
    client, db = env
    p = buy(client, [dal(10000, 10000)], mode="credit")                 # Rs 1,000.00 owed
    pay = supplier_payment(client, {"supplier_id": 1, "amount": 60000, "mode": "upi", "cashier_id": 2,
                                    "allocations": [{"purchase_id": p["id"], "amount": 60000}]})
    assert pay.status_code == 201, pay.text                              # Rs 400.00 still owed
    before = snapshot(db)
    assert pret(client, p, {1: 5000}, "credit_adjust").status_code == 400   # would credit Rs 500.00
    assert snapshot(db) == before
    ok = pret(client, p, {1: 4000}, "credit_adjust")                     # Rs 400.00 exactly
    assert ok.status_code == 201, ok.text
    assert pret(client, p, {1: 1000}, "credit_adjust").status_code == 400   # nothing owed any more
    cash = pret(client, p, {1: 1000}, "cash")                            # the rest goes back as a cash refund instead
    assert cash.status_code == 201, cash.text
    assert_books_ok(client)


def test_later_payment_allocation_respects_an_earlier_credit_adjust_return(env):
    client, db = env
    p = buy(client, [tea(2000, 50000)], mode="credit")                  # Rs 1,050.00
    assert pret(client, p, {1: 1000}, "credit_adjust").status_code == 201   # Rs 525.00 credited
    pay = {"supplier_id": 1, "amount": 105000, "mode": "upi", "cashier_id": 2}
    assert supplier_payment(client, {**pay, "allocations": [{"purchase_id": p["id"], "amount": 52501}]}).status_code == 400
    assert supplier_payment(client, {**pay, "allocations": [{"purchase_id": p["id"], "amount": 52500}]}).status_code == 201


# ---------- rejections: each leaves nothing behind ----------
def test_unknown_and_draft_purchases_cannot_be_returned(env):
    client, db = env
    assert client.post("/api/purchase-returns", json={"purchase_id": 999, "cashier_id": 2, "settlement_mode": "cash",
                                                      "lines": [{"purchase_line_id": 1, "qty_milli": 1000}]},
                       headers={"Idempotency-Key": "pret-unknown-purchase"}).status_code == 404
    draft = client.post("/api/purchases", json={"supplier_id": 1, "bill_no": "D1", "bill_date": "2026-11-01", "supply_type": "intra",
                                                "payment_mode": "cash", "lines": [tea(1000, 10000)]}).json()
    before = snapshot(db)
    assert pret(client, draft, {1: 1000}).status_code == 400
    assert snapshot(db) == before


def test_cannot_return_more_than_was_bought_in_one_request_or_across_requests(env):
    """The schema has no over-return trigger. Other tea is on the shelf, so only the per-line limit can refuse these."""
    client, db = env
    buy(client, [tea()], mode="cash", bill_no="OTHER")                      # 4 more tea on hand from another bill
    p = buy(client, [tea()], mode="cash", bill_no="B1")
    before = snapshot(db)
    one = pret(client, p, {1: 5000})
    assert one.status_code == 400 and "left to return" in one.json()["detail"], one.text
    assert snapshot(db) == before
    assert pret(client, p, {1: 3000}).status_code == 201
    over = pret(client, p, {1: 2000})
    assert over.status_code == 400 and "only 1000 milli-units are left to return" in over.json()["detail"], over.text
    assert pret(client, p, {1: 1000}).status_code == 201
    done = pret(client, p, {1: 1000})                                       # the line is fully back
    assert done.status_code == 400 and "only 0 milli-units are left to return" in done.json()["detail"], done.text
    assert client.get("/api/stock/2").json()["qty_milli"] == 4000           # only the other bill's tea remains
    assert_books_ok(client)


def test_whole_units_only_for_items_that_do_not_allow_fractions(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    before = snapshot(db)
    r = pret(client, p, {1: 1500})
    assert r.status_code == 400 and "whole units only" in r.json()["detail"], r.text
    assert snapshot(db) == before
    d = buy(client, [dal()], mode="cash", bill_no="B2")
    assert pret(client, d, {1: 1500}).status_code == 201                   # loose dal may be returned in fractions


def test_a_line_of_another_purchase_is_refused(env):
    client, db = env
    a = buy(client, [tea()], mode="cash", bill_no="A")
    b = buy(client, [tea()], mode="cash", bill_no="B")
    before = snapshot(db)
    r = client.post("/api/purchase-returns", json={"purchase_id": a["id"], "cashier_id": 2, "settlement_mode": "cash",
                                                   "lines": [{"purchase_line_id": b["lines"][0]["id"], "qty_milli": 1000}]},
                    headers={"Idempotency-Key": "pret-wrong-line"})
    assert r.status_code == 400
    assert client.post("/api/purchase-returns", json={"purchase_id": a["id"], "cashier_id": 2, "settlement_mode": "cash",
                                                      "lines": [{"purchase_line_id": 9999, "qty_milli": 1000}]},
                       headers={"Idempotency-Key": "pret-unknown-line"}).status_code == 400
    assert snapshot(db) == before


def test_cannot_return_stock_that_has_already_gone(env):
    client, db = env
    p = buy(client, [dal()], mode="cash")
    con = sqlite3.connect(db)
    con.execute("INSERT INTO stock_movements(item_id, moved_at, qty_change_milli, value_change, reason) "
                "VALUES (1, '2026-11-02 10:00:00', -8000, -80000, 'sale')")
    con.commit()
    con.close()
    before = snapshot(db)
    r = pret(client, p, {1: 5000})                                         # only 2 kg are left
    assert r.status_code == 400 and "Insufficient stock" in r.json()["detail"]
    assert snapshot(db) == before
    assert pret(client, p, {1: 2000}).status_code == 201


def test_negative_stock_override_does_not_apply_to_returns(env):
    """max_negative_milli is 5000 by default (manager override for sales); a return never uses it."""
    client, db = env
    assert q(db, "SELECT value FROM settings WHERE key='max_negative_milli'") == [("5000",)]
    p = buy(client, [dal(2000, 10000)], mode="cash")
    con = sqlite3.connect(db)
    con.execute("INSERT INTO stock_movements(item_id, moved_at, qty_change_milli, value_change, reason) "
                "VALUES (1, '2026-11-02 10:00:00', -1500, -15000, 'sale')")
    con.commit()
    con.close()
    before = snapshot(db)
    r = pret(client, p, {1: 1000})                                         # 0.5 kg left: -0.5 kg would sit inside the override limit
    assert r.status_code == 400 and "Insufficient stock" in r.json()["detail"], r.text
    assert snapshot(db) == before
    assert client.get("/api/stock/1").json()["qty_milli"] == 500


def test_cannot_return_from_a_batch_that_has_been_used_up_even_if_the_item_has_stock(env):
    client, db = env
    p = buy(client, [{**tea(2000, 10000), "batch_no": "L1", "expiry_date": "2027-06-30"}], mode="cash")
    buy(client, [{**tea(5000, 10000), "batch_no": "L2", "expiry_date": "2027-09-30"}], mode="cash", bill_no="B2")
    con = sqlite3.connect(db)
    batch = con.execute("SELECT id FROM item_batches WHERE batch_no='L1'").fetchone()[0]
    con.execute("INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason) "
                "VALUES (2, ?, '2026-11-02 10:00:00', -1000, -10000, 'sale')", (batch,))
    con.commit()
    con.close()
    before = snapshot(db)
    r = pret(client, p, {1: 2000})                                         # item has 6 on hand, but batch L1 only 1
    assert r.status_code == 400 and "Batch quantity cannot go below zero" in r.json()["detail"], r.text
    assert snapshot(db) == before
    assert q(db, "SELECT batch_no, qty_milli FROM batch_stock ORDER BY batch_no") == [("L1", 1000), ("L2", 5000)]
    assert pret(client, p, {1: 1000}).status_code == 201                    # what is really left can go back


def test_batch_failure_on_a_later_line_rolls_back_the_earlier_lines(env):
    """The database refuses the batch only after the return header, line 1 and its stock movement were written."""
    client, db = env
    p = buy(client, [dal(10000, 10000), {**tea(2000, 10000), "batch_no": "L1", "expiry_date": "2027-06-30"}], mode="cash")
    buy(client, [{**tea(5000, 10000), "batch_no": "L2", "expiry_date": "2027-09-30"}], mode="cash", bill_no="B2")
    con = sqlite3.connect(db)
    batch = con.execute("SELECT id FROM item_batches WHERE batch_no='L1'").fetchone()[0]
    con.execute("INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason) "
                "VALUES (2, ?, '2026-11-02 10:00:00', -1000, -10000, 'sale')", (batch,))
    con.commit()
    con.close()
    before = snapshot(db)
    r = pret(client, p, {1: 5000, 2: 2000})
    assert r.status_code == 400, r.text
    assert snapshot(db) == before
    assert client.get("/api/stock/1").json()["qty_milli"] == 10000
    assert pret(client, p, {1: 5000}).json()["return_no"] == "PR-1"


def test_one_bad_line_rolls_back_the_good_one(env):
    client, db = env
    p = buy(client, [dal(), tea(2000, 10000)], mode="cash")
    con = sqlite3.connect(db)
    con.execute("INSERT INTO stock_movements(item_id, moved_at, qty_change_milli, value_change, reason) "
                "VALUES (2, '2026-11-02 10:00:00', -1000, -10000, 'sale')")
    con.commit()
    con.close()
    before = snapshot(db)
    r = pret(client, p, {1: 5000, 2: 2000})                                # line 2: only 1 tea is left
    assert r.status_code == 400, r.text
    assert snapshot(db) == before
    assert client.get("/api/stock/1").json()["qty_milli"] == 10000         # line 1 did not leave either
    assert pret(client, p, {1: 5000}).json()["return_no"] == "PR-1"        # and no document number was used up


def test_a_locked_period_blocks_the_return_and_saves_nothing(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    con = sqlite3.connect(db)
    con.execute("UPDATE settings SET value='2099-12-31' WHERE key='period_locked_through'")
    con.commit()
    con.close()
    before = snapshot(db)
    r = pret(client, p, {1: 1000})
    assert r.status_code == 400 and "locked" in r.json()["detail"].lower()
    assert snapshot(db) == before


@pytest.mark.parametrize(("cashier", "status"), [(3, 400), (5, 401), (99, 401)])   # viewer: role rule; inactive / unknown: cannot log in
def test_only_an_active_non_viewer_user_can_record_a_return(env, cashier, status):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    before = snapshot(db)
    assert pret(client, p, {1: 1000}, cashier_id=cashier).status_code == status
    assert snapshot(db) == before


def test_request_validation_returns_422(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    line = {"purchase_line_id": p["lines"][0]["id"], "qty_milli": 1000}
    base = {"purchase_id": p["id"], "cashier_id": 2, "settlement_mode": "cash", "lines": [line]}
    before = snapshot(db)
    for bad in ({"lines": []}, {"lines": [{**line, "qty_milli": 0}]}, {"lines": [{**line, "qty_milli": -5}]},
                {"lines": [{**line, "qty_milli": 1.5}]}, {"lines": [line, line]},
                {"settlement_mode": "card"}, {"settlement_mode": "barter"}, {"surprise": 1},
                {"purchase_id": 0}, {"lines": [{**line, "unit_cost": 1}]}):
        assert client.post("/api/purchase-returns", json={**base, **bad}).status_code == 422, bad
    missing = {k: v for k, v in base.items() if k != "settlement_mode"}
    assert client.post("/api/purchase-returns", json=missing).status_code == 422
    # A caller-supplied identity is refused. The helper would treat a cashier_id in the body as the user to log in as, so this
    # sends the body exactly as given, with a valid session cookie (the rule itself is swept in test_m3_api.py).
    with client.raw():
        forged = client.post("/api/purchase-returns", json=base,
                             headers={"X-AxomKart-Request": "1", "Cookie": f"axomkart_session={client.token_for(1)}"})
    assert forged.status_code == 422 and "cashier_id" in forged.text
    assert snapshot(db) == before


# ---------- reading, and what cannot be changed ----------
def test_read_endpoints_and_filters(env):
    client, db = env
    a = buy(client, [tea()], mode="cash", bill_no="A")
    b = buy(client, [tea()], mode="cash", bill_no="B", supplier_id=2)
    ra = pret(client, a, {1: 1000}).json()
    rb = pret(client, b, {1: 1000}).json()
    assert client.get(f"/api/purchase-returns/{ra['id']}").json() == ra
    assert [r["id"] for r in client.get("/api/purchase-returns").json()] == [ra["id"], rb["id"]]
    assert [r["id"] for r in client.get(f"/api/purchase-returns?purchase_id={b['id']}").json()] == [rb["id"]]
    assert [r["id"] for r in client.get("/api/purchase-returns?supplier_id=1").json()] == [ra["id"]]
    assert client.get("/api/purchase-returns/999").status_code == 404


def test_posted_return_cannot_be_updated_or_deleted_through_the_api(env):
    """API-boundary immutability only: the frozen schema has no triggers on purchase_returns, so direct SQL could still edit it."""
    client, db = env
    p = buy(client, [tea()], mode="cash")
    r = pret(client, p, {1: 1000}).json()
    before = snapshot(db)
    item_url, collection_url = f"/api/purchase-returns/{r['id']}", "/api/purchase-returns"
    for url in (item_url, collection_url):
        assert client.put(url, json={"reason": "x"}).status_code == 405, url
        assert client.patch(url, json={"reason": "x"}).status_code == 405, url
        assert client.delete(url).status_code == 405, url
    assert client.post(item_url, json={"reason": "x"}).status_code == 405
    assert client.get(item_url).json() == r
    assert snapshot(db) == before


def test_create_read_and_print_routes_exist_for_purchase_returns(env):
    from app.main import app
    methods = {}
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/api/purchase-returns"):
            methods.setdefault(path, set()).update(set(route.methods) - {"HEAD"})    # one path can have several routes
    assert methods == {
        "/api/purchase-returns": {"GET", "POST"},
        "/api/purchase-returns/{return_id}": {"GET"},
        "/api/purchase-returns/{return_id}/debit-note": {"GET"},
    }


def test_debit_note_renders_saved_return_as_escaped_read_only_operational_copy(env):
    client, db = env
    purchase = buy(client, [tea(2000, 50000), dal(2000, 10000)], mode="credit", bill_no="NOTE-TEST-1")
    posted = pret(client, purchase, {1: 1000, 2: 1000}, "cash", reason="<script>return()</script> ##TOTAL##")
    assert posted.status_code == 201, posted.text
    document = posted.json()
    before = snapshot(db)
    response = client.get(f"/api/purchase-returns/{document['id']}/debit-note")
    assert response.status_code == 200, response.text
    html = response.text
    assert "OPERATIONAL DEBIT NOTE" in html
    assert document["return_no"] in html and purchase["bill_no"] in html
    assert f"₹{document['total'] // 100}.{document['total'] % 100:02d}" in html
    assert len(document["lines"]) == 2
    assert sum(line["taxable"] + line["cgst"] + line["sgst"] + line["igst"] for line in document["lines"]) == document["total"]
    assert "&lt;script&gt;return()&lt;/script&gt;" in html and "<script>return()</script>" not in html
    assert "##TOTAL##" in html
    assert "TEA" in html and "Tea Gold" in html
    assert "It is not a GST tax document" in html
    assert "@page{size:A5 landscape;margin:10mm}" in html
    assert snapshot(db) == before
    assert client.get(f"/api/purchase-returns/{document['id'] + 999}/debit-note").status_code == 404
    with client.anonymous():
        assert client.get(f"/api/purchase-returns/{document['id']}/debit-note").status_code == 401


def test_route_validation_for_ids_and_filters(env):
    client, db = env
    assert client.get("/api/purchase-returns/abc").status_code == 422
    assert client.get("/api/purchase-returns?purchase_id=abc").status_code == 422
    assert client.get("/api/purchase-returns?supplier_id=abc").status_code == 422
    assert client.get("/api/purchase-returns/999").status_code == 404
    assert client.post("/api/purchase-returns", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post("/api/purchase-returns", json={}).status_code == 422


def test_retrying_a_partial_return_with_the_same_key_replays_without_a_second_post(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")                                  # 4 tea
    first = pret(client, p, {1: 1000}, idempotency_key="pret-timeout-retry")
    assert first.status_code == 201
    replay = pret(client, p, {1: 1000}, idempotency_key="pret-timeout-retry")
    assert replay.status_code == 200
    assert replay.headers["Idempotent-Replay"] == "true"
    assert replay.json() == first.json()
    assert q(db, "SELECT COUNT(*) FROM purchase_returns") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='purchase_return'") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='purchase_return'") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint='POST /api/purchase-returns'") == [(1,)]
    # A genuinely new user action uses a fresh key and can create another partial return.
    second = pret(client, p, {1: 1000}, idempotency_key="pret-new-action")
    assert second.status_code == 201 and second.json()["id"] != first.json()["id"]
    assert pret(client, p, {1: 3000}, idempotency_key="pret-over-return").status_code == 400
    assert q(db, "SELECT SUM(qty_milli) FROM purchase_return_lines") == [(2000,)]
    assert_books_ok(client)


def test_purchase_return_key_reuse_for_a_changed_request_conflicts_without_posting_again(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    first = pret(client, p, {1: 1000}, idempotency_key="pret-changed-body")
    assert first.status_code == 201
    before = snapshot(db)
    changed = pret(client, p, {1: 2000}, idempotency_key="pret-changed-body")
    assert changed.status_code == 409
    assert "different request" in changed.json()["detail"]
    assert snapshot(db) == before
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint='POST /api/purchase-returns'") == [(1,)]


def test_purchase_return_key_is_atomic_with_the_posting(env):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    before = snapshot(db)
    con = sqlite3.connect(db)
    con.execute("CREATE TRIGGER fail_purchase_return_key BEFORE INSERT ON idempotency_keys "
                "WHEN NEW.endpoint='POST /api/purchase-returns' "
                "BEGIN SELECT RAISE(ABORT,'forced purchase-return finish failure'); END")
    con.commit(); con.close()
    response = pret(client, p, {1: 1000}, idempotency_key="pret-rollback")
    assert response.status_code == 400
    assert snapshot(db) == before
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint='POST /api/purchase-returns'") == [(0,)]


@pytest.mark.parametrize("key", [None, "   ", "x" * 201])
def test_purchase_return_requires_a_valid_idempotency_key_without_writing(env, key):
    client, db = env
    p = buy(client, [tea()], mode="cash")
    before = snapshot(db)
    headers = {} if key is None else {"Idempotency-Key": key}
    response = client.post("/api/purchase-returns", json={"purchase_id": p["id"], "settlement_mode": "cash",
        "lines": [{"purchase_line_id": p["lines"][0]["id"], "qty_milli": 1000}]}, headers=headers)
    assert response.status_code == 422
    assert snapshot(db) == before


# ---------- two people at once ----------
def test_two_simultaneous_returns_of_the_same_line_cannot_both_succeed(env, monkeypatch):
    client, db = env
    p = buy(client, [tea()], mode="cash")

    from app.db.engine import build_engine
    from app.services.db import Db
    from app.services.errors import ServiceError
    import app.services.purchase_returns as service

    barrier = Barrier(2)
    original_math = service.return_line_amounts

    def synchronized_math(*args, **kwargs):
        try:
            barrier.wait(timeout=0.5)
        except BrokenBarrierError:
            pass
        return original_math(*args, **kwargs)

    monkeypatch.setattr(service, "return_line_amounts", synchronized_math)
    engine = build_engine(f"sqlite:///{db.as_posix()}")
    body = {"purchase_id": p["id"], "cashier_id": 2, "settlement_mode": "cash",
            "lines": [{"purchase_line_id": p["lines"][0]["id"], "qty_milli": 4000}]}

    def attempt(_n):
        try:
            with engine.connect() as conn:
                return service.create_return(Db(conn), body, f"pret-concurrent-{_n}")[0]["status"]
        except ServiceError as exc:
            return exc.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(attempt, range(2)), key=str)
    finally:
        engine.dispose()

    assert results == [400, "posted"], results
    assert q(db, "SELECT SUM(qty_milli) FROM purchase_return_lines") == [(4000,)]
    assert q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='purchase_return'") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='purchase_return'") == [(1,)]
    assert client.get("/api/stock/2").json()["qty_milli"] == 0
    assert_books_ok(client)
