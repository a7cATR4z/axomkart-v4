"""C5: stock adjustments, wastage, batches and expiry, plus the batch rule for selling expiry-tracked items.

Every test uses a throwaway database built from schema.sql. Tests whose name ends in `_validation` exercise the
request-body validation that FastAPI/pydantic performs (wrong types, extra fields, empty lists).
"""
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from itertools import count
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.ledger import now_ist  # noqa: E402

SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Viewer','viewer'),(4,'Manager','manager');
INSERT INTO users(id,name,role,active) VALUES (5,'Gone Manager','manager',0),(6,'Gone Owner','owner',0);
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (1,'DAL','Dal loose','kg',14000,0,1);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (2,'TEA','Tea Gold','Pack',22000,0);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,track_expiry) VALUES (3,'MILK','Milk pouch','Pkt',2400,0,1);
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp) VALUES (4,'SALT','Salt','Pack',2500,2000,0);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,base_item_id,base_units_milli) VALUES (5,'DAL500','Dal 500g pack','Pack',7000,0,1,500);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction,track_expiry) VALUES (6,'RICE','Rice loose','kg',6000,0,1,1);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,base_item_id,base_units_milli) VALUES (7,'RICE500','Rice 500g pack','Pack',3500,0,6,500);
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp) VALUES (8,'FREE','Free sample','Pack',0,0,0);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction,track_expiry) VALUES (9,'COIN','Rs 1 item','kg',100,0,1,1);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction,track_expiry) VALUES (10,'CHOC','Chocolate loose','kg',3333,500,1,1);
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


# ---------- helpers ----------
def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def run(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def ymd(days: int) -> str:
    """A date relative to today (IST), the same clock the app uses."""
    return (date.fromisoformat(now_ist()[:10]) + timedelta(days=days)).isoformat()


def buy(client, lines, *, bill_no="B1"):
    """A real, posted purchase, so stock, value and the Inventory ledger move together."""
    body = {"supplier_id": 1, "bill_no": bill_no, "bill_date": "2026-11-01", "supply_type": "intra",
            "payment_mode": "cash", "lines": lines}
    created = client.post("/api/purchases", json=body)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
    posted = client.post(f"/api/purchases/{pid}/post", json={"user_id": 1})
    assert posted.status_code == 200, posted.text


def pl(item, qty, cost, **extra):
    return {"item_id": item, "qty_milli": qty, "unit_cost": cost, **extra}


def batch_ids(db_path):
    return {no: bid for no, bid in q(db_path, "SELECT batch_no, id FROM item_batches")}


_keys = count(1)


def adjust(client, lines, *, kind="adjustment", user=1, reason="Count", key=None, **over):
    body = {"user_id": user, "kind": kind, "adjustment_reason": reason, "lines": lines}
    body.update(over)
    return client.post("/api/stock-adjustments", json=body, headers={"Idempotency-Key": key or f"key-{next(_keys)}"})


def ln(item, qty, batch=None):
    return {"item_id": item, "batch_id": batch, "qty_change_milli": qty}


def nb(item, qty, batch_no, expiry=None):
    """A line that names a batch to create: {batch_no, expiry_date}."""
    return {"item_id": item, "batch_id": None, "qty_change_milli": qty, "new_batch": {"batch_no": batch_no, "expiry_date": expiry}}


def raw_movement(db_path, item, qty, value, reason="adjustment"):
    """Stock written straight into the ledger, to set up a carrying value no normal posting would leave."""
    run(db_path, "INSERT INTO stock_movements(item_id, moved_at, qty_change_milli, value_change, reason) VALUES (?, '2026-11-01 09:00:00', ?, ?, ?)",
        (item, qty, value, reason))


def stock(client, item):
    return client.get(f"/api/stock/{item}").json()


def ajournal(db_path, number):
    rows = q(db_path, "SELECT a.code, SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                      "JOIN accounts a ON a.id=l.account_id WHERE e.source_type='stock_adjustment' AND e.source_ref=? GROUP BY a.code",
             (str(number),))
    return {code: (dr, cr) for code, dr, cr in rows}


def assert_books_ok(client):
    recon = client.get("/api/stock/reconciliation").json()
    assert recon["difference"] == 0 and recon["unbalanced_entries"] == [] and recon["ok"] is True, recon


def snapshot(db_path):
    """Everything a refused or failed posting must leave untouched, including the document number and the key."""
    counts = tuple(q(db_path, f"SELECT COUNT(*) FROM {t}")[0][0]
                   for t in ("stock_movements", "journal_entries", "journal_lines", "idempotency_keys"))
    return counts + (q(db_path, "SELECT COUNT(*) FROM document_sequences WHERE document_type='stock_adjustment'")[0][0],)


def sale(client, lines, amount, **over):
    body = {"cashier_id": 2, "lines": lines, "payments": [{"mode": "cash", "amount": amount}]}
    body.update(over)
    return client.post("/api/bills", json=body, headers={"Idempotency-Key": f"c5-sale-{uuid4()}"})


def milk_batches(client, db):
    """MILK in two batches: M1 5 units and M2 10 units, both far from expiry."""
    buy(client, [pl(3, 5000, 2400, batch_no="M1", expiry_date=ymd(300))], bill_no="MK1")
    buy(client, [pl(3, 10000, 2400, batch_no="M2", expiry_date=ymd(400))], bill_no="MK2")
    return batch_ids(db)


# =====================================================================
# Stock adjustments: accounting
# =====================================================================
def test_decrease_posts_one_movement_and_a_balanced_journal(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])                                        # 10 kg at Rs 100.00
    r = adjust(client, [ln(1, -2000)], reason="Count short")
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["document_no"], body["kind"], body["adjustment_reason"]) == ("SA-1", "adjustment", "Count short")
    assert q(db, "SELECT item_id, batch_id, qty_change_milli, value_change, reason, ref_table, ref_id, adjustment_reason, user_id, "
                 "override_by FROM stock_movements WHERE reason='adjustment'") == [
        (1, None, -2000, -20000, "adjustment", "stock_adjustment", 1, "Count short", 1, None)]
    assert ajournal(db, 1) == {"5600": (20000, 0), "1100": (0, 20000)}
    assert body["journal_entry_id"] is not None
    assert (stock(client, 1)["qty_milli"], stock(client, 1)["value_paise"]) == (8000, 80000)
    assert_books_ok(client)


def test_wastage_posts_as_wastage_to_the_same_expense_account(env):
    client, db = env
    buy(client, [pl(2, 4000, 5000)])
    r = adjust(client, [ln(2, -1000)], kind="wastage", reason="Damaged")
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "wastage"
    assert q(db, "SELECT reason, adjustment_reason, qty_change_milli, value_change FROM stock_movements WHERE reason='wastage'") == [
        ("wastage", "Damaged", -1000, -5000)]
    assert ajournal(db, 1) == {"5600": (5000, 0), "1100": (0, 5000)}
    assert_books_ok(client)


