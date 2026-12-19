"""Module 3: purchases, stock, supplier payments. Every test uses a throwaway database built from schema.sql."""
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

from fastapi.testclient import TestClient  # noqa: E402

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import payments, purchasing  # noqa: E402
from app.services.db import Db  # noqa: E402
from app.services.errors import ServiceError  # noqa: E402
from app.services.money import div_half_up, purchase_line_amounts  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    db_path = tmp_path / "test.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(
        """
        INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(4,'Viewer','viewer');
        INSERT INTO users(id,name,role,active) VALUES (3,'Gone','cashier',0);
        INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
        INSERT INTO suppliers(id,code,name,active) VALUES (2,'SUP002','Old Supplier',0);
        INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (1,'RICE','Rice 10kg','Bag',65000,500,0);
        INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,allow_fraction) VALUES (2,'DAL','Dal loose','kg',12000,0,1);
        INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,base_item_id,base_units_milli) VALUES (3,'RICE5','Rice 5kg','Bag',33000,500,1,500);
        INSERT INTO items(id,sku,name,unit,sell_price,active) VALUES (4,'OLD','Old item','Pack',100,0);
        """
    )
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


def purchase(**over):
    body = {"supplier_id": 1, "bill_no": "B1", "bill_date": "2026-11-01", "supply_type": "intra",
            "payment_mode": "credit", "lines": [{"item_id": 1, "qty_milli": 2000, "unit_cost": 50000}]}
    body.update(over)
    return body


def post_purchase(client, **over):
    """Create, review and post a purchase; returns the posted purchase."""
    created = client.post("/api/purchases", json=purchase(**over))
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
    posted = client.post(f"/api/purchases/{pid}/post", json={"user_id": 1})
    assert posted.status_code == 200, posted.text
    return posted.json()


def supplier_payment(client, body):
    return client.post("/api/supplier-payments", json=body, headers={"Idempotency-Key": f"module3-{uuid4()}"})


# ---------- money maths ----------
def test_div_half_up_rounds_ties_up():
    assert div_half_up(5, 10) == 1 and div_half_up(4, 10) == 0 and div_half_up(15, 10) == 2


def test_purchase_line_amounts_intra_and_inter():
    assert purchase_line_amounts(2000, 50000, 500, "intra") == {
        "taxable": 100000, "cgst": 2500, "sgst": 2500, "igst": 0, "line_total": 105000}
    assert purchase_line_amounts(2000, 50000, 500, "inter") == {
        "taxable": 100000, "cgst": 0, "sgst": 0, "igst": 5000, "line_total": 105000}
    # 1.5 kg at Rs 90 = Rs 135.00; 5% GST = 6.75, each half 3.375 -> 3.38 (338 paise)
    line = purchase_line_amounts(1500, 9000, 500, "intra")
    assert line["taxable"] == 13500 and line["cgst"] == 338 and line["sgst"] == 338
    assert purchase_line_amounts(1, 1, 0, "intra")["taxable"] == 0


# ---------- draft purchases ----------
def test_create_draft_calculates_totals_and_uses_item_gst_rate(client):
    r = client.post("/api/purchases", json=purchase())
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "draft" and body["taxable"] == 100000 and body["cgst"] == 2500
    assert body["total"] == 105000 and body["reviewed_by"] is None
    assert body["lines"][0]["gst_rate_bp"] == 500 and body["lines"][0]["line_total"] == 105000
    assert client.get(f"/api/purchases/{body['id']}").json() == body
    assert len(client.get("/api/purchases?status=draft").json()) == 1
    assert client.get("/api/purchases?status=posted").json() == []


def test_draft_validation_failures(client):
    lines = [{"item_id": 1, "qty_milli": 1000, "unit_cost": 100}]
    assert client.post("/api/purchases", json=purchase(lines=[])).status_code == 422
    assert client.post("/api/purchases", json=purchase(supply_type="abroad")).status_code == 422
    assert client.post("/api/purchases", json=purchase(bill_date="01-11-2026")).status_code == 422
    assert client.post("/api/purchases", json=purchase(bill_no=" ")).status_code == 422
    assert client.post("/api/purchases", json=purchase(surprise=1)).status_code == 422
    for bad in ({"item_id": 1, "qty_milli": 0, "unit_cost": 100},
                {"item_id": 1, "qty_milli": 1000, "unit_cost": -1},
                {"item_id": 1, "qty_milli": 1000, "unit_cost": 99.5}):
        assert client.post("/api/purchases", json=purchase(lines=[bad])).status_code == 422
    assert client.post("/api/purchases", json=purchase(lines=lines)).status_code == 201


