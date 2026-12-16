"""Priority 1 / group 1: sales approvals in checkout (insufficient-stock override and high-discount approval). Written first.

Role policy: Owner or Manager can approve; a Cashier can ask for approval but cannot approve their own; a Viewer cannot sell
and cannot approve. An approver other than the logged-in user proves it with their own PIN (approver_pin). PINs are never
stored, never logged and never put in audit details.

Characterization tests (green before the change) pin the existing discount and override rules. New behaviour, RED first:
  * POST /api/bills/preview lists stock_shortfalls so the screen can ask for approval before posting;
  * an insufficient-stock override writes an audit row (bill_stock_override_approved) naming approver, cashier and lines;
  * one approver covers every approval on a bill: a stock override approved by one person with a discount or buyer-GSTIN
    approval by another is refused with a clear 400 BEFORE any PIN is checked, so it cannot burn the approver's lockout count.
No accounting or tax calculation changes: the bill, stock, journal and GST rows must be byte-identical with or without audit.
"""
import json
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

OWNER, MANAGER, CASHIER, VIEWER, MANAGER_B, GONE = 1, 2, 3, 4, 5, 6
SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Manager','manager'),(3,'Cashier','cashier'),(4,'Viewer','viewer'),(5,'Manager B','manager');
INSERT INTO users(id,name,role,active) VALUES (6,'Gone manager','manager',0);
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (4,'BISC','Biscuit','Pack',10000,0),(5,'SOAP','Soap','Pc',5000,0);
INSERT INTO customers(id,code,name,gstin) VALUES (3,'C003','Mumbai trader','27AAPFU0939F1ZV');
"""
STOCK_ON_HAND = 2000        # milli-units of BISC bought in the fixture (2 packs)


def pin(uid: int) -> str:
    from authkit import pin_for
    return pin_for(uid)


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "p1g1-approvals.db"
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
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        with client.acting_as(OWNER):
            body = {"supplier_id": 1, "bill_no": "P-1", "bill_date": "2026-11-01", "supply_type": "intra", "payment_mode": "cash",
                    "lines": [{"item_id": 4, "qty_milli": STOCK_ON_HAND, "unit_cost": 6000}]}
            pid = client.post("/api/purchases", json=body).json()["id"]
            assert client.post(f"/api/purchases/{pid}/review", json={"user_id": OWNER}).status_code == 200
            assert client.post(f"/api/purchases/{pid}/post", json={"user_id": OWNER}).status_code == 200
        yield client, db_path
    app.dependency_overrides.clear()
    engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def dump_database(db_path) -> str:
    con = sqlite3.connect(db_path)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return "\n".join(str(row) for t in tables for row in con.execute(f"SELECT * FROM {t}"))
    finally:
        con.close()


def audit(db_path, action):
    return [{"user": u, "ref": r, "amount": a, "details": json.loads(d or "{}")}
            for u, r, d, a in q(db_path, "SELECT user_id, reference, details, amount FROM audit_log WHERE action=? ORDER BY id", (action,))]


def counts(db_path):
    return {t: q(db_path, f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("bills", "bill_lines", "payments", "idempotency_keys")} | {
        "sale_journals": q(db_path, "SELECT COUNT(*) FROM journal_entries WHERE source_type='sale'")[0][0],
        "sale_stock": q(db_path, "SELECT COUNT(*) FROM stock_movements WHERE reason='sale'")[0][0],
        "audit": q(db_path, "SELECT COUNT(*) FROM audit_log")[0][0],
        "locks": q(db_path, "SELECT COUNT(*) FROM settings WHERE key LIKE 'auth:lock:%'")[0][0],
    }


def call(client, uid, method, url, body=None, key=None):
    """Send exactly what is given as `uid`: no helper adds an approver PIN, so wrong and missing PINs can be tested."""
    headers = {"X-AxomKart-Request": "1", "Cookie": f"axomkart_session={client.token_for(uid)}"}
    if url == "/api/bills":
        headers["Idempotency-Key"] = key or f"p1g1-{uuid4()}"
    with client.raw():
        return client.request(method, url, json=body, headers=headers)


def sale(qty=1000, *, item=4, discount_bp=0, payments=None, **extra):
    net = (10000 if item == 4 else 5000) * qty // 1000 * (10000 - discount_bp) // 10000
    body = {"customer_id": None, "lines": [{"item_id": item, "qty_milli": qty, "discount_bp": discount_bp}],
            "payments": payments or [{"mode": "cash", "amount": net}]}
    body.update(extra)
    return body


# ===================== preview: stock shortfalls =====================
def test_preview_lists_no_shortfall_when_stock_is_enough(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills/preview", sale(1000))
    assert r.status_code == 200, r.text
    assert r.json()["stock_shortfalls"] == []


def test_preview_lists_the_shortfall_with_what_is_on_hand_and_what_is_needed(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills/preview", sale(5000))
    assert r.status_code == 200, r.text
    assert r.json()["stock_shortfalls"] == [
        {"item_id": 4, "sku": "BISC", "name": "Biscuit", "on_hand_milli": STOCK_ON_HAND, "needed_milli": 5000}]


def test_preview_adds_the_same_item_across_lines(env):
    client, db = env
    body = sale(2000)
    body["lines"].append({"item_id": 4, "qty_milli": 2000})
    r = call(client, CASHIER, "POST", "/api/bills/preview", body)
    assert r.status_code == 200, r.text
    assert r.json()["stock_shortfalls"] == [
        {"item_id": 4, "sku": "BISC", "name": "Biscuit", "on_hand_milli": STOCK_ON_HAND, "needed_milli": 4000}]


def test_preview_reports_an_item_that_has_never_been_stocked(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills/preview", sale(1000, item=5))
    assert r.json()["stock_shortfalls"] == [{"item_id": 5, "sku": "SOAP", "name": "Soap", "on_hand_milli": 0, "needed_milli": 1000}]


def test_preview_changes_nothing_and_keeps_its_old_fields(env):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills/preview", sale(5000))
    assert counts(db) == before
    for key in ("net_total", "taxable", "cgst", "sgst", "igst", "round_off", "lines", "approval_required", "place_of_supply_check"):
        assert key in r.json()


# ===================== insufficient-stock override =====================
def test_without_an_override_the_server_refuses_and_nothing_is_written(env):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills", sale(5000))
    assert r.status_code == 400 and "insufficient stock" in r.json()["detail"].lower()
    assert counts(db) == before


def test_cashier_with_a_managers_pin_sells_past_stock_and_it_is_audited(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=MANAGER, approver_pin=pin(MANAGER)))
    assert r.status_code == 201, r.text
    invoice = r.json()["invoice_no"]
    assert q(db, "SELECT override_by, user_id FROM stock_movements WHERE reason='sale'") == [(MANAGER, CASHIER)]
    [entry] = audit(db, "bill_stock_override_approved")
    assert entry["user"] == MANAGER and entry["ref"] == invoice
    assert entry["details"] == {"approved_by": MANAGER, "cashier_id": CASHIER,
                                "lines": [{"item_id": 4, "sku": "BISC", "on_hand_milli": STOCK_ON_HAND, "needed_milli": 5000}]}


def test_an_owner_can_approve_too(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=OWNER, approver_pin=pin(OWNER)))
    assert r.status_code == 201, r.text
    assert audit(db, "bill_stock_override_approved")[0]["user"] == OWNER


@pytest.mark.parametrize("uid", [MANAGER, OWNER])
def test_a_manager_or_owner_approves_their_own_sale_without_a_pin(env, uid):
    client, db = env
    r = call(client, uid, "POST", "/api/bills", sale(5000, override_by=uid))
    assert r.status_code == 201, r.text
    [entry] = audit(db, "bill_stock_override_approved")
    assert entry["user"] == uid and entry["details"]["approved_by"] == uid and entry["details"]["cashier_id"] == uid


def test_a_cashier_cannot_approve_their_own_override(env):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=CASHIER))
    assert r.status_code == 400 and "manager or owner" in r.json()["detail"].lower()
    assert counts(db) == before


@pytest.mark.parametrize("approver", [VIEWER, GONE, 999])
def test_a_viewer_an_inactive_user_or_a_stranger_cannot_approve(env, approver):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=approver, approver_pin=pin(approver)))
    assert r.status_code in (400, 403), r.text
    assert counts(db) == before


def test_a_viewer_cannot_sell_even_with_an_approver(env):
    client, db = env
    before = counts(db)
    r = call(client, VIEWER, "POST", "/api/bills", sale(5000, override_by=MANAGER, approver_pin=pin(MANAGER)))
    assert r.status_code == 400 and "viewer" in r.json()["detail"].lower()
    assert counts(db) == before


@pytest.mark.parametrize("extra", [{"approver_pin": "000000"}, {}, {"approver_pin": pin(OWNER)}], ids=["wrong", "missing", "someone-elses"])
def test_a_wrong_missing_or_borrowed_approver_pin_is_refused_and_nothing_is_written(env, extra):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=MANAGER, **extra))
    assert r.status_code == 403, r.text
    after = counts(db)
    after.pop("locks"), before.pop("locks")
    assert after == before


def test_five_wrong_approver_pins_lock_the_approver_until_the_owner_unlocks(env):
    client, db = env
    codes = [call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=MANAGER, approver_pin="000000")).status_code for _ in range(5)]
    assert codes == [403, 403, 403, 403, 429]
    right = call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=MANAGER, approver_pin=pin(MANAGER)))
    assert right.status_code == 429
    assert call(client, OWNER, "POST", f"/api/users/{MANAGER}/unlock").status_code == 200
    ok = call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=MANAGER, approver_pin=pin(MANAGER)))
    assert ok.status_code == 201, ok.text


def test_an_override_that_is_not_needed_is_not_recorded(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills", sale(1000, override_by=MANAGER, approver_pin=pin(MANAGER)))
    assert r.status_code == 201, r.text
    assert q(db, "SELECT override_by FROM stock_movements WHERE reason='sale'") == [(None,)]
    assert audit(db, "bill_stock_override_approved") == []


def test_a_replayed_override_sale_is_not_audited_twice(env):
    client, db = env
    body = sale(5000, override_by=MANAGER, approver_pin=pin(MANAGER))
    first = call(client, CASHIER, "POST", "/api/bills", body, key="p1g1-replay")
    again = call(client, CASHIER, "POST", "/api/bills", body, key="p1g1-replay")
    assert first.status_code == 201 and again.status_code == 200
    assert again.headers.get("Idempotent-Replay") == "true"
    assert len(audit(db, "bill_stock_override_approved")) == 1
    assert counts(db)["bills"] == 1


def test_the_audit_row_changes_no_money_or_stock_figure(env):
    """Same sale with and without approval records: the journal and stock value are what the existing rule produced."""
    client, db = env
    r = call(client, MANAGER, "POST", "/api/bills", sale(5000, override_by=MANAGER))
    assert r.status_code == 201
    debit, credit = q(db, "SELECT SUM(debit), SUM(credit) FROM journal_lines")[0]
    assert debit == credit
    assert q(db, "SELECT qty_milli FROM stock_valuation WHERE item_id=4") == [(STOCK_ON_HAND - 5000,)]


# ===================== high discount approval =====================
def test_preview_says_when_a_cashiers_discount_needs_approval_and_a_managers_does_not(env):
    client, db = env
    assert call(client, CASHIER, "POST", "/api/bills/preview", sale(1000, discount_bp=2000)).json()["approval_required"] is True
    assert call(client, CASHIER, "POST", "/api/bills/preview", sale(1000, discount_bp=500)).json()["approval_required"] is False
    assert call(client, MANAGER, "POST", "/api/bills/preview", sale(1000, discount_bp=2000)).json()["approval_required"] is False


def test_a_cashiers_high_discount_without_an_approver_is_refused(env):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills", sale(1000, discount_bp=2000))
    assert r.status_code == 400 and "owner or manager approval" in r.json()["detail"].lower()
    assert counts(db) == before


def test_a_cashiers_high_discount_with_a_managers_pin_posts_and_is_audited(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills", sale(1000, discount_bp=2000, discount_approved_by=MANAGER, approver_pin=pin(MANAGER)))
    assert r.status_code == 201, r.text
    [entry] = audit(db, "bill_discount_approved")
    assert entry["user"] == MANAGER and entry["details"]["approved_by"] == MANAGER and entry["details"]["cashier_id"] == CASHIER
    assert entry["details"]["discount_paise"] == 2000 and entry["amount"] == 2000


@pytest.mark.parametrize("approver", [CASHIER, VIEWER, GONE])
def test_a_cashier_a_viewer_or_an_inactive_user_cannot_approve_a_discount(env, approver):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills", sale(1000, discount_bp=2000, discount_approved_by=approver, approver_pin=pin(approver)))
    assert r.status_code == 403 and "owner or manager" in r.json()["detail"].lower()
    assert counts(db) == before


@pytest.mark.parametrize("extra", [{"approver_pin": "000000"}, {}], ids=["wrong", "missing"])
def test_a_discount_approval_with_a_wrong_or_missing_pin_is_refused(env, extra):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills", sale(1000, discount_bp=2000, discount_approved_by=MANAGER, **extra))
    assert r.status_code == 403, r.text
    after = counts(db)
    after.pop("locks"), before.pop("locks")
    assert after == before


@pytest.mark.parametrize("uid", [MANAGER, OWNER])
def test_a_manager_or_owner_discounts_on_their_own_authority_and_it_is_audited(env, uid):
    client, db = env
    r = call(client, uid, "POST", "/api/bills", sale(1000, discount_bp=2000))
    assert r.status_code == 201, r.text
    [entry] = audit(db, "bill_discount_approved")
    assert entry["user"] == uid and entry["details"]["cashier_id"] == uid


# ===================== one approver for every approval on a bill =====================
def test_one_manager_can_approve_both_the_discount_and_the_stock_override_with_one_pin(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills",
             sale(5000, discount_bp=2000, override_by=MANAGER, discount_approved_by=MANAGER, approver_pin=pin(MANAGER)))
    assert r.status_code == 201, r.text
    assert len(audit(db, "bill_discount_approved")) == 1 and len(audit(db, "bill_stock_override_approved")) == 1


def test_two_different_approvers_on_one_bill_are_refused_before_any_pin_is_checked(env):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills",
             sale(5000, discount_bp=2000, override_by=MANAGER, discount_approved_by=MANAGER_B, approver_pin=pin(MANAGER)))
    assert r.status_code == 400 and "one approver" in r.json()["detail"].lower()
    assert counts(db) == before                                  # including no lockout row: no PIN was counted as wrong


def test_a_stock_override_and_a_buyer_gstin_approval_need_the_same_approver_too(env):
    client, db = env
    before = counts(db)
    r = call(client, CASHIER, "POST", "/api/bills",
             sale(5000, customer_id=3, override_by=MANAGER, place_of_supply_approved_by=MANAGER_B, approver_pin=pin(MANAGER)))
    assert r.status_code == 400 and "one approver" in r.json()["detail"].lower()
    assert counts(db) == before


def test_a_manager_may_override_for_themselves_while_another_approves_nothing_else(env):
    """The logged-in manager approving as themselves is not 'a second approver': no PIN, no conflict."""
    client, db = env
    r = call(client, MANAGER, "POST", "/api/bills", sale(5000, discount_bp=2000, override_by=MANAGER))
    assert r.status_code == 201, r.text


# ===================== PIN handling =====================
def test_no_approver_pin_is_stored_logged_audited_or_returned(env):
    client, db = env
    r = call(client, CASHIER, "POST", "/api/bills",
             sale(5000, discount_bp=2000, override_by=MANAGER, discount_approved_by=MANAGER, approver_pin=pin(MANAGER)))
    assert r.status_code == 201
    assert pin(MANAGER) not in r.text and "approver_pin" not in r.text
    everything = dump_database(db)
    assert pin(MANAGER) not in everything and "approver_pin" not in everything
    assert pin(CASHIER) not in everything


def test_a_refused_attempt_leaves_no_pin_behind_either(env):
    client, db = env
    call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=MANAGER, approver_pin="918273"))
    call(client, CASHIER, "POST", "/api/bills", sale(5000, override_by=MANAGER_B, approver_pin=pin(MANAGER_B)[:5] + "9"))
    assert "918273" not in dump_database(db)


def test_the_request_hash_ignores_the_pin_so_a_retry_with_the_same_pin_is_the_same_request(env):
    client, db = env
    body = sale(5000, override_by=MANAGER, approver_pin=pin(MANAGER))
    call(client, CASHIER, "POST", "/api/bills", body, key="p1g1-hash")
    [(stored_hash,)] = q(db, "SELECT request_hash FROM idempotency_keys WHERE idempotency_key='p1g1-hash'")
    from app.services import c6_support
    expected = c6_support.request_hash({"customer_id": None, "tax_mode": None, "override_by": MANAGER, "discount_approved_by": None,
                                        "place_of_supply_approved_by": None, "whole_bill_discount_paise": 0,
                                        "lines": [{"item_id": 4, "qty_milli": 5000, "unit_price": None, "discount_bp": 0,
                                                   "batch_id": None, "auto_batch": False}],
                                        "payments": [{"mode": "cash", "amount": 50000, "tendered": None, "ref": None}],
                                        "cashier_id": CASHIER})
    assert stored_hash == expected