def test_increase_is_valued_at_current_average_cost(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    assert adjust(client, [ln(1, -2000)]).status_code == 201                 # 8 kg, value 80000
    r = adjust(client, [ln(1, 1500)], reason="Found in store room")
    assert r.status_code == 201, r.text
    assert q(db, "SELECT qty_change_milli, value_change FROM stock_movements WHERE ref_id=2") == [(1500, 15000)]
    assert ajournal(db, 2) == {"1100": (15000, 0), "5600": (0, 15000)}
    assert stock(client, 1)["avg_cost_paise_per_unit"] == 10000              # the average did not move
    assert_books_ok(client)


def test_increase_with_no_stock_uses_the_master_cost_price(env):
    client, db = env
    r = adjust(client, [ln(4, 3000)], reason="Opening count missed")         # SALT: cost_price Rs 20.00
    assert r.status_code == 201, r.text
    assert q(db, "SELECT qty_change_milli, value_change FROM stock_movements") == [(3000, 6000)]
    assert ajournal(db, 1) == {"1100": (6000, 0), "5600": (0, 6000)}
    assert_books_ok(client)


def test_zero_value_posts_the_stock_movement_but_no_journal(env):
    client, db = env
    r = adjust(client, [ln(8, 5000)], reason="Samples counted")              # cost price 0, no stock: value 0
    assert r.status_code == 201, r.text
    assert r.json()["journal_entry_id"] is None
    assert q(db, "SELECT qty_change_milli, value_change FROM stock_movements") == [(5000, 0)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries") == [(0,)]
    r = adjust(client, [ln(8, -2000)], kind="wastage", reason="Expired samples")
    assert r.status_code == 201, r.text
    assert q(db, "SELECT COUNT(*) FROM journal_entries") == [(0,)]
    assert stock(client, 8)["qty_milli"] == 3000
    assert_books_ok(client)


def test_taking_the_last_units_removes_exactly_the_remaining_value(env):
    client, db = env
    buy(client, [pl(2, 1000, 3333)], bill_no="T1")
    buy(client, [pl(2, 2000, 3334)], bill_no="T2")                           # 3 units, value 10001
    for _ in range(3):
        assert adjust(client, [ln(2, -1000)], kind="wastage", reason="Spoiled").status_code == 201
    assert [r[0] for r in q(db, "SELECT value_change FROM stock_movements WHERE reason='wastage' ORDER BY id")] == [-3334, -3334, -3333]
    assert (stock(client, 2)["qty_milli"], stock(client, 2)["value_paise"]) == (0, 0)
    assert_books_ok(client)


def test_taking_everything_in_one_adjustment_removes_the_exact_value(env):
    client, db = env
    buy(client, [pl(2, 1000, 3333)], bill_no="T1")
    buy(client, [pl(2, 2000, 3334)], bill_no="T2")
    r = adjust(client, [ln(2, -3000)], reason="Stock written off")
    assert r.status_code == 201, r.text
    assert q(db, "SELECT value_change FROM stock_movements WHERE reason='adjustment'") == [(-10001,)]
    assert ajournal(db, 1) == {"5600": (10001, 0), "1100": (0, 10001)}
    assert stock(client, 2)["value_paise"] == 0
    assert_books_ok(client)


def test_one_document_with_increases_and_decreases_balances(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    r = adjust(client, [ln(1, -2000), ln(4, 1000)], reason="Stock count")    # -Rs 200.00 and +Rs 20.00
    assert r.status_code == 201, r.text
    assert len(r.json()["lines"]) == 2
    assert ajournal(db, 1) == {"5600": (20000, 2000), "1100": (2000, 20000)}
    totals = q(db, "SELECT SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                   "WHERE e.source_type='stock_adjustment'")
    assert totals == [(22000, 22000)]
    assert q(db, "SELECT COUNT(*) FROM unbalanced_entries") == [(0,)]
    assert_books_ok(client)


# =====================================================================
# Refusals leave nothing behind
# =====================================================================
def test_a_failing_second_line_rolls_everything_back_and_the_key_can_be_reused(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    before = snapshot(db)
    bad = adjust(client, [ln(1, -1000), ln(1, -50000)], key="retry-me")
    assert bad.status_code == 400 and "stock" in bad.json()["detail"].lower()
    assert snapshot(db) == before                                              # no movement, journal, key or document number
    good = adjust(client, [ln(1, -1000)], key="retry-me")                      # the failed attempt did not use up the key
    assert good.status_code == 201, good.text
    assert good.json()["document_no"] == "SA-1"


def test_a_failure_after_the_stock_moved_rolls_back_stock_journal_and_key(env, monkeypatch):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    import app.services.stock_adjustments as service

    def boom(*args, **kwargs):
        raise RuntimeError("journal could not be posted")

    monkeypatch.setattr(service, "post_journal", boom)
    before = snapshot(db)
    with pytest.raises(RuntimeError):
        adjust(client, [ln(1, -1000)])
    assert snapshot(db) == before
    assert stock(client, 1)["qty_milli"] == 10000


def test_a_reduction_below_zero_is_refused_even_for_a_manager(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    before = snapshot(db)
    for user in (1, 4):                                                       # settings allow 5000 negative, but C5 never overrides
        r = adjust(client, [ln(1, -10001)], user=user)
        assert r.status_code == 400 and "insufficient" in r.json()["detail"].lower(), r.text
    assert adjust(client, [ln(1, -12000)], kind="wastage").status_code == 400
    assert snapshot(db) == before
    assert adjust(client, [ln(1, -10000)]).status_code == 201                  # exactly all of it is fine
    assert stock(client, 1)["qty_milli"] == 0
    assert_books_ok(client)


def test_reductions_in_one_request_count_together(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    before = snapshot(db)
    assert adjust(client, [ln(1, -6000), ln(1, -6000)]).status_code == 400
    assert snapshot(db) == before


def test_batch_cannot_go_below_zero_even_when_the_item_has_stock_elsewhere(env):
    client, db = env
    ids = milk_batches(client, db)                                            # M1 5 units, M2 10 units: item holds 15
    before = snapshot(db)
    r = adjust(client, [ln(3, -6000, ids["M1"])], kind="wastage")
    assert r.status_code == 400 and "batch" in r.json()["detail"].lower(), r.text
    assert snapshot(db) == before
    assert adjust(client, [ln(3, -5000, ids["M1"])], kind="wastage").status_code == 201
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (ids["M1"],)) == [(0,)]
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (ids["M2"],)) == [(10000,)]
    assert_books_ok(client)


def test_a_batch_must_belong_to_the_adjusted_item(env):
    client, db = env
    ids = milk_batches(client, db)
    buy(client, [pl(2, 3000, 5000)], bill_no="TEA1")
    before = snapshot(db)
    r = adjust(client, [ln(2, -1000, ids["M1"])])                              # milk's batch on tea
    assert r.status_code == 400 and "different item" in r.json()["detail"].lower(), r.text
    assert adjust(client, [ln(2, -1000, 9999)]).status_code == 400            # no such batch
    assert snapshot(db) == before


def test_expiry_tracked_items_are_adjusted_through_a_batch(env):
    client, db = env
    ids = milk_batches(client, db)
    assert adjust(client, [ln(3, 1000)]).status_code == 400                   # new stock of a tracked item needs a batch
    r = adjust(client, [ln(3, 2000, ids["M1"])], reason="Found")
    assert r.status_code == 201, r.text
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (ids["M1"],)) == [(7000,)]
    assert adjust(client, [ln(3, -1000)]).status_code == 400                  # no unbatched stock to take it from
    assert_books_ok(client)


def test_unbatched_stock_of_a_tracked_item_can_still_be_written_off(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400)], bill_no="MK0")                            # no batch given: 4 unbatched units
    ids = milk_batches(client, db)
    before = snapshot(db)
    assert adjust(client, [ln(3, -5000)]).status_code == 400                  # item has 19, but only 4 are unbatched
    assert snapshot(db) == before
    assert adjust(client, [ln(3, -4000)], kind="wastage", reason="Old stock").status_code == 201
    assert q(db, "SELECT COALESCE(SUM(qty_change_milli),0) FROM stock_movements WHERE item_id=3 AND batch_id IS NULL") == [(0,)]
    assert_books_ok(client)


# =====================================================================
# Who may post, period lock, quantity rules
# =====================================================================
def test_only_an_active_owner_or_manager_may_post(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    before = snapshot(db)
    for user in (2, 3):                                                       # cashier, viewer
        r = adjust(client, [ln(1, -1000)], user=user)
        assert r.status_code == 403, (user, r.text)
    for user in (5, 6, 99):                                                   # inactive manager, inactive owner, unknown
        r = adjust(client, [ln(1, -1000)], user=user)
        assert r.status_code == 401, (user, r.text)                           # none of them can log in
    assert snapshot(db) == before
    assert adjust(client, [ln(1, -1000)], user=4).status_code == 201          # manager
    assert adjust(client, [ln(1, -1000)], user=1, kind="wastage").status_code == 201   # owner
    assert q(db, "SELECT DISTINCT user_id FROM stock_movements WHERE reason IN ('adjustment','wastage') ORDER BY user_id") == [(1,), (4,)]
    assert q(db, "SELECT COUNT(*) FROM stock_movements WHERE override_by IS NOT NULL") == [(0,)]


def test_a_locked_period_blocks_every_adjustment_including_zero_value_ones(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    run(db, "UPDATE settings SET value=? WHERE key='period_locked_through'", (ymd(0),))
    before = snapshot(db)
    for lines in ([ln(1, -1000)], [ln(8, 1000)]):                             # the second has no value and so no journal
        r = adjust(client, lines)
        assert r.status_code == 400 and "locked" in r.json()["detail"].lower(), r.text
    assert snapshot(db) == before
    run(db, "UPDATE settings SET value='' WHERE key='period_locked_through'")
    assert adjust(client, [ln(1, -1000)]).status_code == 201


def test_quantity_rules(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000), pl(2, 5000, 5000)])
    before = snapshot(db)
    assert adjust(client, [ln(2, -1500)]).status_code == 400                  # tea is whole units only
    assert adjust(client, [ln(2, 1500)]).status_code == 400
    assert adjust(client, [ln(1, 0)]).status_code == 422                      # a zero change is not an adjustment
    assert adjust(client, [ln(1, 1000)], kind="wastage").status_code == 400  # wastage only reduces stock
    r = adjust(client, [ln(5, -1000)])                                        # a pack: adjust its base item
    assert r.status_code == 400 and "pack" in r.json()["detail"].lower()
    assert adjust(client, [ln(99, -1000)]).status_code == 400                 # no such item
    assert adjust(client, [ln(1, -1000)], reason="   ").status_code in (400, 422)
    assert snapshot(db) == before
    assert adjust(client, [ln(1, -1500)]).status_code == 201                  # kg items take fractions
    assert stock(client, 1)["qty_milli"] == 8500


def test_an_inactive_item_can_be_written_down_but_not_increased(env):
    client, db = env
    buy(client, [pl(2, 3000, 1000)])
    run(db, "UPDATE items SET active=0 WHERE id=2")
    assert adjust(client, [ln(2, 1000)]).status_code == 400
    assert adjust(client, [ln(2, -1000)], kind="wastage").status_code == 201
    assert_books_ok(client)


# =====================================================================
# Duplicate requests (idempotency_keys)
# =====================================================================
def test_the_same_key_and_request_posts_once(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    first = adjust(client, [ln(1, -2000)], key="abc-123")
    again = adjust(client, [ln(1, -2000)], key="abc-123")
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json()
    assert again.headers.get("Idempotent-Replay") == "true"
    assert q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='adjustment'") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='stock_adjustment'") == [(1,)]
    assert q(db, "SELECT idempotency_key, endpoint, ref_table, ref_id, length(request_hash) FROM idempotency_keys") == [
        ("abc-123", "POST /api/stock-adjustments", "stock_adjustment", 1, 64)]
    assert stock(client, 1)["qty_milli"] == 8000
    assert_books_ok(client)


def test_the_same_key_with_a_different_request_is_rejected(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    assert adjust(client, [ln(1, -2000)], key="abc-123").status_code == 201
    before = snapshot(db)
    for changed in (dict(lines=[ln(1, -3000)]), dict(lines=[ln(1, -2000)], kind="wastage"),
                    dict(lines=[ln(1, -2000)], reason="Something else"), dict(lines=[ln(1, -2000)], user=4)):
        lines = changed.pop("lines")
        r = adjust(client, lines, key="abc-123", **changed)
        assert r.status_code == 409 and "different request" in r.json()["detail"].lower(), r.text
    assert snapshot(db) == before
    assert stock(client, 1)["qty_milli"] == 8000


def test_a_new_key_is_a_new_adjustment_and_a_key_is_required(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    assert adjust(client, [ln(1, -1000)], key="one").status_code == 201
    assert adjust(client, [ln(1, -1000)], key="two").status_code == 201       # same content, another key: really another posting
    assert stock(client, 1)["qty_milli"] == 8000
    body = {"user_id": 1, "kind": "adjustment", "adjustment_reason": "Count", "lines": [ln(1, -1000)]}
    before = snapshot(db)
    assert client.post("/api/stock-adjustments", json=body).status_code == 422
    assert client.post("/api/stock-adjustments", json=body, headers={"Idempotency-Key": "  "}).status_code == 422
    assert client.post("/api/stock-adjustments", json=body, headers={"Idempotency-Key": "x" * 201}).status_code == 422
    assert snapshot(db) == before


def test_two_simultaneous_requests_with_one_key_post_once(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    from app.db.engine import build_engine
    from app.services.db import Db
    import app.services.stock_adjustments as service

    engine = build_engine(f"sqlite:///{db.as_posix()}")
    body = {"user_id": 1, "kind": "adjustment", "adjustment_reason": "Count", "lines": [ln(1, -2000)]}

    def attempt(_n):
        with engine.connect() as conn:
            return service.create_adjustment(Db(conn), body, "same-key")[1]    # True when it was a replay

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            replays = sorted(pool.map(attempt, range(2)))
    finally:
        engine.dispose()
    assert replays == [False, True]
    assert q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='adjustment'") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys") == [(1,)]
    assert stock(client, 1)["qty_milli"] == 8000
    assert_books_ok(client)


# =====================================================================
# Reading and immutability
# =====================================================================
def test_adjustments_can_be_read_back_and_never_edited(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    assert adjust(client, [ln(1, -2000)], reason="Count short").status_code == 201
    assert adjust(client, [ln(4, 1000), ln(1, -1000)], reason="Recount").status_code == 201
    one = client.get("/api/stock-adjustments/1").json()
    assert one["document_no"] == "SA-1" and one["lines"][0]["qty_change_milli"] == -2000 and one["lines"][0]["value_change"] == -20000
    listing = client.get("/api/stock-adjustments").json()
    assert [d["document_no"] for d in listing] == ["SA-2", "SA-1"]
    assert (listing[0]["line_count"], listing[0]["value_change"]) == (2, 2000 - 10000)
    assert client.get("/api/stock-adjustments/99").status_code == 404
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)("/api/stock-adjustments/1").status_code == 405
    con = sqlite3.connect(db)
    try:
        for sql in ("UPDATE stock_movements SET qty_change_milli=-1 WHERE reason='adjustment'",
                    "DELETE FROM stock_movements WHERE reason='adjustment'",
                    "UPDATE journal_lines SET debit=debit+1 WHERE entry_id=(SELECT id FROM journal_entries WHERE source_type='stock_adjustment' LIMIT 1)"):
            with pytest.raises(sqlite3.DatabaseError):
                con.execute(sql)
    finally:
        con.close()


# =====================================================================
# Batches and expiry reporting (derived from batch_stock; no new state)
# =====================================================================
def test_expiry_report_lists_expired_and_expiring_batches_with_stock(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400, batch_no="E", expiry_date=ymd(-1))], bill_no="K1")
    buy(client, [pl(3, 3000, 2400, batch_no="S", expiry_date=ymd(10))], bill_no="K2")
    buy(client, [pl(3, 5000, 2400, batch_no="F", expiry_date=ymd(200))], bill_no="K3")
    buy(client, [pl(3, 2000, 2400, batch_no="X", expiry_date=ymd(-5))], bill_no="K4")
    buy(client, [pl(3, 2000, 2400, batch_no="N")], bill_no="K5")              # no expiry date: never listed
    ids = batch_ids(db)
    assert adjust(client, [ln(3, -2000, ids["X"])], kind="wastage", reason="Expired").status_code == 201   # X is empty now

    rows = client.get("/api/batches/expiry?days=30").json()
    assert [(r["batch_no"], r["status"], r["qty_milli"]) for r in rows] == [("E", "expired", 4000), ("S", "expiring", 3000)]
    assert rows[0]["sku"] == "MILK" and rows[0]["expiry_date"] == ymd(-1) and rows[0]["days_to_expiry"] == -1
    assert [r["batch_no"] for r in client.get("/api/batches/expiry?days=0").json()] == ["E"]
    assert [r["batch_no"] for r in client.get("/api/batches/expiry?days=365").json()] == ["E", "S", "F"]
    assert q(db, "SELECT batch_no FROM expired_batches") == [("E",)]           # the schema view agrees

    assert adjust(client, [ln(3, -4000, ids["E"])], kind="wastage", reason="Expired").status_code == 201
    assert [r["batch_no"] for r in client.get("/api/batches/expiry?days=30").json()] == ["S"]
    assert q(db, "SELECT COUNT(*) FROM expired_batches") == [(0,)]
    assert_books_ok(client)


def test_batch_list_for_selling_resolves_packs_and_hides_empty_batches(env):
    client, db = env
    buy(client, [pl(6, 4000, 5000, batch_no="R1", expiry_date=ymd(60))], bill_no="R1")
    buy(client, [pl(6, 1000, 5000, batch_no="R0", expiry_date=ymd(70))], bill_no="R2")
    ids = batch_ids(db)
    assert adjust(client, [ln(6, -1000, ids["R0"])], kind="wastage").status_code == 201
    rows = client.get("/api/batches?item_id=7").json()                        # RICE500 is a pack of RICE: batches live on RICE
    assert [(r["batch_no"], r["item_id"], r["status"]) for r in rows] == [("R1", 6, "ok")]
    assert [r["batch_no"] for r in client.get("/api/batches?item_id=6&include_empty=1").json()] == ["R1", "R0"]
    assert client.get("/api/batches?item_id=99").status_code == 404
    assert client.get("/api/batches?item_id=2").json() == []


# =====================================================================
# Selling expiry-tracked items: an explicit, valid batch is required
# =====================================================================
def test_a_tracked_item_cannot_be_sold_without_a_batch(env):
    client, db = env
    milk_batches(client, db)
    before = snapshot(db), q(db, "SELECT COUNT(*) FROM bills")
    r = sale(client, [{"item_id": 3, "qty_milli": 2000}], 4800)
    assert r.status_code == 400 and "batch" in r.json()["detail"].lower(), r.text
    p = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [{"item_id": 3, "qty_milli": 2000}]})
    assert p.status_code == 400 and "batch" in p.json()["detail"].lower()
    assert (snapshot(db), q(db, "SELECT COUNT(*) FROM bills")) == before
    assert stock(client, 3)["qty_milli"] == 15000