def test_draft_reference_rules(client):
    one = [{"item_id": 1, "qty_milli": 1000, "unit_cost": 100}]
    assert client.post("/api/purchases", json=purchase(supplier_id=99)).status_code == 400
    assert client.post("/api/purchases", json=purchase(supplier_id=2)).status_code == 400  # inactive supplier
    for item_id in (99, 4, 3):  # missing, inactive, pack
        r = client.post("/api/purchases", json=purchase(lines=[{"item_id": item_id, "qty_milli": 1000, "unit_cost": 1}]))
        assert r.status_code == 400, item_id
    assert client.post("/api/purchases", json=purchase(lines=one)).status_code == 201


def test_duplicate_supplier_bill_is_409(client):
    client.post("/api/purchases", json=purchase())
    assert client.post("/api/purchases", json=purchase()).status_code == 409


def test_edit_draft_replaces_lines_and_clears_review(client):
    pid = client.post("/api/purchases", json=purchase()).json()["id"]
    client.post(f"/api/purchases/{pid}/review", json={"user_id": 1})
    new_lines = [{"item_id": 1, "qty_milli": 3000, "unit_cost": 50000}]
    r = client.put(f"/api/purchases/{pid}", json=purchase(lines=new_lines))
    assert r.status_code == 200
    assert r.json()["total"] == 157500 and len(r.json()["lines"]) == 1 and r.json()["reviewed_by"] is None
    # needs a fresh review before posting
    assert client.post(f"/api/purchases/{pid}/post", json={"user_id": 1}).status_code == 400


def test_review_rules(client):
    pid = client.post("/api/purchases", json=purchase()).json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 3}).status_code == 401  # inactive user: cannot log in
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 99}).status_code == 401   # unknown user: cannot log in
    r = client.post(f"/api/purchases/{pid}/review", json={"user_id": 1})
    assert r.status_code == 200 and r.json()["reviewed_by"] == 1 and r.json()["reviewed_at"]
    assert client.post("/api/purchases/99/review", json={"user_id": 1}).status_code == 404


def test_purchase_not_found(client):
    assert client.get("/api/purchases/99").status_code == 404
    assert client.put("/api/purchases/99", json=purchase()).status_code == 404
    assert client.post("/api/purchases/99/post", json={"user_id": 1}).status_code == 404


# ---------- posting ----------
def test_post_requires_review_and_changes_nothing_when_refused(client):
    pid = client.post("/api/purchases", json=purchase()).json()["id"]
    r = client.post(f"/api/purchases/{pid}/post", json={"user_id": 1})
    assert r.status_code == 400 and "reviewed" in r.json()["detail"]
    assert client.get(f"/api/purchases/{pid}").json()["status"] == "draft"
    assert client.get("/api/stock/1").json()["qty_milli"] == 0
    assert client.get("/api/stock/reconciliation").json()["ledger_paise"] == 0



def test_discard_draft_purchase_removes_only_unposted_rows_and_releases_references(env):
    client, db_path = env
    created = client.post("/api/purchases", json=purchase(lines=[{"item_id": 2, "qty_milli": 2000, "unit_cost": 50000}]))
    assert created.status_code == 201, created.text
    purchase_id = created.json()["id"]

    discarded = client.delete(f"/api/purchases/{purchase_id}")
    assert discarded.status_code == 200, discarded.text
    assert discarded.json() == {"id": purchase_id, "status": "discarded"}
    assert client.get(f"/api/purchases/{purchase_id}").status_code == 404
    assert client.get("/api/purchases?status=draft").json() == []
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM journal_entries WHERE source_type='purchase'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM item_batches").fetchone()[0] == 0
    con.close()
    assert client.get("/api/payables/balances/1").json()["balance"] == 0
    assert client.post("/api/items/2/deactivate").status_code == 200
    assert client.post("/api/suppliers/1/deactivate").status_code == 200



