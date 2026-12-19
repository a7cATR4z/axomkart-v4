"""Other payment reference: required on new bills, persisted, printed, and safe for legacy rows."""
import copy
import html
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier');
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO customers(id,code,name) VALUES (1,'CUST1','Buyer');
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (3,'TEA','Tea Gold','Pack',22000,500);
"""
SHOP = {
    "shop_name": "Dummy Mart", "shop_address": "1 Test Road\nTestville 000000", "shop_gstin": "18AABCU9603R1ZM",
    "shop_gst_state_code": "18", "shop_phone": "0000000000", "shop_email": "shop@example.test",
    "shop_tagline": "Dummy tagline", "shop_fssai": "00000000000000",
}


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision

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
        assert client.put("/api/company-profile", json=SHOP).status_code == 200
        yield client, db_path
    app.dependency_overrides.clear()
    test_engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def buy(client, bill_no="T1"):
    body = {"supplier_id": 1, "bill_no": bill_no, "bill_date": "2026-11-01", "supply_type": "intra",
            "payment_mode": "cash", "lines": [{"item_id": 3, "qty_milli": 20000, "unit_cost": 18900}]}
    pid = client.post("/api/purchases", json=body).json()["id"]
    assert client.post(f"/api/purchases/{pid}/review", json={"user_id": 1}).status_code == 200
    assert client.post(f"/api/purchases/{pid}/post", json={"user_id": 1}).status_code == 200


def sale(client, payments, key=None, qty_milli=1000, customer_id=None):
    body = {"cashier_id": 2, "lines": [{"item_id": 3, "qty_milli": qty_milli}], "payments": payments}
    if customer_id is not None:
        body["customer_id"] = customer_id
    return client.post("/api/bills", json=body, headers={"Idempotency-Key": key or f"sale-{uuid4()}"})


def snapshot(db_path):
    tables = ("bills", "bill_lines", "payments", "stock_movements", "journal_entries", "idempotency_keys")
    counts = {table: q(db_path, f"SELECT COUNT(*) FROM {table}")[0][0] for table in tables}
    counts["next_invoice_no"] = q(db_path, "SELECT value FROM settings WHERE key='next_invoice_no'")[0][0]
    return counts


def journal_for(db_path, bill_id):
    return dict(q(db_path, "SELECT a.code, SUM(l.debit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                           "JOIN accounts a ON a.id=l.account_id WHERE e.source_type='sale' AND e.source_ref=? "
                           "GROUP BY a.code", (str(bill_id),)))


def seed_legacy_other_bill(db_path, invoice_no="LEGACY-OTHER-1", ref=None):
    con = sqlite3.connect(db_path)
    try:
        bill_id = con.execute(
            "INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,igst,round_off,"
            "net_total,credit_due) VALUES (?,'2026-11-01 10:00:00',NULL,2,'inclusive',20952,524,524,0,0,22000,0)",
            (invoice_no,),
        ).lastrowid
        con.execute(
            "INSERT INTO bill_lines(bill_id,line_no,item_id,product,qty_milli,unit_price,discount,taxable,gst_rate_bp,"
            "cgst,sgst,igst,line_total,unit_cost,cogs) VALUES (?,1,3,'Tea Gold',1000,22000,0,20952,500,524,524,0,22000,18900,18900)",
            (bill_id,),
        )
        con.execute("INSERT INTO payments(bill_id,mode,amount,ref) VALUES (?,'other',22000,?)", (bill_id, ref))
        con.execute("UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
        entry_id = con.execute(
            "INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref,memo,posted_by) "
            "VALUES (?,'2026-11-01','sale',?,'Legacy sale',2)",
            (f"JE-SALE-{bill_id}", str(bill_id)),
        ).lastrowid
        bank = con.execute("SELECT id FROM accounts WHERE code='1010'").fetchone()[0]
        sales = con.execute("SELECT id FROM accounts WHERE code='4000'").fetchone()[0]
        con.execute("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (?,?,22000,0)", (entry_id, bank))
        con.execute("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (?,?,0,22000)", (entry_id, sales))
        con.execute("UPDATE journal_entries SET status='posted' WHERE id=?", (entry_id,))
        con.commit()
        return bill_id
    finally:
        con.close()


def test_other_without_a_valid_reference_is_rejected_before_any_write(env):
    client, db = env
    buy(client)
    before = snapshot(db)
    key = "other-missing-ref"
    invalid_payments = [
        [{"mode": "other", "amount": 22000}],
        [{"mode": "other", "amount": 22000, "ref": ""}],
        [{"mode": "other", "amount": 22000, "ref": "   "}],
        [{"mode": "other", "amount": 22000, "ref": "x" * 101}],
        [{"mode": "other", "amount": 22000, "ref": 123}],
        [{"mode": "other", "amount": 22000, "ref": ["UTR-1"]}],
        [{"mode": "other", "amount": 22000, "ref": "\ufeff"}],
        [{"mode": "other", "amount": 22000, "ref": "\u200b\u200d"}],
        [{"mode": "other", "amount": 22000, "ref": "\u2060 \u200b"}],
        [{"mode": "other", "amount": 22000, "ref": "\u2800"}],
        [{"mode": "other", "amount": 22000, "ref": "\u3164"}],
        [{"mode": "other", "amount": 22000, "ref": "\u115f\u1160\uffa0"}],
        [{"mode": "other", "amount": 22000, "ref": "\ufe0f"}],
        [{"mode": "other", "amount": 22000, "ref": "\U000e0100"}],
        [{"mode": "other", "amount": 22000, "ref": "\u0301"}],
        [{"mode": "other", "amount": 22000, "ref": "\u20e3"}],
        [{"mode": "other", "amount": 22000, "ref": "\ue000"}],
        [{"mode": "other", "amount": 22000, "ref": "\U000f0000"}],
        [{"mode": "other", "amount": 22000, "ref": "\u0378"}],
        [{"mode": "other", "amount": 22000, "ref": "UTR\n123"}],
        [{"mode": "other", "amount": 22000, "ref": "UTR\r123"}],
        [{"mode": "other", "amount": 22000, "ref": "UTR\x00123"}],
        [{"mode": "other", "amount": 22000, "ref": "UTR\t123"}],
        [{"mode": "other", "amount": 22000, "ref": "UTR\u202e123"}],
        [{"mode": "other", "amount": 22000, "ref": "UTR\u2066123"}],
    ]
    for index, payments in enumerate(invalid_payments):
        response = sale(client, payments, key=key if index == 0 else None)
        assert response.status_code == 422, (index, response.text)
        assert snapshot(db) == before, index

    posted = sale(client, [{"mode": "other", "amount": 22000, "ref": "  UTR-123  "}], key=key)
    assert posted.status_code == 201, posted.text


def test_other_missing_or_null_reference_uses_blank_message_without_consuming_key(env):
    client, db = env
    buy(client)
    before = snapshot(db)
    messages = []
    for index, payment in enumerate((
        {"mode": "other", "amount": 22000},
        {"mode": "other", "amount": 22000, "ref": None},
        {"mode": "other", "amount": 22000, "ref": ""},
        {"mode": "other", "amount": 22000, "ref": "   "},
    )):
        response = sale(client, [payment], key="other-missing-message" if index == 0 else None)
        assert response.status_code == 422, response.text
        assert snapshot(db) == before, payment
        messages.append(response.json()["detail"])
    assert len(set(messages)) == 1, messages
    assert "needs a reference" in messages[0]

    posted = sale(client, [{"mode": "other", "amount": 22000, "ref": "UTR-AFTER"}], key="other-missing-message")
    assert posted.status_code == 201, posted.text


def test_service_payment_check_rejects_bad_other_references_and_normalizes_refs():
    from app.services import billing
    from app.services.errors import ServiceError

    def checked(payment):
        return billing._check_payments({"payments": [payment]}, {"net_total": 22000})[0]["ref"]

    assert checked({"mode": "other", "amount": 22000, "ref": "  UTR-1  "}) == "UTR-1"
    for payment in (
        {"mode": "other", "amount": 22000},
        {"mode": "other", "amount": 22000, "ref": ""},
        {"mode": "other", "amount": 22000, "ref": "   "},
        {"mode": "other", "amount": 22000, "ref": "x" * 101},
        {"mode": "other", "amount": 22000, "ref": 123},
        {"mode": "other", "amount": 22000, "ref": ["UTR-1"]},
        {"mode": "other", "amount": 22000, "ref": "\ufeff"},
        {"mode": "other", "amount": 22000, "ref": "\u200b\u200d"},
        {"mode": "other", "amount": 22000, "ref": "\u2060 \u200b"},
        {"mode": "other", "amount": 22000, "ref": "\u2800"},
        {"mode": "other", "amount": 22000, "ref": "\u3164"},
        {"mode": "other", "amount": 22000, "ref": "\u115f\u1160\uffa0"},
        {"mode": "other", "amount": 22000, "ref": "\ufe0f"},
        {"mode": "other", "amount": 22000, "ref": "\U000e0100"},
        {"mode": "other", "amount": 22000, "ref": "\u0301"},
        {"mode": "other", "amount": 22000, "ref": "\u20e3"},
        {"mode": "other", "amount": 22000, "ref": "\ue000"},
        {"mode": "other", "amount": 22000, "ref": "\U000f0000"},
        {"mode": "other", "amount": 22000, "ref": "\u0378"},
        {"mode": "other", "amount": 22000, "ref": "UTR\n123"},
        {"mode": "other", "amount": 22000, "ref": "UTR\r123"},
        {"mode": "other", "amount": 22000, "ref": "UTR\x00123"},
        {"mode": "other", "amount": 22000, "ref": "UTR\t123"},
        {"mode": "other", "amount": 22000, "ref": "UTR\u202e123"},
        {"mode": "other", "amount": 22000, "ref": "UTR\u2066123"},
    ):
        with pytest.raises(ServiceError) as caught:
            billing._check_payments({"payments": [payment]}, {"net_total": 22000})
        assert caught.value.status_code == 422, payment

    missing = set()
    for payment in (
        {"mode": "other", "amount": 22000},
        {"mode": "other", "amount": 22000, "ref": None},
        {"mode": "other", "amount": 22000, "ref": ""},
        {"mode": "other", "amount": 22000, "ref": "   "},
    ):
        with pytest.raises(ServiceError) as caught:
            billing._check_payments({"payments": [payment]}, {"net_total": 22000})
        missing.add(caught.value.detail)
    assert len(missing) == 1 and "needs a reference" in next(iter(missing))


@pytest.mark.parametrize("bidi", [
    "\u061c", "\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
])
def test_other_reference_rejects_bidi_controls_anywhere(bidi):
    from app.services import billing
    from app.services.errors import ServiceError

    with pytest.raises(ServiceError) as caught:
        billing._check_payments(
            {"payments": [{"mode": "other", "amount": 22000, "ref": f"AB{bidi}CD"}]},
            {"net_total": 22000},
        )
    assert caught.value.status_code == 422


def test_service_payment_check_leaves_non_other_references_as_baseline():
    """Intentional compatibility with pre-slice 58f7c2f (differs from 0ab084d): non-Other refs stay untouched."""
    from app.services import billing

    long_ref = "L" * 250
    for mode in ("cash", "upi", "card", "credit"):
        for ref in (long_ref, "   ", "", "\ufeff", "line\nbreak", 123):
            payment = {"mode": mode, "amount": 22000, "ref": ref}
            checked = billing._check_payments(
                {"payments": [payment], "customer_id": 1}, {"net_total": 22000}
            )[0]
            assert checked["ref"] == ref, (mode, ref)


def test_service_payment_check_accepts_visible_unicode_other_references():
    from app.services import billing

    for ref in ("भुगतान-१२३", "UTR-😀-42", "café-ü", "e\u0301", "\u0915\u093f", "1\ufe0f"):
        checked = billing._check_payments(
            {"payments": [{"mode": "other", "amount": 22000, "ref": f"  {ref}  "}]},
            {"net_total": 22000},
        )[0]
        assert checked["ref"] == ref


def test_non_other_api_keeps_baseline_long_and_whitespace_references(env):
    """Intentional pre-slice 58f7c2f compatibility (differs from 0ab084d): non-Other refs are not validated."""
    client, db = env
    buy(client)
    long_ref = "L" * 250
    for mode in ("cash", "upi", "card", "credit"):
        posted = sale(client, [{"mode": mode, "amount": 22000, "ref": long_ref}],
                      customer_id=1 if mode == "credit" else None)
        assert posted.status_code == 201, (mode, posted.text)
        bill = posted.json()
        assert bill["payments"][0]["ref"] == long_ref, mode
        assert q(db, "SELECT ref FROM payments WHERE bill_id=?", (bill["id"],)) == [(long_ref,)], mode
    for mode in ("cash", "upi", "card", "credit"):
        posted = sale(client, [{"mode": mode, "amount": 22000, "ref": "   "}],
                      customer_id=1 if mode == "credit" else None)
        assert posted.status_code == 201, (mode, posted.text)
        bill = posted.json()
        assert bill["payments"][0]["ref"] == "", mode
        assert q(db, "SELECT ref FROM payments WHERE bill_id=?", (bill["id"],)) == [("",)], mode


def test_other_reference_accepts_visible_unicode_at_api(env):
    client, db = env
    buy(client)
    ref = "भुगतान-😀-42"
    posted = sale(client, [{"mode": "other", "amount": 22000, "ref": ref}])
    assert posted.status_code == 201, posted.text
    assert q(db, "SELECT ref FROM payments WHERE bill_id=?", (posted.json()["id"],)) == [(ref,)]


def test_other_reference_is_trimmed_saved_and_posted_to_bank(env):
    client, db = env
    buy(client)
    posted = sale(client, [{"mode": "other", "amount": 22000, "ref": "  UTR-123  "}])
    assert posted.status_code == 201, posted.text
    bill = posted.json()
    assert bill["payments"][0]["mode"] == "other"
    assert bill["payments"][0]["ref"] == "UTR-123"
    assert q(db, "SELECT ref FROM payments WHERE bill_id=?", (bill["id"],)) == [("UTR-123",)]
    assert journal_for(db, bill["id"])["1010"] == 22000
    fetched = client.get(f"/api/bills/{bill['id']}").json()
    assert fetched["payments"][0]["ref"] == "UTR-123"


def test_other_reference_at_the_100_character_limit_is_accepted_after_trim(env):
    client, db = env
    buy(client)
    ref = "A" * 100
    posted = sale(client, [{"mode": "other", "amount": 22000, "ref": f"  {ref}  "}])
    assert posted.status_code == 201, posted.text
    assert q(db, "SELECT ref FROM payments WHERE bill_id=?", (posted.json()["id"],)) == [(ref,)]


def test_mixed_cash_and_other_keeps_cash_change_and_reference(env):
    client, db = env
    buy(client)
    posted = sale(client, [
        {"mode": "cash", "amount": 12000, "tendered": 15000},
        {"mode": "other", "amount": 32000, "ref": "  CHEQUE-77  "},
    ], qty_milli=2000)
    assert posted.status_code == 201, posted.text
    bill = posted.json()
    assert bill["net_total"] == 44000 and bill["change_due"] == 3000
    assert [(row["mode"], row["amount"], row["ref"]) for row in bill["payments"]] == [
        ("cash", 12000, None), ("other", 32000, "CHEQUE-77"),
    ]
    posted_totals = journal_for(db, bill["id"])
    assert posted_totals["1000"] == 12000 and posted_totals["1010"] == 32000


def test_preview_accepts_mode_only_other_without_a_reference(env):
    client, _db = env
    buy(client)
    response = client.post("/api/bills/preview", json={
        "customer_id": None, "lines": [{"item_id": 3, "qty_milli": 1000}],
        "whole_bill_discount_paise": 0, "payments": [{"mode": "other", "amount": 1}],
    })
    assert response.status_code == 200, response.text
    assert response.json()["net_total"] == 22000


def test_other_reference_participates_in_idempotent_replay_and_conflict(env):
    client, _db = env
    buy(client)
    key = "other-replay-key"
    payments = [{"mode": "other", "amount": 22000, "ref": "  UTR-SAME  "}]
    first = sale(client, payments, key=key)
    assert first.status_code == 201, first.text
    replay = sale(client, payments, key=key)
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json()["id"] == first.json()["id"]
    conflict = sale(client, [{"mode": "other", "amount": 22000, "ref": "UTR-DIFFERENT"}], key=key)
    assert conflict.status_code == 409, conflict.text


def test_other_reference_is_escaped_on_receipt_and_tax_invoice(env):
    client, _db = env
    buy(client)
    ref = 'UTR-<&>"42'
    posted = sale(client, [{"mode": "other", "amount": 22000, "ref": ref}])
    assert posted.status_code == 201, posted.text
    bill_id = posted.json()["id"]
    escaped = html.escape(ref, quote=True)
    for print_format in ("80mm", "a5", "invoice_a5", "invoice_a5_portrait"):
        page = client.get(f"/api/bills/{bill_id}/print?format={print_format}")
        assert page.status_code == 200, (print_format, page.text)
        assert escaped in page.text, print_format
        assert ref not in page.text, print_format
        assert "Reference not recorded." not in page.text, print_format
    assert f"<small>Reference {escaped}</small>" in client.get(f"/api/bills/{bill_id}/print?format=80mm").text
    assert f"(Ref {escaped})" in client.get(f"/api/bills/{bill_id}/print?format=invoice_a5").text


@pytest.mark.parametrize("ref", [None, "   ", "  LEGACY-9  "])
def test_legacy_other_payment_reference_is_shown_without_rewriting_the_row(env, ref):
    client, db = env
    bill_id = seed_legacy_other_bill(db, ref=ref)
    before = {
        "payments": q(db, "SELECT id, bill_id, mode, amount, ref, tendered FROM payments ORDER BY id"),
        "entries": q(db, "SELECT * FROM journal_entries ORDER BY id"),
        "lines": q(db, "SELECT * FROM journal_lines ORDER BY id"),
    }
    fetched = client.get(f"/api/bills/{bill_id}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["payments"][0]["mode"] == "other"
    assert fetched.json()["payments"][0]["ref"] == ref

    saved_ref = str(ref or "").strip()
    for print_format in ("80mm", "a5"):
        page = client.get(f"/api/bills/{bill_id}/print?format={print_format}")
        assert page.status_code == 200, (print_format, page.text)
        assert "<span>other</span>" in page.text
        if saved_ref:
            assert f"<small>Reference {saved_ref}</small>" in page.text
            assert "Reference not recorded." not in page.text
        else:
            assert "<small>Reference not recorded.</small>" in page.text
            assert "Reference None" not in page.text and "Reference  " not in page.text
    for print_format in ("invoice_a5", "invoice_a5_portrait"):
        page = client.get(f"/api/bills/{bill_id}/print?format={print_format}")
        assert page.status_code == 200, (print_format, page.text)
        assert "Other" in page.text
        if saved_ref:
            assert f"(Ref {saved_ref})" in page.text
            assert "Reference not recorded." not in page.text
        else:
            assert "(Reference not recorded.)" in page.text
            assert "(Ref " not in page.text

    after = {
        "payments": q(db, "SELECT id, bill_id, mode, amount, ref, tendered FROM payments ORDER BY id"),
        "entries": q(db, "SELECT * FROM journal_entries ORDER BY id"),
        "lines": q(db, "SELECT * FROM journal_lines ORDER BY id"),
    }
    assert after == before


def test_optional_non_other_references_are_saved_but_never_printed(env):
    from app.services import invoice_data, receipt_render

    client, db = env
    buy(client)
    with_ref = sale(client, [{"mode": "upi", "amount": 22000, "ref": "  UPI-9  "}])
    assert with_ref.status_code == 201, with_ref.text
    bill = with_ref.json()
    assert bill["payments"][0]["ref"] == "UPI-9"
    without_ref = sale(client, [{"mode": "cash", "amount": 22000}])
    assert without_ref.status_code == 201, without_ref.text
    assert without_ref.json()["payments"][0]["ref"] is None
    assert q(db, "SELECT COUNT(*) FROM bills")[0][0] == 2

    for print_format in ("80mm", "a5", "invoice_a5", "invoice_a5_portrait"):
        page = client.get(f"/api/bills/{bill['id']}/print?format={print_format}")
        assert page.status_code == 200, (print_format, page.text)
        assert "UPI-9" not in page.text, print_format
        assert "(Ref " not in page.text, print_format
        assert "<small>Reference" not in page.text, print_format
        assert "Reference not recorded." not in page.text, print_format

    stored = client.get(f"/api/bills/{bill['id']}").json()
    ref_free = copy.deepcopy(stored)
    ref_free["payments"][0]["ref"] = None
    assert invoice_data._payment_lines(stored) == invoice_data._payment_lines(ref_free)
    for print_format in ("80mm", "a5"):
        assert receipt_render.render_posted_bill(stored, print_format) == receipt_render.render_posted_bill(ref_free, print_format)