def test_a_valid_batch_sells_and_is_recorded(env):
    client, db = env
    ids = milk_batches(client, db)
    r = sale(client, [{"item_id": 3, "qty_milli": 2000, "batch_id": ids["M1"]}], 4800)
    assert r.status_code == 201, r.text
    assert r.json()["lines"][0]["batch_id"] == ids["M1"]
    assert q(db, "SELECT batch_id, qty_change_milli FROM stock_movements WHERE reason='sale'") == [(ids["M1"], -2000)]
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (ids["M1"],)) == [(3000,)]
    p = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [{"item_id": 3, "qty_milli": 2000, "batch_id": ids["M2"]}]})
    assert p.status_code == 200 and p.json()["net_total"] == 4800
    assert_books_ok(client)


def test_an_expired_batch_cannot_be_sold_but_one_expiring_today_can(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400, batch_no="OLD", expiry_date=ymd(-1))], bill_no="K1")
    buy(client, [pl(3, 4000, 2400, batch_no="TODAY", expiry_date=ymd(0))], bill_no="K2")
    ids = batch_ids(db)
    r = sale(client, [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["OLD"]}], 2400)
    assert r.status_code == 400 and "expired" in r.json()["detail"].lower(), r.text
    p = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["OLD"]}]})
    assert p.status_code == 400
    assert q(db, "SELECT COUNT(*) FROM bills") == [(0,)]
    assert sale(client, [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["TODAY"]}], 2400).status_code == 201