def test_discard_and_post_serialize_without_orphaned_stock_or_journal(env, monkeypatch):
    client, db_path = env
    created = client.post("/api/purchases", json=purchase())
    assert created.status_code == 201, created.text
    purchase_id = created.json()["id"]
    assert client.post(f"/api/purchases/{purchase_id}/review", json={"user_id": 1}).status_code == 200

    entered_post_read = threading.Event()
    release_post = threading.Event()
    original_get_purchase = purchasing.get_purchase
    first_call = []
    call_guard = threading.Lock()

    def pause_after_post_read(db, requested_id):
        result = original_get_purchase(db, requested_id)
        should_pause = False
        with call_guard:
            if requested_id == purchase_id and not first_call:
                first_call.append(True)
                should_pause = True
        if should_pause:
            entered_post_read.set()
            assert release_post.wait(5), "post/discard race gate timed out"
        return result

    monkeypatch.setattr(purchasing, "get_purchase", pause_after_post_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        post_future = pool.submit(client.post, f"/api/purchases/{purchase_id}/post", json={"user_id": 1})
        assert entered_post_read.wait(5), "post did not reach its purchase read"
        discard_future = pool.submit(client.delete, f"/api/purchases/{purchase_id}")
        time.sleep(0.15)
        assert not discard_future.done(), "discard was not serialized behind the posting transaction"
        release_post.set()
        posted = post_future.result(timeout=5)
        discarded = discard_future.result(timeout=5)

    assert posted.status_code == 200, posted.text
    assert discarded.status_code == 409, discarded.text
    assert client.get(f"/api/purchases/{purchase_id}").json()["status"] == "posted"
    assert client.get("/api/stock/1").json()["qty_milli"] == 2000
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM purchases WHERE id=? AND status='posted'", (purchase_id,)).fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM stock_movements WHERE ref_table='purchases' AND ref_id=?", (purchase_id,)).fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM journal_entries WHERE source_type='purchase' AND source_ref=? AND status='posted'", (str(purchase_id),)).fetchone()[0] == 1
    con.close()

def test_reviewed_draft_can_be_discarded_but_posted_purchase_cannot(client):
    draft = client.post("/api/purchases", json=purchase()).json()
    purchase_id = draft["id"]
    assert client.post(f"/api/purchases/{purchase_id}/review", json={"user_id": 1}).status_code == 200
    assert client.delete(f"/api/purchases/{purchase_id}").status_code == 200

    posted = post_purchase(client, bill_no="KEEP-POSTED")
    response = client.delete(f"/api/purchases/{posted['id']}")
    assert response.status_code == 409, response.text
    assert client.get(f"/api/purchases/{posted['id']}").json()["status"] == "posted"
    assert client.get("/api/stock/1").json()["qty_milli"] == 2000


def test_discard_unknown_purchase_is_404(client):
    assert client.delete("/api/purchases/999").status_code == 404

def test_post_adds_stock_value_and_balances_the_books(client):
    posted = post_purchase(client)
    assert posted["status"] == "posted"
    stock = client.get("/api/stock/1").json()
    assert stock["qty_milli"] == 2000 and stock["value_paise"] == 100000 and stock["avg_cost_paise_per_unit"] == 50000
    recon = client.get("/api/stock/reconciliation").json()
    assert recon["ok"] is True and recon["ledger_paise"] == 100000 and recon["unbalanced_entries"] == []
    assert client.get("/api/payables/balances/1").json()["balance"] == 105000   # credit purchase: we owe the total


def test_post_twice_and_edit_after_post_are_409(client):
    posted = post_purchase(client)
    pid = posted["id"]
    assert client.post(f"/api/purchases/{pid}/post", json={"user_id": 1}).status_code == 409
    assert client.put(f"/api/purchases/{pid}", json=purchase()).status_code == 409
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 409


def test_cash_purchase_does_not_change_supplier_balance(client):
    post_purchase(client, payment_mode="cash")
    assert client.get("/api/payables/balances/1").json()["balance"] == 0
    assert client.get("/api/stock/reconciliation").json()["ok"] is True


