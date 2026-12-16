"""Out-of-state buyer GSTIN warning with manager approval (V4 GST invoice step 2); written before the code.

Owner rule (2026-11-27): when the bill's customer has a GSTIN whose state prefix is not the shop's state, warn, require
owner/manager approval and log it. Tax stays CGST + SGST; V4 never calculates IGST by itself. An unreadable customer
GSTIN also needs approval. A manager/owner billing for themselves approves as themselves (no PIN), like discounts.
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

from app.services import billing  # noqa: E402
from app.services import c6_support  # noqa: E402
from app.services.place_of_supply import place_of_supply_check, shop_state_code  # noqa: E402

ACTION = "bill_gstin_other_state_approved"
SAME = "18AABCU9603R1ZM"            # shape-valid, Assam
OTHER = "27AAPFU0939F1ZV"           # real-format, Maharashtra
SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(4,'Manager','manager');
INSERT INTO users(id,name,role,active) VALUES (5,'Gone manager','manager',0);
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO customers(id,code,name,gstin) VALUES (1,'C001','Walk-in khata',NULL),(2,'C002','Assam trader','18AABCU9603R1ZM'),
  (3,'C003','Mumbai trader','27AAPFU0939F1ZV'),(4,'C004','Typo trader','18ABC'),(5,'C005','Blank GSTIN','   ');
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (4,'BISC','Biscuit','Pack',3000,1800);
"""


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "out-of-state.db"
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
        with client.acting_as(1):
            body = {"supplier_id": 1, "bill_no": "P-OOS", "bill_date": "2026-11-01", "supply_type": "intra",
                    "payment_mode": "cash", "lines": [{"item_id": 4, "qty_milli": 50000, "unit_cost": 2000}]}
            pid = client.post("/api/purchases", json=body).json()["id"]
            assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
            assert client.post(f"/api/purchases/{pid}/post", json={"user_id": 1}).status_code == 200
        yield client, db_path
    app.dependency_overrides.clear()
    engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def counts(db):
    return {
        "bills": q(db, "SELECT COUNT(*) FROM bills")[0][0],
        "lines": q(db, "SELECT COUNT(*) FROM bill_lines")[0][0],
        "payments": q(db, "SELECT COUNT(*) FROM payments")[0][0],
        "journals": q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='sale'")[0][0],
        "stock": q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='sale'")[0][0],
        "keys": q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint='POST /api/bills'")[0][0],
        "audit": q(db, "SELECT COUNT(*) FROM audit_log")[0][0],
        "next_invoice_no": q(db, "SELECT value FROM settings WHERE key='next_invoice_no'")[0][0],
    }


def logged(db):
    return [json.loads(d) | {"_user": u, "_ref": r, "_amount": a}
            for u, r, d, a in q(db, "SELECT user_id, reference, details, amount FROM audit_log WHERE action=? ORDER BY id", (ACTION,))]


def bill_body(customer_id, **extra):
    body = {"customer_id": customer_id, "lines": [{"item_id": 4, "qty_milli": 1000}],
            "payments": [{"mode": "cash", "amount": 3000}]}
    body.update(extra)
    return body


def post(client, body, key=None):
    return client.post("/api/bills", json=body, headers={"Idempotency-Key": key or f"oos-{uuid4()}"})


def set_setting(db, key, value):
    con = sqlite3.connect(db)
    if value is None:
        con.execute("DELETE FROM settings WHERE key=?", (key,))
    else:
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, value))
    con.commit()
    con.close()


# ---------- pure rule ----------
@pytest.mark.parametrize("gstin", [None, "", "   "])
def test_blank_gstin_is_ok(gstin):
    assert place_of_supply_check(gstin, "18")["status"] == "ok"
    assert place_of_supply_check(gstin, "18")["reason"] == "no_gstin"