def test_another_items_batch_cannot_be_used(env):
    client, db = env
    milk_batches(client, db)
    buy(client, [pl(2, 5000, 5000, batch_no="TB1", expiry_date=ymd(100))], bill_no="TEA1")
    ids = batch_ids(db)
    r = sale(client, [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["TB1"]}], 2400)
    assert r.status_code == 400 and "does not belong" in r.json()["detail"].lower(), r.text
    assert sale(client, [{"item_id": 3, "qty_milli": 1000, "batch_id": 9999}], 2400).status_code == 400
    assert q(db, "SELECT COUNT(*) FROM bills") == [(0,)]


def test_a_batch_that_holds_too_little_is_refused_even_with_a_manager_override(env):
    client, db = env
    ids = milk_batches(client, db)                                            # M1 holds 5 of the 15 in stock
    r = sale(client, [{"item_id": 3, "qty_milli": 6000, "batch_id": ids["M1"]}], 14400)
    assert r.status_code == 400 and "holds only" in r.json()["detail"].lower(), r.text
    two_lines = [{"item_id": 3, "qty_milli": 3000, "batch_id": ids["M1"]}, {"item_id": 3, "qty_milli": 3000, "batch_id": ids["M1"]}]
    assert sale(client, two_lines, 14400).status_code == 400                  # the lines together need 6
    assert sale(client, [{"item_id": 3, "qty_milli": 6000, "batch_id": ids["M1"]}], 14400, override_by=4).status_code == 400
    assert q(db, "SELECT COUNT(*) FROM bills") == [(0,)]
    assert sale(client, [{"item_id": 3, "qty_milli": 5000, "batch_id": ids["M1"]}], 12000).status_code == 201
    assert sale(client, [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["M1"]}], 2400).status_code == 400   # now empty
    assert_books_ok(client)