def test_loose_item_inter_state_purchase_with_expiry_batch(env):
    client, db_path = env
    posted = post_purchase(client, bill_no="B2", supply_type="inter", payment_mode="bank", lines=[
        {"item_id": 2, "qty_milli": 12500, "unit_cost": 9000, "gst_rate_bp": 1200, "expiry_date": "2027-03-01"}])
    assert posted["igst"] == 13500 and posted["total"] == 126000 and posted["cgst"] == 0
    assert client.get("/api/stock/2").json()["qty_milli"] == 12500
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT batch_no, expiry_date FROM item_batches").fetchall() == [("B2", "2027-03-01")]
    assert con.execute("SELECT qty_milli FROM batch_stock").fetchone()[0] == 12500
    con.close()


def test_post_failure_rolls_back_everything(env):
    client, db_path = env
    # 1.5 bags of a count item: the stock rule rejects it while posting
    pid = client.post("/api/purchases", json=purchase(lines=[{"item_id": 1, "qty_milli": 1500, "unit_cost": 50000}])).json()["id"]
    client.post(f"/api/purchases/{pid}/review", json={"user_id": 1})
    r = client.post(f"/api/purchases/{pid}/post", json={"user_id": 1})
    assert r.status_code == 400 and "Fractional" in r.json()["detail"]
    assert client.get(f"/api/purchases/{pid}").json()["status"] == "draft"
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0] == 0
    con.close()


def test_locked_period_blocks_posting(env):
    client, db_path = env
    con = sqlite3.connect(db_path)
    con.execute("UPDATE settings SET value='2026-11-05' WHERE key='period_locked_through'")
    con.commit()
    con.close()
    pid = client.post("/api/purchases", json=purchase(bill_date="2026-11-03")).json()["id"]
    client.post(f"/api/purchases/{pid}/review", json={"user_id": 1})
    r = client.post(f"/api/purchases/{pid}/post", json={"user_id": 1})
    assert r.status_code == 400 and "locked" in r.json()["detail"].lower()
    assert client.get(f"/api/purchases/{pid}").json()["status"] == "draft"


# ---------- stock ----------
def test_stock_list_and_not_found(client):
    rows = client.get("/api/stock").json()
    assert [r["sku"] for r in rows] == ["RICE", "DAL", "RICE5", "OLD"]
    assert all(r["qty_milli"] == 0 for r in rows)
    assert client.get("/api/stock/99").status_code == 404
    assert client.get("/api/stock/reconciliation").json()["ok"] is True


# ---------- supplier payments ----------
def test_payment_with_allocation_and_balances(client):
    posted = post_purchase(client)
    r = supplier_payment(client, {
        "supplier_id": 1, "amount": 100000, "mode": "upi", "paid_at": "2026-11-10T10:00:00",
        "allocations": [{"purchase_id": posted["id"], "amount": 60000}]})
    assert r.status_code == 201, r.text
    pay = r.json()
    assert pay["payment_no"] == "SP-1" and pay["paid_at"] == "2026-11-10 10:00:00"
    assert pay["unallocated"] == 40000 and len(pay["allocations"]) == 1
    assert client.get("/api/payables/balances/1").json()["balance"] == 5000
    out = client.get("/api/payables/outstanding?supplier_id=1").json()
    assert out[0]["outstanding"] == 45000 and out[0]["due_date"] == "2026-11-16"
    assert client.get("/api/payables/unallocated").json()[0]["on_account"] == 40000
    assert client.get("/api/stock/reconciliation").json()["ok"] is True


def test_payment_numbers_increase(client):
    a = supplier_payment(client, {"supplier_id": 1, "amount": 100, "mode": "upi"}).json()
    b = supplier_payment(client, {"supplier_id": 1, "amount": 100, "mode": "upi"}).json()
    assert (a["payment_no"], b["payment_no"]) == ("SP-1", "SP-2")
    assert client.get("/api/payables/balances/1").json()["balance"] == -200  # paid on account
    assert len(client.get("/api/supplier-payments?supplier_id=1").json()) == 2


def test_viewers_cannot_create_supplier_payments_or_allocations(client):
    viewer = 4
    paid_purchase = post_purchase(client)
    payment = supplier_payment(client, {"supplier_id": 1, "amount": 1000, "mode": "upi"}).json()
    with client.acting_as(viewer):
        create = supplier_payment(client, {"supplier_id": 1, "amount": 100, "mode": "upi"})
        allocation = client.post(f"/api/supplier-payments/{payment['id']}/allocations",
                                 json={"purchase_id": paid_purchase["id"], "amount": 100})
    assert create.status_code == 403
    assert allocation.status_code == 403
    assert len(client.get("/api/supplier-payments?supplier_id=1").json()) == 1