@pytest.mark.parametrize("gstin", [SAME, " 18aabcu9603r1zm ", "18AAACR5055KAZ7", "18BZJPR6745Q1Z7"])
def test_same_state_real_format_gstins_are_ok(gstin):
    """Includes a letter as the 13th character (entity number) and the shop's own real GSTIN."""
    result = place_of_supply_check(gstin, "18")
    assert result["status"] == "ok" and result["reason"] == "same_state", result
    assert result["buyer_state"] == "18" and result["shop_state"] == "18"


def test_other_state_gstin_needs_approval_and_names_both_states():
    result = place_of_supply_check(OTHER, "18")
    assert result["status"] == "needs_approval" and result["reason"] == "out_of_state", result
    assert result["buyer_state"] == "27" and result["shop_state"] == "18"
    assert "27" in result["message"] and "18" in result["message"]


@pytest.mark.parametrize("gstin", ["18ABC", "18AABCU9603R1Z", "18AABCU9603R1ZMX", "XXAABCU9603R1ZM", "1-AABCU9603R1ZM",
                                   "18AABCU9603R1Z@"])
def test_unreadable_gstin_needs_approval(gstin):
    result = place_of_supply_check(gstin, "18")
    assert result["status"] == "needs_approval" and result["reason"] == "gstin_unreadable", (gstin, result)
    assert result["buyer_state"] is None


def test_unusual_but_15_character_shapes_are_read_by_their_prefix():
    """Known behaviour: only the two-digit prefix matters. A UIN-style or other 15-character id from another state code
    needs approval as out_of_state; an unknown state code (00, 50) is shown as the bare code, no state name."""
    for gstin, state in (("0717UNO00157UN5", "07"), ("00AABCU9603R1ZM", "00"), ("50AABCU9603R1ZM", "50")):
        result = place_of_supply_check(gstin, "18")
        assert result["status"] == "needs_approval" and result["reason"] == "out_of_state", (gstin, result)
        assert result["buyer_state"] == state and state in result["message"]


def test_shop_state_setting_changes_the_reference():
    assert place_of_supply_check(OTHER, "27")["status"] == "ok"
    assert place_of_supply_check(SAME, "27")["status"] == "needs_approval"


@pytest.mark.parametrize("stored", [None, "", "AB", "1", "180", " 18 "])
def test_missing_or_malformed_shop_state_falls_back_to_18(stored):
    class FakeDb:
        def one(self, sql, params=None):
            return None if stored is None else {"value": stored}
    assert shop_state_code(FakeDb()) == "18"


def test_valid_stored_shop_state_is_used():
    class FakeDb:
        def one(self, sql, params=None):
            return {"value": "27"}
    assert shop_state_code(FakeDb()) == "27"


# ---------- preview ----------
def test_preview_reports_the_check_without_changing_discount_approval(env):
    client, db = env
    with client.acting_as(2):
        results = {cid: client.post("/api/bills/preview", json=bill_body(cid)).json() for cid in (None, 1, 2, 3, 4, 5)}
    for cid in (None, 1, 2, 5):
        assert results[cid]["place_of_supply_check"]["status"] == "ok", (cid, results[cid])
    assert results[3]["place_of_supply_check"]["reason"] == "out_of_state"
    assert results[4]["place_of_supply_check"]["reason"] == "gstin_unreadable"
    assert all(r["approval_required"] is False for r in results.values())


# ---------- posting ----------
def test_cashier_without_approval_is_refused_and_nothing_is_written(env):
    client, db = env
    before = counts(db)
    with client.acting_as(2):
        refused = post(client, bill_body(3))
    assert refused.status_code == 400, refused.text
    assert "27" in refused.json()["detail"] and "18" in refused.json()["detail"]
    assert counts(db) == before