def test_a_failed_line_saves_nothing_from_the_other_lines(env):
    client, db = env
    ids = milk_batches(client, db)
    buy(client, [pl(2, 5000, 5000)], bill_no="TEA1")
    before = snapshot(db), q(db, "SELECT COUNT(*) FROM bills"), q(db, "SELECT COUNT(*) FROM bill_lines")
    lines = [{"item_id": 2, "qty_milli": 1000}, {"item_id": 3, "qty_milli": 1000}]      # milk line has no batch
    assert sale(client, lines, 24400).status_code == 400
    assert (snapshot(db), q(db, "SELECT COUNT(*) FROM bills"), q(db, "SELECT COUNT(*) FROM bill_lines")) == before
    good = [{"item_id": 2, "qty_milli": 1000}, {"item_id": 3, "qty_milli": 1000, "batch_id": ids["M2"]}]
    assert sale(client, good, 24400).status_code == 201


def test_a_pack_of_a_tracked_item_is_sold_from_the_base_items_batch(env):
    client, db = env
    buy(client, [pl(6, 4000, 5000, batch_no="R1", expiry_date=ymd(60))], bill_no="R1")
    buy(client, [pl(6, 500, 5000, batch_no="R2", expiry_date=ymd(70))], bill_no="R2")
    ids = batch_ids(db)
    two_packs = {"item_id": 7, "qty_milli": 2000}                              # 2 packs of 500 g = 1 kg of RICE
    r = sale(client, [two_packs], 7000)
    assert r.status_code == 400 and "batch" in r.json()["detail"].lower(), r.text
    r = sale(client, [{**two_packs, "batch_id": ids["R2"]}], 7000)            # R2 holds only 0.5 kg
    assert r.status_code == 400 and "holds only" in r.json()["detail"].lower(), r.text
    assert sale(client, [{**two_packs, "batch_id": ids["R1"]}], 7000).status_code == 201
    assert q(db, "SELECT item_id, batch_id, qty_change_milli FROM stock_movements WHERE reason='sale'") == [(6, ids["R1"], -1000)]
    assert_books_ok(client)


def test_an_item_that_does_not_track_expiry_sells_without_a_batch_unless_it_holds_expired_stock(env):
    client, db = env
    buy(client, [pl(2, 5000, 5000, batch_no="TB1", expiry_date=ymd(-3))], bill_no="TEA1")   # tea has a batch but is not tracked
    buy(client, [pl(2, 4000, 5000)], bill_no="TEA2")                                        # and 4 packs with no batch
    ids = batch_ids(db)
    before = snapshot(db), q(db, "SELECT COUNT(*) FROM bills")
    r = sale(client, [{"item_id": 2, "qty_milli": 1000}], 22000)                            # an expired batch still holds 5 packs
    assert r.status_code == 400 and "expired" in r.json()["detail"].lower(), r.text
    p = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [{"item_id": 2, "qty_milli": 1000}]})
    assert p.status_code == 400
    assert (snapshot(db), q(db, "SELECT COUNT(*) FROM bills")) == before
    r = sale(client, [{"item_id": 2, "qty_milli": 1000, "batch_id": ids["TB1"]}], 22000)   # and a named expired batch is refused
    assert r.status_code == 400 and "expired" in r.json()["detail"].lower()
    assert adjust(client, [ln(2, -5000, ids["TB1"])], kind="wastage", reason="Expired").status_code == 201
    assert sale(client, [{"item_id": 2, "qty_milli": 1000}], 22000).status_code == 201      # written off: the rest sells unbatched
    assert_books_ok(client)


def test_a_non_tracked_item_with_only_unexpired_batches_still_sells_without_a_batch(env):
    client, db = env
    buy(client, [pl(2, 5000, 5000, batch_no="TB1", expiry_date=ymd(50))], bill_no="TEA1")
    assert sale(client, [{"item_id": 2, "qty_milli": 1000}], 22000).status_code == 201


# =====================================================================
# Automatic batch choice (earliest expiry first), so one line can draw on several batches
# =====================================================================
def test_auto_batch_takes_the_earliest_expiry_first_and_splits_across_batches(env):
    client, db = env
    ids = milk_batches(client, db)                                            # M1: 5 units (expires sooner), M2: 10 units
    p = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [{"item_id": 3, "qty_milli": 8000, "auto_batch": True}]})
    assert p.status_code == 200, p.text
    assert [(l["batch_id"], l["qty_milli"]) for l in p.json()["lines"]] == [(ids["M1"], 5000), (ids["M2"], 3000)]
    assert p.json()["net_total"] == 19200
    r = sale(client, [{"item_id": 3, "qty_milli": 8000, "auto_batch": True}], 19200)
    assert r.status_code == 201, r.text
    assert [(l["batch_id"], l["qty_milli"]) for l in r.json()["lines"]] == [(ids["M1"], 5000), (ids["M2"], 3000)]
    assert q(db, "SELECT batch_id, qty_change_milli FROM stock_movements WHERE reason='sale' ORDER BY id") == [(ids["M1"], -5000), (ids["M2"], -3000)]
    assert q(db, "SELECT qty_milli FROM batch_stock ORDER BY batch_id") == [(0,), (7000,)]
    assert_books_ok(client)