def test_cash_supplier_payment_cannot_overdraw_ledger_and_success_uses_opening_cash(client):
    body = {"supplier_id": 1, "amount": 10001, "mode": "cash"}
    refused = supplier_payment(client, body)
    assert refused.status_code == 400 and "Not enough cash" in refused.json()["detail"]
    assert client.get("/api/supplier-payments?supplier_id=1").json() == []
    opening = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 10000})
    assert opening.status_code == 201, opening.text
    accepted = supplier_payment(client, {**body, "amount": 10000})
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["payment_no"] == "SP-1"
    cash = next(row for row in client.get("/api/reports/trial-balance").json() if row["code"] == "1000")
    assert cash["net"] == 0


def test_backdated_cash_supplier_payment_cannot_bypass_todays_cash_floor(client, monkeypatch):
    from app.services import payments as payment_service
    from app.services import c6_support
    # Pin today to Nov 22 in both services so the Nov 5 payment stays backdated and the owner
    # drawing (dated by c6_support.today_ist) lands on the same pinned day as the cash floor check.
    monkeypatch.setattr(payment_service, "now_ist", lambda: "2026-11-22 12:00:00")
    monkeypatch.setattr(c6_support, "now_ist", lambda: "2026-11-22 12:00:00")
    opening = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 10000})
    assert opening.status_code == 201, opening.text
    drawing = client.post("/api/cash-movements", json={"kind": "owner_drawing", "amount": 10000},
                          headers={"Idempotency-Key": "backdated-cash-floor-drawing"})
    assert drawing.status_code == 201, drawing.text

    refused = supplier_payment(client, {
        "supplier_id": 1, "amount": 10000, "mode": "cash", "paid_at": "2026-11-05T10:00:00",
    })
    assert refused.status_code == 400 and "Not enough cash" in refused.json()["detail"]
    assert client.get("/api/supplier-payments?supplier_id=1").json() == []
    cash = next(row for row in client.get("/api/reports/trial-balance").json() if row["code"] == "1000")
    assert cash["net"] == 0


def test_supplier_payment_first_post_in_locked_period_is_refused_without_consuming_key_or_number(client, env, monkeypatch):
    from app.services import payments as payment_service
    monkeypatch.setattr(payment_service, "now_ist", lambda: "2026-11-22 12:00:00")
    with sqlite3.connect(env[1]) as con:
        con.execute("UPDATE settings SET value='2026-11-15' WHERE key='period_locked_through'")

    body = {"supplier_id": 1, "amount": 100, "mode": "upi", "paid_at": "2026-11-10T10:00:00"}
    headers = {"Idempotency-Key": "supplier-payment-locked-period"}
    refused = client.post("/api/supplier-payments", json=body, headers=headers)
    assert refused.status_code == 400 and "locked" in refused.json()["detail"].lower()
    assert client.get("/api/supplier-payments?supplier_id=1").json() == []
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM journal_entries WHERE source_type='supplier_payment'").fetchone()[0] == 0

        # The rejected transaction did not save the key; after unlock, the same intent posts once as SP-1.
        con.execute("UPDATE settings SET value='' WHERE key='period_locked_through'")
    accepted = client.post("/api/supplier-payments", json=body, headers=headers)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["payment_no"] == "SP-1"


def test_concurrent_cash_supplier_payments_cannot_overdraw_ledger(env):
    client, db_path = env
    opening = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 10000})
    assert opening.status_code == 201, opening.text
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")
    gate = threading.Barrier(2)

    def pay(key):
        with engine.connect() as connection:
            gate.wait(timeout=5)
            try:
                result, replayed = payments.create_payment(Db(connection), {
                    "supplier_id": 1, "amount": 7000, "mode": "cash", "cashier_id": 2,
                }, key)
                return ("posted", result["payment_no"], replayed)
            except ServiceError as exc:
                return ("refused", exc.status_code, exc.detail)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda i: pay(f"competing-cash-payment-{i}"), range(2)))
    finally:
        engine.dispose()

    assert sum(result[0] == "posted" for result in results) == 1, results
    rejected = next(result for result in results if result[0] == "refused")
    assert rejected[1] == 400 and "Not enough cash" in rejected[2], results
    payments_list = client.get("/api/supplier-payments?supplier_id=1").json()
    assert len(payments_list) == 1 and payments_list[0]["payment_no"] == "SP-1"
    cash = next(row for row in client.get("/api/reports/trial-balance").json() if row["code"] == "1000")
    assert cash["net"] == 3000


