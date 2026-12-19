"""Slice 06A/06B: deterministic GST document titles, exact-version dispatch and checkout preflight."""
import re
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

from app.services import gst_document_titles as titles, gst_supply  # noqa: E402
from test_module6 import buy, env, q  # noqa: E402,F401

TITLE_HTML = re.compile(r'<h1 class="title">([^<]+)</h1>')


def gstin(state, pan="AAPFU0939F"):
    first = f"{state}{pan}1Z"
    return first + gst_supply.gstin_check_digit(first)


SHOP = gstin("18", "AAAAA1111A")
MH, AS = gstin("27"), gstin("18")
TAX_ITEM, NIL_ITEM, EXEMPT_ITEM, NON_GST_ITEM, NULL_ITEM = 201, 202, 203, 204, 205


def run(db, script, params=()):
    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute(script, params)
        con.commit()
    finally:
        con.close()


@pytest.fixture()
def shop(env):
    client, db = env
    for key, value in (("shop_gstin", SHOP), ("shop_gst_state_code", "18"), ("shop_name", "Test Shop"),
                       ("shop_address", "AT Road, Jorhat")):
        run(db, "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value))
    for cid, code, name, address, number in ((10, "B-MH", "Mumbai Traders", "Fort, Mumbai", MH),
                                             (11, "B-AS", "Jorhat Stores", "AT Road, Jorhat", AS),
                                             (12, "U-1", "Meera", "Old address", None)):
        run(db, "INSERT INTO customers(id, code, name, address, gstin) VALUES (?,?,?,?,?)",
            (cid, code, name, address, number))
    for item_id, sku, tax_class, price in ((TAX_ITEM, "S06A-TAX", "taxable", 22000),
                                           (NIL_ITEM, "S06A-NIL", "nil_rated", 10000),
                                           (EXEMPT_ITEM, "S06A-EXE", "exempt", 10000),
                                           (NON_GST_ITEM, "S06A-NONGST", "non_gst", 10000),
                                           (NULL_ITEM, "S06A-NULL", None, 10000)):
        run(db, "INSERT INTO items(id, sku, name, unit, allow_fraction, sell_price, gst_rate_bp, hsn, tax_class) "
                "VALUES (?, ?, ?, 'Pack', 0, ?, ?, '1702', ?)",
            (item_id, sku, sku, price, 500 if tax_class == "taxable" else 0, tax_class))
        buy(client, item_id, 50000, 1000, f"S06A-{sku}")
    return client, db


@pytest.fixture()
def v2(monkeypatch):
    """Simulate a sale-time snapshot saved at rules_version 2 without changing checkout code."""
    monkeypatch.setattr(gst_supply, "RULES_VERSION", 2)


def cut_over(db):
    run(db, "INSERT INTO settings(key, value) VALUES ('gst_cutover_at', '2000-01-01 00:00:00')")


def lines_of(*item_ids):
    return [{"item_id": item_id, "qty_milli": 1000} for item_id in item_ids]


def bill(client, *, customer=None, supply=None, lines=None, key=None, expect=201):
    lines = lines or [{"item_id": TAX_ITEM, "qty_milli": 1000}]
    body = {"cashier_id": 2, "customer_id": customer, "lines": lines}
    if supply is not None:
        body["supply"] = supply
    preview = client.post("/api/bills/preview", json={k: v for k, v in body.items() if k != "cashier_id"})
    body["payments"] = [{"mode": "cash", "amount": preview.json().get("net_total", 1)}]
    response = client.post("/api/bills", json=body, headers={"Idempotency-Key": key or f"s06a-{uuid4()}"})
    assert response.status_code == expect, response.text
    return response.json()


def invoice(client, bill_id, fmt="invoice_a5"):
    return client.get(f"/api/bills/{bill_id}/print?format={fmt}")


def title_of(response):
    match = TITLE_HTML.search(response.text)
    assert match, response.text[:500]
    return match.group(1)


def fingerprint(db):
    counts = tuple(q(db, f"SELECT COUNT(*) FROM {table}")[0][0] for table in (
        "bills", "bill_lines", "bill_gst", "payments", "stock_movements", "journal_entries",
        "journal_lines", "sales_returns", "document_sequences", "idempotency_keys"))
    journal_totals = q(db, "SELECT COALESCE(SUM(debit),0), COALESCE(SUM(credit),0) FROM journal_lines")[0]
    stock_totals = q(db, "SELECT COALESCE(SUM(qty_change_milli),0), COALESCE(SUM(value_change),0) "
                         "FROM stock_movements")[0]
    return counts, journal_totals, stock_totals


# ---------- pure resolver: supported and unresolved policy ----------
@pytest.mark.parametrize("classes, recipient_type, status, title, code", [
    (["taxable"], "registered", "resolved", "TAX INVOICE", None),
    (["taxable"], "unregistered", "resolved", "TAX INVOICE", None),
    (["exempt"], "registered", "resolved", "BILL OF SUPPLY", None),
    (["exempt"], "unregistered", "resolved", "BILL OF SUPPLY", None),
    (["nil_rated"], "registered", "resolved", "BILL OF SUPPLY", None),
    (["nil_rated"], "unregistered", "resolved", "BILL OF SUPPLY", None),
    (["exempt", "nil_rated"], "registered", "resolved", "BILL OF SUPPLY", None),
    (["exempt", "nil_rated"], "unregistered", "resolved", "BILL OF SUPPLY", None),
    (["taxable", "exempt"], "unregistered", "resolved", "INVOICE-CUM-BILL OF SUPPLY", None),
    (["taxable", "nil_rated"], "unregistered", "resolved", "INVOICE-CUM-BILL OF SUPPLY", None),
    (["taxable", "exempt", "nil_rated"], "unregistered", "resolved", "INVOICE-CUM-BILL OF SUPPLY", None),
    (["taxable", "exempt"], "registered", "unresolved", None, "registered_mixed_basket"),
    (["taxable", "nil_rated"], "registered", "unresolved", None, "registered_mixed_basket"),
    (["non_gst"], "unregistered", "unresolved", None, "non_gst_line"),
    (["exempt", "non_gst"], "registered", "unresolved", None, "non_gst_line"),
    (["taxable", "non_gst"], "unregistered", "unresolved", None, "non_gst_line"),
    ([None], "unregistered", "unresolved", None, "missing_tax_class"),
    (["taxable", None], "registered", "unresolved", None, "missing_tax_class"),
    ([None], "registered", "unresolved", None, "missing_tax_class"),
    (["bogus"], "unregistered", "unresolved", None, "unknown_tax_class"),
])
def test_resolver_policy_table(classes, recipient_type, status, title, code):
    result = titles.resolve_title([{"tax_class": value} for value in classes], recipient_type)
    assert (result.status, result.title, result.code) == (status, title, code)
    assert result.ok is (status == "resolved")


@pytest.mark.parametrize("recipient_type, expected", [("registered", "TAX INVOICE"), ("unregistered", "TAX INVOICE")])
def test_missing_rate_with_a_known_classification_resolves_without_reading_rate(recipient_type, expected):
    assert titles.resolve_title([{"tax_class": "taxable"}], recipient_type).title == expected
    assert titles.resolve_title([{"tax_class": "exempt", "gst_rate_bp": None}], recipient_type).title == "BILL OF SUPPLY"
    assert titles.resolve_title([{"tax_class": "nil_rated", "gst_rate_bp": None}], recipient_type).title == "BILL OF SUPPLY"


@pytest.mark.parametrize("line", [
    {"gst_rate_bp": 500},
    {"tax_class": None, "gst_rate_bp": 0},
    {"tax_class": None, "gst_rate_bp": 500},
    {"tax_class": "", "gst_rate_bp": 0},
    {"tax_class": "   ", "gst_rate_bp": 500},
])
def test_null_or_blank_classification_is_never_inferred_from_the_rate(line):
    result = titles.resolve_title([line], "unregistered")
    assert result.status == "unresolved" and result.code == "missing_tax_class" and result.title is None
    assert "never inferred from the GST rate" in result.reason


def test_empty_basket_is_a_distinct_invalid_basket_result():
    for recipient_type in ("registered", "unregistered"):
        result = titles.resolve_title([], recipient_type)
        assert result.status == "invalid_basket" and result.code == "empty_basket"
        assert result.title is None and result.ok is False
        assert "No bill lines were saved" in result.reason


@pytest.mark.parametrize("recipient_type", [None, "", "walk_in", 1])
def test_invalid_recipient_type_is_unresolved_without_guessing(recipient_type):
    result = titles.resolve_title([{"tax_class": "taxable"}], recipient_type)
    assert result.status == "unresolved" and result.code == "invalid_recipient_type"


def test_resolver_is_deterministic_and_does_not_mutate_saved_lines():
    lines = [{"tax_class": "taxable", "gst_rate_bp": 500}, {"tax_class": "exempt", "gst_rate_bp": 0}]
    before = [dict(line) for line in lines]
    first = titles.resolve_title(lines, "unregistered")
    second = titles.resolve_title(lines, "unregistered")
    assert first == second and first.title == "INVOICE-CUM-BILL OF SUPPLY"
    assert lines == before
    assert titles.resolve_for_version(lines, "unregistered", 2) == first
    for version in (1, 3, None, True, "2"):
        result = titles.resolve_for_version(lines, "unregistered", version)
        assert result.status == "unresolved" and result.code == "unsupported_rules_version"
        assert "not supported by this application" in result.reason


# ---------- rules_version 2: end-to-end titles and refusals ----------
@pytest.mark.parametrize("item_ids, customer, expected", [
    ([TAX_ITEM], None, "TAX INVOICE"),
    ([TAX_ITEM], 11, "TAX INVOICE"),
    ([EXEMPT_ITEM], None, "BILL OF SUPPLY"),
    ([NIL_ITEM], 11, "BILL OF SUPPLY"),
    ([EXEMPT_ITEM, NIL_ITEM], None, "BILL OF SUPPLY"),
    ([TAX_ITEM, NIL_ITEM], None, "INVOICE-CUM-BILL OF SUPPLY"),
    ([TAX_ITEM, EXEMPT_ITEM], None, "INVOICE-CUM-BILL OF SUPPLY"),
])
def test_v2_supported_titles_use_saved_classification_and_recipient_type(shop, v2, item_ids, customer, expected):
    client, db = shop
    cut_over(db)
    saved = bill(client, customer=customer, lines=lines_of(*item_ids), key=f"s06a-supported-{uuid4()}")
    assert saved["gst"]["rules_version"] == 2
    for fmt in ("invoice_a5", "invoice_a5_portrait"):
        response = invoice(client, saved["id"], fmt)
        assert response.status_code == 200, response.text
        assert title_of(response) == expected


@pytest.mark.parametrize("item_ids, customer, phrases", [
    ([TAX_ITEM, EXEMPT_ITEM], 11, ("registered recipient", "Rule 46A", "unapproved operational option")),
    ([TAX_ITEM, NIL_ITEM], 11, ("registered recipient", "Rule 46A", "unapproved operational option")),
    ([EXEMPT_ITEM, NON_GST_ITEM], None, ("non-GST line", "No final GST document title is approved")),
    ([NON_GST_ITEM], None, ("non-GST line", "No final GST document title is approved")),
    ([TAX_ITEM, NON_GST_ITEM], None, ("non-GST line", "No final GST document title is approved")),
    ([NULL_ITEM], None, ("no saved tax classification", "never inferred from the GST rate")),
    ([TAX_ITEM, NULL_ITEM], 11, ("no saved tax classification", "Line 2")),
])
def test_v2_unresolved_baskets_are_refused_before_any_writes(shop, v2, item_ids, customer, phrases):
    client, db = shop
    cut_over(db)
    before = fingerprint(db)
    tracked = ("bills", "bill_lines", "bill_gst", "payments", "stock_movements", "journal_entries",
               "journal_lines", "document_sequences", "idempotency_keys")
    counts_before = {table: q(db, f"SELECT COUNT(*) FROM {table}")[0][0] for table in tracked}
    body = {"customer_id": customer, "lines": lines_of(*item_ids)}
    preview = client.post("/api/bills/preview", json=body)
    assert preview.status_code == 409, preview.text
    for phrase in phrases:
        assert phrase in preview.json()["detail"], (phrase, preview.text)

    key = f"s06b-refused-{uuid4()}"
    response = client.post("/api/bills",
                           json={**body, "payments": [{"mode": "cash", "amount": 100000}]},
                           headers={"Idempotency-Key": key})
    assert response.status_code == 409, response.text
    for phrase in phrases:
        assert phrase in response.json()["detail"], (phrase, response.text)
    assert "This sale cannot be completed" in response.json()["detail"]

    # Nothing was numbered, stocked, paid, journalised or recorded for idempotency.
    assert fingerprint(db) == before
    for table in tracked:
        assert q(db, f"SELECT COUNT(*) FROM {table}")[0][0] == counts_before[table], table


def test_v2_refused_basket_posts_after_classification_correction(shop, v2):
    client, db = shop
    cut_over(db)
    key = f"s06b-retry-{uuid4()}"
    body = {"customer_id": None, "lines": lines_of(NULL_ITEM)}
    refused = client.post("/api/bills",
                          json={**body, "payments": [{"mode": "cash", "amount": 100000}]},
                          headers={"Idempotency-Key": key})
    assert refused.status_code == 409 and "no saved tax classification" in refused.json()["detail"]
    assert q(db, "SELECT COUNT(*) FROM document_sequences") == [(0,)]
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys") == [(0,)]

    run(db, "UPDATE items SET tax_class='nil_rated' WHERE id=?", (NULL_ITEM,))
    preview = client.post("/api/bills/preview", json=body)
    assert preview.status_code == 200, preview.text
    saved_response = client.post("/api/bills", json={
        **body, "payments": [{"mode": "cash", "amount": preview.json()["net_total"]}]},
        headers={"Idempotency-Key": key})
    assert saved_response.status_code == 201, saved_response.text
    saved = saved_response.json()
    assert saved["gst"]["rules_version"] == 2
    assert title_of(invoice(client, saved["id"])) == "BILL OF SUPPLY"
    assert q(db, "SELECT COUNT(*) FROM document_sequences") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys") == [(1,)]


@pytest.mark.parametrize("version, lines, phrase", [
    (2, [{"tax_class": "non_gst"}], "No final GST document title is approved"),
    (3, [{"tax_class": "taxable"}], "not supported by this application"),
])
def test_print_gate_refuses_unresolved_and_unknown_saved_versions(shop, version, lines, phrase):
    from app.db.engine import build_engine
    from app.services import invoice_data
    from app.services.db import Db
    from app.services.errors import ServiceError

    _client, db = shop
    engine = build_engine(f"sqlite:///{db.as_posix()}")
    try:
        with engine.connect() as conn:
            bill = {"status": "posted", "customer_id": None, "lines": lines, "gst": {
                "rules_version": version, "recipient_type": "unregistered", "shop_name": "Test Shop",
                "shop_address": "AT Road, Jorhat", "shop_gstin": SHOP}}
            with pytest.raises(ServiceError) as exc:
                invoice_data.build_invoice(Db(conn), bill, "duplicate")
        assert exc.value.status_code == 409 and phrase in exc.value.detail
    finally:
        engine.dispose()


def test_v2_empty_basket_reaches_a_distinct_invalid_basket_gate(shop):
    from app.db.engine import build_engine
    from app.services import invoice_data
    from app.services.db import Db
    from app.services.errors import ServiceError

    _client, db = shop
    engine = build_engine(f"sqlite:///{db.as_posix()}")
    try:
        with engine.connect() as conn:
            bill = {"status": "posted", "lines": [], "gst": {
                "rules_version": 2, "recipient_type": "unregistered", "shop_name": "Test Shop",
                "shop_address": "AT Road, Jorhat", "shop_gstin": SHOP}}
            with pytest.raises(ServiceError) as exc:
                invoice_data.build_invoice(Db(conn), bill, "duplicate")
        assert exc.value.status_code == 409 and "No bill lines were saved" in exc.value.detail
    finally:
        engine.dispose()


# ---------- historical compatibility ----------
def test_historical_v1_snapshot_titles_are_preserved_and_never_gated(shop):
    client, db = shop
    cut_over(db)
    cases = [
        ("registered mixed stays Tax Invoice", [TAX_ITEM, EXEMPT_ITEM], 11, "TAX INVOICE"),
        ("unregistered taxable + non-GST keeps old mixed title", [TAX_ITEM, NON_GST_ITEM], None,
         "INVOICE-CUM-BILL OF SUPPLY"),
        ("pure non-GST keeps old Bill of Supply title", [NON_GST_ITEM], None, "BILL OF SUPPLY"),
        ("taxable + unresolved keeps old mixed title", [TAX_ITEM, NULL_ITEM], None, "INVOICE-CUM-BILL OF SUPPLY"),
        ("registered exempt + nil stays Bill of Supply", [EXEMPT_ITEM, NIL_ITEM], 11, "BILL OF SUPPLY"),
    ]
    for label, item_ids, customer, expected in cases:
        saved = bill(client, customer=customer, lines=lines_of(*item_ids), key=f"s06a-v1-{uuid4()}")
        assert saved["gst"]["rules_version"] == 1, label
        response = invoice(client, saved["id"])
        assert response.status_code == 200, (label, response.text)
        assert title_of(response) == expected, label


def test_legacy_bills_without_a_snapshot_keep_rate_based_titles(shop):
    client, db = shop
    legacy_zero = bill(client, lines=[{"item_id": NIL_ITEM, "qty_milli": 1000}], key="s06a-legacy-zero")
    assert "gst" not in legacy_zero
    zero_response = invoice(client, legacy_zero["id"])
    assert zero_response.status_code == 200 and title_of(zero_response) == "BILL OF SUPPLY"
    legacy_tax = bill(client, lines=[{"item_id": TAX_ITEM, "qty_milli": 1000}], key="s06a-legacy-tax")
    assert "gst" not in legacy_tax
    tax_response = invoice(client, legacy_tax["id"])
    assert tax_response.status_code == 200 and title_of(tax_response) == "TAX INVOICE"


# ---------- saved buyer identity and preserved neighbouring outputs ----------
def test_v2_title_and_buyer_come_from_saved_snapshot_not_the_current_customer_master(shop, v2):
    client, db = shop
    cut_over(db)
    supply = {"recipient_name": "Meera", "recipient_address": "Old address", "recipient_state_code": "18"}
    saved = bill(client, customer=12, supply=supply, lines=lines_of(TAX_ITEM, NIL_ITEM), key="s06a-snapshot-identity")
    assert saved["gst"]["recipient_name"] == "Meera"
    first = invoice(client, saved["id"])
    assert first.status_code == 200 and title_of(first) == "INVOICE-CUM-BILL OF SUPPLY"
    assert "Meera" in first.text and "Old address" in first.text
    run(db, "UPDATE customers SET name='Changed Master', address='New Master Address', gstin=? WHERE id=12", (AS,))
    second = invoice(client, saved["id"])
    assert second.status_code == 200 and title_of(second) == "INVOICE-CUM-BILL OF SUPPLY"
    assert "Meera" in second.text and "Old address" in second.text
    for changed in ("Changed Master", "New Master Address", AS):
        assert changed not in second.text


def test_v2_reclassification_does_not_change_the_saved_title(shop, v2):
    client, db = shop
    cut_over(db)
    saved = bill(client, lines=lines_of(NIL_ITEM), key="s06a-reclass")
    line_id = saved["lines"][0]["id"]
    before = invoice(client, saved["id"])
    assert before.status_code == 200 and title_of(before) == "BILL OF SUPPLY"

    reclassified = client.post("/api/gst/reclassifications", json={
        "bill_line_ids": [line_id], "new_class": "non_gst", "reason": "Owner-approved reporting correction",
        "confirm": True})
    assert reclassified.status_code == 200, reclassified.text
    assert reclassified.json()["saved"] is True
    assert q(db, "SELECT tax_class FROM bill_lines WHERE id=?", (line_id,)) == [("nil_rated",)]
    assert q(db, "SELECT tax_class FROM gst_effective_line_class WHERE bill_line_id=?", (line_id,)) == [("non_gst",)]

    after = invoice(client, saved["id"])
    assert after.status_code == 200, after.text
    assert title_of(after) == "BILL OF SUPPLY"
    assert title_of(after) == title_of(before)


def test_v2_credit_note_title_and_non_tax_receipt_paths_are_unchanged(shop, v2):
    client, db = shop
    cut_over(db)
    saved = bill(client, lines=lines_of(TAX_ITEM), key="s06a-credit-note")
    assert title_of(invoice(client, saved["id"])) == "TAX INVOICE"
    line_id = saved["lines"][0]["id"]
    returned = client.post("/api/returns", json={
        "bill_id": saved["id"], "refund_mode": "cash", "approved_by": 4, "reason": "Returned part",
        "lines": [{"bill_line_id": line_id, "qty_milli": 1000}]})
    assert returned.status_code == 201, returned.text
    note = client.get(f"/api/returns/{returned.json()['id']}/credit-note")
    assert note.status_code == 200, note.text
    assert "<h2>CREDIT NOTE</h2>" in note.text
    assert "INVOICE-CUM-BILL" not in note.text and "TAX INVOICE" not in note.text
    assert "For Test Shop" in note.text and "Authorised Signatory" in note.text

    for fmt in ("80mm", "a5"):
        receipt = invoice(client, saved["id"], fmt)
        assert receipt.status_code == 200
        assert "SALES RECEIPT" in receipt.text and "NOT A TAX INVOICE" in receipt.text
        assert "INVOICE-CUM-BILL OF SUPPLY" not in receipt.text