def test_bad_approvers_get_the_same_codes_as_discount_approval(env):
    client, db = env
    from authkit import pin_for
    before = counts(db)
    with client.acting_as(2):
        cashier = post(client, bill_body(3, place_of_supply_approved_by=2))
        inactive = post(client, bill_body(3, place_of_supply_approved_by=5, approver_pin=pin_for(5)))
        missing_pin = post(client, bill_body(3, place_of_supply_approved_by=4))
        wrong_pin = post(client, bill_body(3, place_of_supply_approved_by=4, approver_pin="000000"))
    for response in (cashier, inactive, missing_pin, wrong_pin):
        assert response.status_code == 403, response.text
    assert {k: v for k, v in counts(db).items() if k != "audit"} == {k: v for k, v in before.items() if k != "audit"}
    assert logged(db) == []


def test_manager_approval_with_pin_posts_one_log_row_and_unchanged_tax(env):
    client, db = env
    from authkit import pin_for
    with client.acting_as(2):
        plain = post(client, bill_body(1))
        approved = post(client, bill_body(3, place_of_supply_approved_by=4, approver_pin=pin_for(4)))
    assert plain.status_code == 201 and approved.status_code == 201, approved.text
    a, p = approved.json(), plain.json()
    assert (a["taxable"], a["cgst"], a["sgst"], a["igst"]) == (p["taxable"], p["cgst"], p["sgst"], 0)
    rows = logged(db)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["_user"] == 4 and row["_ref"] == a["invoice_no"] and row["_amount"] == a["net_total"]
    assert row["gstin"] == OTHER and row["buyer_state"] == "27" and row["shop_state"] == "18"
    assert row["reason"] == "out_of_state" and row["customer_id"] == 3 and row["customer_code"] == "C003"
    assert row["cashier_id"] == 2 and row["approved_by"] == 4


@pytest.mark.parametrize("actor", [1, 4])
def test_owner_or_manager_billing_approves_as_themselves_without_pin(env, actor):
    client, db = env
    with client.acting_as(actor):
        implicit = post(client, bill_body(3))
        explicit = post(client, bill_body(3, place_of_supply_approved_by=actor))
    assert implicit.status_code == 201 and explicit.status_code == 201, (implicit.text, explicit.text)
    rows = logged(db)
    assert [r["approved_by"] for r in rows] == [actor, actor]
    assert all(r["cashier_id"] == actor for r in rows)


def test_one_approver_for_discount_and_place_of_supply(env):
    client, db = env
    from authkit import pin_for
    big = {"lines": [{"item_id": 4, "qty_milli": 1000, "discount_bp": 2000}]}
    with client.acting_as(2):
        net = client.post("/api/bills/preview", json=bill_body(3, **big)).json()["net_total"]
        pay = {"payments": [{"mode": "cash", "amount": net}]}
        both_same = post(client, bill_body(3, **big, **pay, discount_approved_by=1, place_of_supply_approved_by=1,
                                          approver_pin=pin_for(1)))
        different = post(client, bill_body(3, **big, **pay, discount_approved_by=1, place_of_supply_approved_by=4,
                                          approver_pin=pin_for(1)))
    assert both_same.status_code == 201, both_same.text
    assert different.status_code == 400, different.text
    assert "one approver" in different.json()["detail"].lower()
    assert len(logged(db)) == 1


def test_idempotent_replay_does_not_log_twice(env):
    client, db = env
    from authkit import pin_for
    body = bill_body(3, place_of_supply_approved_by=4, approver_pin=pin_for(4))
    with client.acting_as(2):
        first = post(client, body, key="oos-replay")
        again = post(client, body, key="oos-replay")
    assert first.status_code == 201 and again.status_code == 200, again.text
    assert again.json()["id"] == first.json()["id"]
    assert len(logged(db)) == 1


def test_same_state_bills_need_nothing_and_an_unneeded_approver_is_ignored(env):
    client, db = env
    from authkit import pin_for
    with client.acting_as(2):
        responses = [post(client, bill_body(cid)) for cid in (None, 1, 2, 5)]
        extra = post(client, bill_body(2, place_of_supply_approved_by=4, approver_pin=pin_for(4)))
    assert all(r.status_code == 201 for r in responses + [extra]), [r.text for r in responses + [extra]]
    assert logged(db) == []