def test_auto_batch_skips_expired_and_empty_batches_and_counts_lines_that_name_a_batch(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400, batch_no="OLD", expiry_date=ymd(-2))], bill_no="K0")
    buy(client, [pl(3, 1000, 2400, batch_no="GONE", expiry_date=ymd(5))], bill_no="K00")
    ids = milk_batches(client, db)
    assert adjust(client, [ln(3, -1000, ids["GONE"])], kind="wastage", reason="Damaged").status_code == 201
    lines = [{"item_id": 3, "qty_milli": 3000, "batch_id": ids["M1"]}, {"item_id": 3, "qty_milli": 4000, "auto_batch": True}]
    r = sale(client, lines, 16800)
    assert r.status_code == 201, r.text
    assert [(l["batch_id"], l["qty_milli"]) for l in r.json()["lines"]] == [(ids["M1"], 3000), (ids["M1"], 2000), (ids["M2"], 2000)]
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_no='OLD'") == [(4000,)]     # the expired batch was left alone
    assert_books_ok(client)


def test_auto_batch_refuses_when_unexpired_batch_stock_is_not_enough_and_saves_nothing(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400, batch_no="OLD", expiry_date=ymd(-2))], bill_no="K0")
    milk_batches(client, db)                                                  # 15 unexpired units, plus 4 expired
    before = snapshot(db), q(db, "SELECT COUNT(*) FROM bills"), q(db, "SELECT COUNT(*) FROM stock_movements")
    r = sale(client, [{"item_id": 3, "qty_milli": 16000, "auto_batch": True}], 38400)
    assert r.status_code == 400 and "batch" in r.json()["detail"].lower(), r.text
    assert sale(client, [{"item_id": 3, "qty_milli": 16000, "auto_batch": True}], 38400, override_by=4).status_code == 400
    assert (snapshot(db), q(db, "SELECT COUNT(*) FROM bills"), q(db, "SELECT COUNT(*) FROM stock_movements")) == before
    assert sale(client, [{"item_id": 3, "qty_milli": 15000, "auto_batch": True}], 36000).status_code == 201


def test_auto_batch_cannot_be_combined_with_a_named_batch_and_a_missing_batch_is_still_refused(env):
    client, db = env
    ids = milk_batches(client, db)
    r = sale(client, [{"item_id": 3, "qty_milli": 1000, "batch_id": ids["M1"], "auto_batch": True}], 2400)
    assert r.status_code == 400, r.text
    r = sale(client, [{"item_id": 3, "qty_milli": 1000, "auto_batch": False}], 2400)
    assert r.status_code == 400 and "batch" in r.json()["detail"].lower()
    assert q(db, "SELECT COUNT(*) FROM bills") == [(0,)]


def test_auto_batch_for_a_pack_uses_whole_packs_from_each_base_batch(env):
    client, db = env
    buy(client, [pl(6, 700, 5000, batch_no="R1", expiry_date=ymd(60))], bill_no="R1")      # 0.7 kg = 1 pack and a bit
    buy(client, [pl(6, 1500, 5000, batch_no="R2", expiry_date=ymd(70))], bill_no="R2")     # 1.5 kg = 3 packs
    ids = batch_ids(db)
    r = sale(client, [{"item_id": 7, "qty_milli": 3000, "auto_batch": True}], 10500)       # 3 packs of 500 g
    assert r.status_code == 201, r.text
    assert [(l["batch_id"], l["qty_milli"]) for l in r.json()["lines"]] == [(ids["R1"], 1000), (ids["R2"], 2000)]
    assert q(db, "SELECT batch_id, qty_change_milli FROM stock_movements WHERE reason='sale' ORDER BY id") == [(ids["R1"], -500), (ids["R2"], -1000)]
    assert_books_ok(client)


def test_a_split_line_is_priced_once_so_the_batch_lines_add_up_to_the_unsplit_total(env):
    client, db = env
    run(db, "UPDATE settings SET value='no' WHERE key='round_bills_to_rupee'")   # so the Rs 0.95 total is not rounded to Rs 1
    # Rs 1.00 item, 5% discount, 1 unit taken as two half-unit batches. Priced half by half each half would be
    # 48 paise (47.5 rounds up), 96 in all, a paisa more than the single line; priced once it is 95 and splits 48 + 47.
    buy(client, [pl(9, 500, 50, batch_no="H1", expiry_date=ymd(30))], bill_no="H1")
    buy(client, [pl(9, 500, 50, batch_no="H2", expiry_date=ymd(40))], bill_no="H2")
    buy(client, [pl(9, 1000, 50, batch_no="BIG", expiry_date=ymd(400))], bill_no="H3")
    ids = batch_ids(db)
    split = {"item_id": 9, "qty_milli": 1000, "discount_bp": 500, "auto_batch": True}
    single = {"item_id": 9, "qty_milli": 1000, "discount_bp": 500, "batch_id": ids["BIG"]}
    p_split = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [split]}).json()
    p_single = client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [single]}).json()
    assert p_single["net_total"] == 95 and p_split["net_total"] == 95
    assert [(l["batch_id"], l["qty_milli"]) for l in p_split["lines"]] == [(ids["H1"], 500), (ids["H2"], 500)]
    assert [l["line_total"] for l in p_split["lines"]] == [48, 47]
    assert sum(l["discount"] for l in p_split["lines"]) == 5 and sum(l["gross"] for l in p_split["lines"]) == 100
    r = sale(client, [split], 95)
    assert r.status_code == 201, r.text
    lines = r.json()["lines"]
    assert [l["line_total"] for l in lines] == [48, 47] and r.json()["net_total"] == 95
    assert sum(l["discount"] for l in lines) == 5 and sum(l["taxable"] for l in lines) == 95
    assert_books_ok(client)