def test_supplier_payment_rejects_a_future_paid_at_without_consuming_a_number(client):
    response = supplier_payment(client, {"supplier_id": 1, "amount": 100, "mode": "upi",
                                         "paid_at": "2099-01-01T00:00:00"})
    assert response.status_code == 400 and "future" in response.json()["detail"].lower()
    assert client.get("/api/supplier-payments?supplier_id=1").json() == []
    accepted = supplier_payment(client, {"supplier_id": 1, "amount": 100, "mode": "upi"})
    assert accepted.status_code == 201 and accepted.json()["payment_no"] == "SP-1"


def test_supplier_payment_rejects_timezone_aware_paid_at_at_the_api_boundary(client):
    response = supplier_payment(client, {
        "supplier_id": 1, "amount": 100, "mode": "upi", "paid_at": "2026-11-20T12:00:00+05:30",
    })
    assert response.status_code == 422
    assert "timezone offset" in response.json()["detail"]
    assert client.get("/api/supplier-payments?supplier_id=1").json() == []


def test_allocate_later_and_allocation_rules(client):
    first = post_purchase(client)
    second = post_purchase(client, bill_no="B2", bill_date="2026-11-02")
    cash = post_purchase(client, bill_no="B3", payment_mode="cash")
    draft_id = client.post("/api/purchases", json=purchase(bill_no="B4")).json()["id"]
    pay = supplier_payment(client, {
        "supplier_id": 1, "amount": 100000, "mode": "upi",
        "allocations": [{"purchase_id": first["id"], "amount": 60000}]}).json()
    url = f"/api/supplier-payments/{pay['id']}/allocations"

    def alloc(purchase_id, amount):
        return client.post(url, json={"purchase_id": purchase_id, "amount": amount, "user_id": 2})

    assert alloc(first["id"], 1000).status_code == 409            # one allocation per payment and purchase
    assert alloc(second["id"], 40001).status_code == 400          # more than the payment has left
    assert alloc(cash["id"], 100).status_code == 400              # cash purchases are not settled this way
    assert alloc(draft_id, 100).status_code == 400                # draft
    done = alloc(second["id"], 40000)
    assert done.status_code == 201 and done.json()["unallocated"] == 0
    assert alloc(second["id"], 1).status_code == 400              # the payment is now fully allocated
    over = supplier_payment(client, {"supplier_id": 1, "amount": 999999, "mode": "upi"}).json()
    r = client.post(f"/api/supplier-payments/{over['id']}/allocations",
                    json={"purchase_id": first["id"], "amount": 45001, "user_id": 2})
    assert r.status_code == 400 and "still owed" in r.json()["detail"]


def test_payment_validation_and_not_found(client):
    base = {"supplier_id": 1, "amount": 100, "mode": "cash"}
    assert client.post("/api/supplier-payments", json={**base, "amount": 0}).status_code == 422
    assert client.post("/api/supplier-payments", json={**base, "amount": 1.5}).status_code == 422
    assert client.post("/api/supplier-payments", json={**base, "mode": "credit"}).status_code == 422
    assert supplier_payment(client, {**base, "supplier_id": 99}).status_code == 400
    assert supplier_payment(client, {**base, "cashier_id": 3}).status_code == 401   # inactive: cannot log in
    assert client.get("/api/supplier-payments/99").status_code == 404
    assert client.post("/api/supplier-payments/99/allocations",
                       json={"purchase_id": 1, "amount": 1, "user_id": 2}).status_code == 404
    assert client.get("/api/payables/balances/99").status_code == 404


def test_inactive_supplier_with_opening_payable_can_still_be_paid(client):
    changed = client.put("/api/suppliers/2", json={"opening_balance":10000})
    assert changed.status_code == 200, changed.text
    opening = client.post("/api/opening", json={"as_of":"2026-11-01","user_id":1,"cash":1})
    assert opening.status_code == 201, opening.text
    payment = supplier_payment(client, {"supplier_id": 2, "amount": 1000, "mode": "upi"})
    assert payment.status_code == 201, payment.text
    assert client.get("/api/payables/balances/2").json()["balance"] == 9000