def test_unreadable_gstin_is_refused_then_posts_with_approval_and_logs_the_reason(env):
    client, db = env
    from authkit import pin_for
    with client.acting_as(2):
        refused = post(client, bill_body(4))
        approved = post(client, bill_body(4, place_of_supply_approved_by=4, approver_pin=pin_for(4)))
    assert refused.status_code == 400 and "cannot be read" in refused.json()["detail"], refused.text
    assert approved.status_code == 201, approved.text
    row = logged(db)[0]
    assert row["reason"] == "gstin_unreadable" and row["buyer_state"] is None and row["gstin"] == "18ABC"


def test_server_rechecks_at_post_when_gstin_changed_after_preview(env):
    """A customer with no bills may still change GSTIN, so the preview result cannot be trusted at POST."""
    client, db = env
    with client.acting_as(1):
        created = client.post("/api/customers", json={"name": "Moving trader", "gstin": SAME, "address": "4 Moving Road"})
    cid = created.json()["id"]
    with client.acting_as(2):
        seen = client.post("/api/bills/preview", json=bill_body(cid)).json()["place_of_supply_check"]["status"]
    with client.acting_as(1):
        assert client.put(f"/api/customers/{cid}", json={"gstin": OTHER}).status_code == 200
    with client.acting_as(2):
        refused = post(client, bill_body(cid))
    assert seen == "ok"
    assert refused.status_code == 400, refused.text


def test_shop_state_setting_is_read_at_post(env):
    client, db = env
    set_setting(db, "shop_gst_state_code", "27")
    with client.acting_as(2):
        mumbai = post(client, bill_body(3))
        assam = post(client, bill_body(2))
    assert mumbai.status_code == 201, mumbai.text
    assert assam.status_code == 400, assam.text
    set_setting(db, "shop_gst_state_code", "ZZ")
    with client.acting_as(2):
        assert post(client, bill_body(2)).status_code == 201


def test_failure_after_the_log_row_rolls_everything_back(env, monkeypatch):
    client, db = env
    from authkit import pin_for
    original = c6_support.audit

    def audit_then_fail(db_, **kwargs):
        original(db_, **kwargs)
        if kwargs["action"] == ACTION:
            raise RuntimeError("forced failure after the place-of-supply log row")

    monkeypatch.setattr(billing.support, "audit", audit_then_fail)
    before = counts(db)
    with client.acting_as(2):
        with pytest.raises(RuntimeError):
            post(client, bill_body(3, place_of_supply_approved_by=4, approver_pin=pin_for(4)))
    after = counts(db)
    assert {k: v for k, v in after.items() if k != "audit"} == {k: v for k, v in before.items() if k != "audit"}
    assert logged(db) == []
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='sale'")[0][0] == \
        q(db, "SELECT COUNT(*) FROM bills")[0][0]


def test_return_and_void_of_an_approved_bill_need_no_new_approval(env):
    client, db = env
    from authkit import pin_for
    with client.acting_as(2):
        first = post(client, bill_body(3, lines=[{"item_id": 4, "qty_milli": 2000}],
                                       payments=[{"mode": "cash", "amount": 6000}],
                                       place_of_supply_approved_by=4, approver_pin=pin_for(4)))
        second = post(client, bill_body(3, place_of_supply_approved_by=4, approver_pin=pin_for(4)))
    assert first.status_code == 201 and second.status_code == 201
    line_id = first.json()["lines"][0]["id"]
    with client.acting_as(1):
        returned = client.post("/api/returns", json={"bill_id": first.json()["id"], "refund_mode": "cash",
                                                     "approved_by": 1, "reason": "one pack back",
                                                     "lines": [{"bill_line_id": line_id, "qty_milli": 1000}]})
        voided = client.post(f"/api/bills/{second.json()['id']}/void", json={"refund_mode": "cash", "approved_by": 1,
                                                                             "reason": "wrong bill"})
    assert returned.status_code == 201, returned.text
    assert voided.status_code == 201, voided.text
    assert len(logged(db)) == 2