def test_a_split_line_with_gst_keeps_discount_tax_and_total_identical_to_the_unsplit_line(env):
    client, db = env
    buy(client, [pl(10, 300, 2000, batch_no="C1", expiry_date=ymd(30))], bill_no="C1")
    buy(client, [pl(10, 300, 2000, batch_no="C2", expiry_date=ymd(40))], bill_no="C2")
    buy(client, [pl(10, 400, 2000, batch_no="C3", expiry_date=ymd(50))], bill_no="C3")
    buy(client, [pl(10, 5000, 2000, batch_no="CBIG", expiry_date=ymd(400))], bill_no="C4")
    ids = batch_ids(db)
    for mode in ("inclusive", "exclusive"):
        for qty in (1000, 1000 - 1, 700):                                      # 0.7 / 0.999 of a unit take 2-3 batches
            base = {"item_id": 10, "qty_milli": qty, "discount_bp": 700}
            body = {"cashier_id": 2, "tax_mode": mode}
            a = client.post("/api/bills/preview", json={**body, "lines": [{**base, "auto_batch": True}]}).json()
            b = client.post("/api/bills/preview", json={**body, "lines": [{**base, "batch_id": ids["CBIG"]}]}).json()
            assert len(a["lines"]) > 1 and len(b["lines"]) == 1
            for key in ("taxable", "cgst", "sgst", "igst", "sum_of_lines", "round_off", "net_total"):
                assert a[key] == b[key], (mode, qty, key, a[key], b[key])
            assert sum(l["discount"] for l in a["lines"]) == b["lines"][0]["discount"]
            assert sum(l["gross"] for l in a["lines"]) == b["lines"][0]["gross"]
            for l in a["lines"]:
                assert l["line_total"] == l["taxable"] + 2 * l["cgst"] and min(l["taxable"], l["cgst"], l["discount"]) >= 0
    posted = sale(client, [{"item_id": 10, "qty_milli": 1000, "discount_bp": 700, "auto_batch": True}],
                  client.post("/api/bills/preview", json={"cashier_id": 2, "lines": [{"item_id": 10, "qty_milli": 1000, "discount_bp": 700, "batch_id": ids["CBIG"]}]}).json()["net_total"])
    assert posted.status_code == 201, posted.text
    assert len(posted.json()["lines"]) == 3
    assert_books_ok(client)


def test_auto_batch_on_an_item_that_does_not_track_expiry_changes_nothing(env):
    client, db = env
    buy(client, [pl(2, 5000, 5000)], bill_no="TEA1")
    r = sale(client, [{"item_id": 2, "qty_milli": 2000, "auto_batch": True}], 44000)
    assert r.status_code == 201, r.text
    assert [(l["batch_id"], l["qty_milli"]) for l in r.json()["lines"]] == [(None, 2000)]


# =====================================================================
# Costing of an increase: average cost, and the master price only when there is no stock
# =====================================================================
def test_an_increase_on_stock_with_zero_value_is_added_at_zero_value_not_the_master_price(env):
    client, db = env
    raw_movement(db, 4, 5000, 0)                                              # SALT: 5 on hand, carrying value 0; master price Rs 20
    r = adjust(client, [ln(4, 1000)], reason="Found")
    assert r.status_code == 201, r.text
    assert q(db, "SELECT qty_change_milli, value_change FROM stock_movements WHERE ref_table='stock_adjustment'") == [(1000, 0)]
    assert r.json()["journal_entry_id"] is None
    assert q(db, "SELECT COUNT(*) FROM journal_entries") == [(0,)]


def test_an_increase_on_a_negative_carrying_value_is_refused(env):
    client, db = env
    raw_movement(db, 4, 5000, 0)
    raw_movement(db, 4, -1000, -500)                                          # 4 on hand, value -Rs 5.00
    before = snapshot(db)
    r = adjust(client, [ln(4, 1000)])
    assert r.status_code == 409 and "negative" in r.json()["detail"].lower(), r.text
    assert snapshot(db) == before


def test_an_increase_with_nothing_on_hand_still_uses_the_master_price_after_stock_was_used_up(env):
    client, db = env
    buy(client, [pl(4, 2000, 1500)])
    assert adjust(client, [ln(4, -2000)], kind="wastage").status_code == 201
    assert adjust(client, [ln(4, 1000)]).status_code == 201
    assert q(db, "SELECT value_change FROM stock_movements WHERE ref_table='stock_adjustment' ORDER BY id DESC LIMIT 1") == [(2000,)]
    assert_books_ok(client)


# =====================================================================
# Batches made by adjustments, and unbatched stock moved into a batch
# =====================================================================
def test_unbatched_opening_stock_of_a_tracked_item_can_be_moved_into_a_new_batch_and_then_sold(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400)], bill_no="MK0")                           # 4 units with no batch
    assert sale(client, [{"item_id": 3, "qty_milli": 1000, "auto_batch": True}], 2400).status_code == 400   # stuck, as the audit found
    value_before = q(db, "SELECT SUM(value_change) FROM stock_movements WHERE item_id=3")
    entries_before = q(db, "SELECT COUNT(*) FROM journal_entries")
    r = adjust(client, [nb(3, 4000, "OPEN1", ymd(120))], kind="batch_assign", reason="Opening stock into a batch")
    assert r.status_code == 201, r.text
    assert r.json()["journal_entry_id"] is None and r.json()["value_change"] == 0
    assert q(db, "SELECT COUNT(*) FROM journal_entries") == entries_before     # no accounting effect
    assert q(db, "SELECT SUM(value_change) FROM stock_movements WHERE item_id=3") == value_before
    assert stock(client, 3)["qty_milli"] == 4000
    assert q(db, "SELECT batch_no, expiry_date, qty_milli FROM batch_stock") == [("OPEN1", ymd(120), 4000)]
    assert q(db, "SELECT COALESCE(SUM(qty_change_milli),0) FROM stock_movements WHERE item_id=3 AND batch_id IS NULL") == [(0,)]
    assert sale(client, [{"item_id": 3, "qty_milli": 1000, "auto_batch": True}], 2400).status_code == 201
    assert_books_ok(client)


def test_a_partial_move_into_an_existing_batch_takes_a_proportional_share_of_the_value(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400)], bill_no="MK0")                           # 4 unbatched, Rs 96.00
    ids = milk_batches(client, db)                                            # plus 15 in batches
    total_value = q(db, "SELECT SUM(value_change) FROM stock_movements WHERE item_id=3")
    r = adjust(client, [ln(3, 3000, ids["M1"])], kind="batch_assign", reason="Count")
    assert r.status_code == 201, r.text
    assert q(db, "SELECT qty_milli FROM batch_stock WHERE batch_id=?", (ids["M1"],)) == [(8000,)]
    assert q(db, "SELECT COALESCE(SUM(qty_change_milli),0) FROM stock_movements WHERE item_id=3 AND batch_id IS NULL") == [(1000,)]
    assert q(db, "SELECT SUM(value_change) FROM stock_movements WHERE item_id=3") == total_value
    assert adjust(client, [ln(3, 2000, ids["M1"])], kind="batch_assign").status_code == 400   # only 1 unbatched unit is left
    assert_books_ok(client)