def test_supplier_payment_idempotency_replays_complete_post_allocation_response(client, env):
    posted = post_purchase(client)
    key = "supplier-payment-replay"
    body = {"supplier_id": 1, "amount": 100000, "mode": "upi", "paid_at": "2026-11-10T10:00:00",
            "allocations": [{"purchase_id": posted["id"], "amount": 60000}]}
    first = client.post("/api/supplier-payments", json=body, headers={"Idempotency-Key": key})
    replay = client.post("/api/supplier-payments", json=body, headers={"Idempotency-Key": key})
    assert first.status_code == 201, first.text
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json() == first.json()
    assert first.json()["payment_no"] == "SP-1" and len(first.json()["allocations"]) == 1
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM supplier_payment_allocations").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM journal_entries WHERE source_type='supplier_payment'").fetchone()[0] == 1


def test_supplier_payment_idempotency_rejects_changed_body_without_second_post(client, env):
    key = "supplier-payment-changed-body"
    first = client.post("/api/supplier-payments", json={"supplier_id": 1, "amount": 100, "mode": "upi"},
                        headers={"Idempotency-Key": key})
    changed = client.post("/api/supplier-payments", json={"supplier_id": 1, "amount": 101, "mode": "upi"},
                          headers={"Idempotency-Key": key})
    assert first.status_code == 201, first.text
    assert changed.status_code == 409, changed.text
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM journal_entries WHERE source_type='supplier_payment'").fetchone()[0] == 1


def test_supplier_payment_different_key_same_body_creates_distinct_payments(client):
    body = {"supplier_id": 1, "amount": 100, "mode": "upi"}
    first = client.post("/api/supplier-payments", json=body, headers={"Idempotency-Key": "payment-intent-a"})
    second = client.post("/api/supplier-payments", json=body, headers={"Idempotency-Key": "payment-intent-b"})
    assert first.status_code == 201 and second.status_code == 201
    assert (first.json()["payment_no"], second.json()["payment_no"]) == ("SP-1", "SP-2")


def test_supplier_payment_requires_idempotency_key(client, env):
    response = client.post("/api/supplier-payments", json={"supplier_id": 1, "amount": 100, "mode": "upi"})
    assert response.status_code == 422
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0] == 0


def test_supplier_payment_replay_skips_cash_floor_after_cash_is_spent(client, env):
    opening = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 10000})
    assert opening.status_code == 201, opening.text
    body = {"supplier_id": 1, "amount": 10000, "mode": "cash"}
    headers = {"Idempotency-Key": "cash-payment-replay-after-spend"}
    first = client.post("/api/supplier-payments", json=body, headers=headers)
    replay = client.post("/api/supplier-payments", json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    cash = next(row for row in client.get("/api/reports/trial-balance").json() if row["code"] == "1000")
    assert cash["net"] == 0
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0] == 1


def test_supplier_payment_replay_passes_supplier_and_future_date_prechecks(client, monkeypatch):
    from app.services import payments as payment_service
    monkeypatch.setattr(payment_service, "now_ist", lambda: "2026-11-21 12:00:00")
    body = {"supplier_id": 1, "amount": 100, "mode": "upi", "paid_at": "2026-11-21T11:00:00"}
    headers = {"Idempotency-Key": "payment-replay-past-date"}
    first = client.post("/api/supplier-payments", json=body, headers=headers)
    assert first.status_code == 201, first.text
    monkeypatch.setattr(payment_service, "now_ist", lambda: "2026-11-22 12:00:00")
    replay = client.post("/api/supplier-payments", json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()


def test_supplier_payment_replay_after_period_lock_does_not_repost(client, env):
    body = {"supplier_id": 1, "amount": 100, "mode": "upi"}
    headers = {"Idempotency-Key": "payment-replay-after-lock"}
    first = client.post("/api/supplier-payments", json=body, headers=headers)
    assert first.status_code == 201, first.text
    with sqlite3.connect(env[1]) as con:
        con.execute("UPDATE settings SET value='9999-12-31' WHERE key='period_locked_through'")
    replay = client.post("/api/supplier-payments", json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()


def test_supplier_payment_same_key_concurrent_requests_post_once(env):
    _client, db_path = env
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")
    gate = threading.Barrier(2)
    body = {"supplier_id": 1, "amount": 100, "mode": "upi", "cashier_id": 2, "paid_at": None,
            "notes": None, "allocations": []}

    def pay():
        with engine.connect() as connection:
            gate.wait(timeout=5)
            return payments.create_payment(Db(connection), body, "same-key-concurrent-payment")

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: pay(), range(2)))
    finally:
        engine.dispose()
    assert sorted(replayed for _document, replayed in results) == [False, True]
    assert results[0][0] == results[1][0]
    with sqlite3.connect(db_path) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM journal_entries WHERE source_type='supplier_payment'").fetchone()[0] == 1