def test_moving_into_a_batch_is_checked_and_a_failure_saves_nothing_including_a_new_batch(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400)], bill_no="MK0")
    ids = milk_batches(client, db)
    buy(client, [pl(2, 5000, 5000, batch_no="TB1", expiry_date=ymd(100))], bill_no="TEA1")
    ids = batch_ids(db)
    before = snapshot(db), q(db, "SELECT COUNT(*) FROM item_batches")
    bad = [
        [nb(3, 5000, "BIG", ymd(90))],                                        # more than the 4 unbatched
        [nb(3, -1000, "NEG", ymd(90))],                                       # a move is a positive quantity
        [ln(3, 1000)],                                                        # no batch named
        [{"item_id": 3, "batch_id": ids["M1"], "qty_change_milli": 1000, "new_batch": {"batch_no": "BOTH", "expiry_date": None}}],
        [ln(3, 1000, ids["TB1"])],                                            # another item's batch
        [ln(3, 1000, 9999)],                                                  # unknown batch
        [nb(3, 1000, "M1", ymd(90))],                                         # that batch number already exists for this item
        [nb(3, 1000, "BADDATE", "2026-02-30")],                               # not a real date
        [nb(3, 3000, "OK1", ymd(90)), nb(3, 3000, "OK2", ymd(90))],           # the second line fails after the first created a batch
        [nb(8, 1000, "FREE1")],                                               # item has nothing unbatched to move
    ]
    for lines in bad:
        r = adjust(client, lines, kind="batch_assign", reason="Move")
        assert r.status_code == 400, (lines, r.status_code, r.text)
        assert (snapshot(db), q(db, "SELECT COUNT(*) FROM item_batches")) == before, lines
    assert adjust(client, [nb(3, 1000, "OK3", ymd(90))], kind="batch_assign", user=2).status_code == 403   # a cashier cannot
    assert adjust(client, [nb(3, 1000, "OK3", ymd(90))], kind="batch_assign", user=4).status_code == 201   # a manager can
    assert_books_ok(client)


def test_a_pack_cannot_be_moved_into_a_batch_and_a_batch_move_needs_the_period_open(env):
    client, db = env
    buy(client, [pl(1, 4000, 10000)])
    assert adjust(client, [nb(5, 1000, "P1", ymd(30))], kind="batch_assign").status_code == 400            # DAL500 is a pack of DAL
    run(db, "UPDATE settings SET value = ? WHERE key='period_locked_through'", (ymd(0),))
    assert adjust(client, [nb(1, 1000, "L1", ymd(30))], kind="batch_assign").status_code == 400


def test_an_adjustment_can_create_a_batch_for_added_stock_but_not_for_a_reduction(env):
    client, db = env
    r = adjust(client, [nb(3, 2000, "FOUND1", ymd(45))], reason="Found in the store room")
    assert r.status_code == 201, r.text
    assert q(db, "SELECT batch_no, expiry_date, qty_milli FROM batch_stock") == [("FOUND1", ymd(45), 2000)]
    buy(client, [pl(1, 4000, 10000)], bill_no="D1")
    before = snapshot(db), q(db, "SELECT COUNT(*) FROM item_batches")
    assert adjust(client, [nb(1, -1000, "NOPE")], kind="wastage").status_code == 400
    assert adjust(client, [nb(1, -1000, "NOPE")]).status_code == 400
    assert (snapshot(db), q(db, "SELECT COUNT(*) FROM item_batches")) == before
    assert sale(client, [{"item_id": 3, "qty_milli": 1000, "auto_batch": True}], 2400).status_code == 201
    assert_books_ok(client)


def test_a_batch_move_replays_by_idempotency_key_without_creating_a_second_batch(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400)], bill_no="MK0")
    lines = [nb(3, 4000, "OPEN1", ymd(120))]
    first = adjust(client, lines, kind="batch_assign", key="move-1")
    again = adjust(client, lines, kind="batch_assign", key="move-1")
    assert first.status_code == 201 and again.status_code == 200 and again.headers.get("Idempotent-Replay") == "true"
    assert q(db, "SELECT COUNT(*) FROM item_batches") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM stock_movements WHERE ref_table='stock_adjustment'") == [(2,)]


def test_the_expiry_report_with_zero_days_lists_only_batches_already_expired(env):
    client, db = env
    buy(client, [pl(3, 1000, 2400, batch_no="E", expiry_date=ymd(-1))], bill_no="K1")
    buy(client, [pl(3, 1000, 2400, batch_no="T", expiry_date=ymd(0))], bill_no="K2")
    buy(client, [pl(3, 1000, 2400, batch_no="N", expiry_date=ymd(1))], bill_no="K3")
    assert [r["batch_no"] for r in client.get("/api/batches/expiry?days=0").json()] == ["E"]
    assert [r["batch_no"] for r in client.get("/api/batches/expiry?days=1").json()] == ["E", "T", "N"]
    today_row = [r for r in client.get("/api/batches/expiry?days=1").json() if r["batch_no"] == "T"][0]
    assert today_row["status"] == "expiring" and today_row["days_to_expiry"] == 0


# =====================================================================
# Request-body validation (FastAPI / pydantic)
# =====================================================================
def test_adjustment_body_validation(env):
    client, db = env
    buy(client, [pl(1, 10000, 10000)])
    base = {"user_id": 1, "kind": "adjustment", "adjustment_reason": "Count", "lines": [ln(1, -1000)]}
    hdr = {"Idempotency-Key": "v-1"}
    before = snapshot(db)
    bad_bodies = [
        {**base, "lines": [ln(1, -1.5)]},                       # no floats for quantity
        {**base, "lines": [ln(1, "1000")]},                     # no strings either
        {**base, "adjustment_reason": ""},
        {**base, "adjustment_reason": None},
        {**base, "kind": "gift"},
        {**base, "lines": []},
        {**base, "override_by": 1},                             # there is no negative-stock override in C5
        {**base, "lines": [{**ln(1, -1000), "override_by": 1}]},
        {**base, "lines": [ln(1, -1000, 0)]},                   # batch ids start at 1
    ]                                                           # (user_id is not part of the body any more: the actor is the logged-in user)
    for body in bad_bodies:
        assert client.post("/api/stock-adjustments", json=body, headers=hdr).status_code == 422, body
    assert snapshot(db) == before


def test_batch_fields_validation(env):
    client, db = env
    buy(client, [pl(3, 4000, 2400)], bill_no="MK0")
    base = {"user_id": 1, "kind": "batch_assign", "adjustment_reason": "Move", "lines": [nb(3, 1000, "V1", ymd(30))]}
    hdr = {"Idempotency-Key": "bv-1"}
    before = snapshot(db)
    bad = [
        {**base, "lines": [{**nb(3, 1000, "V1"), "new_batch": {"batch_no": "V1", "expiry_date": "soon"}}]},
        {**base, "lines": [{**nb(3, 1000, "V1"), "new_batch": {"batch_no": "", "expiry_date": None}}]},
        {**base, "lines": [{**nb(3, 1000, "   "), "new_batch": {"batch_no": "   ", "expiry_date": None}}]},   # blank once trimmed
        {**base, "lines": [{**nb(3, 1000, "V1"), "new_batch": {"batch_no": "V1", "extra": 1}}]},
        {**base, "lines": [{**nb(3, 1000, "V1"), "new_batch": "V1"}]},
    ]
    for body in bad:
        assert client.post("/api/stock-adjustments", json=body, headers=hdr).status_code == 422, body
    for value in ("yes", 1, None):
        r = client.post("/api/bills", json={"cashier_id": 2, "lines": [{"item_id": 3, "qty_milli": 1000, "auto_batch": value}],
                                            "payments": [{"mode": "cash", "amount": 2400}]},
                        headers={"Idempotency-Key": f"c5-bill-invalid-batch-{value}"})
        assert r.status_code == 422, value
    assert snapshot(db) == before