def test_supplier_payment_same_key_from_another_user_conflicts(client, env):
    body = {"supplier_id": 1, "amount": 100, "mode": "upi"}
    headers = {"Idempotency-Key": "payment-cross-user"}
    first = client.post("/api/supplier-payments", json=body, headers=headers)
    assert first.status_code == 201, first.text
    with client.acting_as(2):
        replay = client.post("/api/supplier-payments", json=body, headers=headers)
    assert replay.status_code == 409, replay.text
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0] == 1


def test_supplier_payment_omitted_paid_at_replays_same_payment(client):
    body = {"supplier_id": 1, "amount": 100, "mode": "upi"}
    headers = {"Idempotency-Key": "payment-omitted-date"}
    first = client.post("/api/supplier-payments", json=body, headers=headers)
    replay = client.post("/api/supplier-payments", json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()


def test_supplier_payment_key_cannot_be_reused_on_another_endpoint(client, env):
    key = "payment-cross-endpoint"
    expense = client.post("/api/expenses", json={"category_code": "5100", "amount": 100, "mode": "bank",
                                                  "description": "Cross-endpoint test"},
                          headers={"Idempotency-Key": key})
    assert expense.status_code == 201, expense.text
    payment = client.post("/api/supplier-payments", json={"supplier_id": 1, "amount": 100, "mode": "upi"},
                          headers={"Idempotency-Key": key})
    assert payment.status_code == 409, payment.text
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payments").fetchone()[0] == 0


def test_supplier_payment_replay_does_not_reinsert_allocations(client, env):
    purchase_row = post_purchase(client)
    body = {"supplier_id": 1, "amount": 100000, "mode": "upi",
            "allocations": [{"purchase_id": purchase_row["id"], "amount": 60000}]}
    headers = {"Idempotency-Key": "payment-allocation-replay"}
    first = client.post("/api/supplier-payments", json=body, headers=headers)
    replay = client.post("/api/supplier-payments", json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    assert len(replay.json()["allocations"]) == 1
    with sqlite3.connect(env[1]) as con:
        assert con.execute("SELECT COUNT(*) FROM supplier_payment_allocations").fetchone()[0] == 1


def test_draft_purchase_blocks_item_and_supplier_deactivation_until_posted(client):
    body = purchase(
        bill_no="DRAFT-BLOCKS-DEACTIVATION",
        payment_mode="credit",
        lines=[{"item_id": 2, "qty_milli": 2000, "unit_cost": 9000}],
    )
    draft = client.post("/api/purchases", json=body)
    assert draft.status_code == 201, draft.text
    purchase_id = draft.json()["id"]
    item_block = client.post("/api/items/2/deactivate")
    supplier_block = client.post("/api/suppliers/1/deactivate")
    assert item_block.status_code == supplier_block.status_code == 409
    assert "discard" in item_block.json()["detail"].lower()
    assert "discard" in supplier_block.json()["detail"].lower()
    assert client.get("/api/items/2").json()["active"] == 1
    assert client.get("/api/suppliers/1").json()["active"] == 1

    review = client.post(f"/api/purchases/{purchase_id}/review", json={"user_id": 1})
    assert review.status_code == 200, review.text
    posted = client.post(f"/api/purchases/{purchase_id}/post", json={"user_id": 1})
    assert posted.status_code == 200, posted.text
    assert client.post("/api/items/2/deactivate").status_code == 200
    assert client.post("/api/suppliers/1/deactivate").status_code == 200
    stock = client.get("/api/stock/2").json()
    assert stock["qty_milli"] == 2000 and stock["active"] == 0
    assert client.get("/api/payables/balances/1").json()["balance"] == 18000
