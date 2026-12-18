"""Slice A GST workings contract tests, derived from the frozen synthetic plan."""
import re
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import event

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import auth, billing, c6_support, purchase_returns, sales_returns  # noqa: E402

REPORT = "/api/reports/gst-workings"
IST = timezone(timedelta(hours=5, minutes=30))
TODAY = datetime.now(IST).date()
PERIOD_KEY = TODAY.strftime("%Y-%m")
PERIOD = {"period_type": "month", "period_key": PERIOD_KEY}
EXPECTED_RESPONSE_KEYS = {
    "period_type", "period_key", "start_date", "end_date", "generated_at_ist",
    "report_status", "opening", "counts", "data_gaps", "outward", "hsn_summary",
    "filing_readiness", "warnings", "readiness_reasons", "labels", "ledger_bridge",
    "exceptions", "unclassified_movements",
    # P1G2 S2 (deliberate): operational UQC fields; none of them can mean ready to file
    "uqc_status", "review_required", "uqc_readiness_reasons", "uqc_notice",
}
LEDGER_BRIDGE_CODES = {"1000", "1010", "1201", "1202", "1203", "2100", "2101", "2102", "2200"}
OUTWARD_ROW_KEYS = {"gst_rate_bp", "taxable_paise", "cgst_paise", "sgst_paise", "igst_paise", "document_count"}


@pytest.fixture()
def gst_env(tmp_path, monkeypatch):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "gst-workings.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript("""
      INSERT INTO users(id,name,role) VALUES
        (1,'GST Owner','owner'),(2,'GST Manager','manager'),
        (3,'GST Cashier','cashier'),(4,'GST Viewer','viewer');
    """)
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    app.state.gst_workings_test_engine = engine
    monkeypatch.setattr(billing, "now_ist", lambda: f"{TODAY.isoformat()} 12:00:00")
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    del app.state.gst_workings_test_engine
    engine.dispose()


def test_t01_pins_v4_inclusive_tax_math_through_real_sale_service(gst_env):
    client, db_path = gst_env
    with client.acting_as(1):
        item_id = create_synthetic_item(client, sku="TEST-650", name="₹650 test item", unit="Pack",
                                        sell_price=65000, cost_price=30000, gst_rate_bp=500,
                                        hsn="TEST-HSN-650")
        post_synthetic_opening(client, item_id, cost_price=30000, opening_cash=65000)
        bill = post_synthetic_sale(client, item_id=item_id, amount=65000)
    assert (bill["taxable"], bill["cgst"], bill["sgst"], bill["net_total"]) == (61904, 1548, 1548, 65000)
    line = bill["lines"][0]
    assert (line["taxable"], line["cgst"], line["sgst"], line["gst_rate_bp"]) == (61904, 1548, 1548, 500)
    journal = sale_journal(db_path, bill["id"])
    assert journal["2100"] == (0, 1548)
    assert journal["2101"] == (0, 1548)
    assert journal["4000"] == (0, 61904)
    assert journal_date(db_path, "sale", bill["id"]) == bill["bill_at"][:10]


def create_synthetic_item(client, *, sku, name, unit, sell_price, cost_price, gst_rate_bp, hsn):
    """Create one test item through the normal API."""
    item_response = client.post("/api/items", json={
        "sku": sku, "name": name, "unit": unit, "sell_price": sell_price,
        "cost_price": cost_price, "gst_rate_bp": gst_rate_bp, "hsn": hsn,
        "allow_fraction": 1,
    })
    assert item_response.status_code == 201, item_response.text
    return item_response.json()["id"]


def post_synthetic_opening(client, item_id, *, cost_price, opening_cash=0, extra_item_ids=(), qty_milli=1000,
                           as_of=None):
    """Post opening stock and cash separately so tests can create several documents."""
    zeros = {"status": "verified", "input_cgst": 0, "input_sgst": 0, "input_igst": 0,
             "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0}
    opening = client.post("/api/opening", json={
        "as_of": as_of or (TODAY - timedelta(days=1)).isoformat(), "cash": opening_cash,
        "equity_account": "3000", "lines": [
            {"item_id": item_id, "qty_milli": qty_milli, "unit_cost": cost_price},
            *[{"item_id": extra_id, "qty_milli": 1000, "unit_cost": 0} for extra_id in extra_item_ids],
        ],
        "gst_opening": zeros,
    })
    assert opening.status_code == 201, opening.text


def post_synthetic_sale(client, *, item_id, amount, extra_item_ids=(), customer_id=None, qty_milli=1000):
    """Post a sale through the normal bill API without creating another opening."""
    sale = client.post("/api/bills", json={
        "customer_id": customer_id,
        "lines": [{"item_id": item_id, "qty_milli": qty_milli},
                  *[{"item_id": extra_id, "qty_milli": 1000} for extra_id in extra_item_ids]],
        "payments": [{"mode": "cash", "amount": amount, "tendered": amount}],
    }, headers={"Idempotency-Key": f"gst-sale-{uuid4()}"})
    assert sale.status_code == 201, sale.text
    return sale.json()


def db_rows(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def sale_journal(db_path, bill_id):
    rows = db_rows(db_path, """
      SELECT a.code, SUM(l.debit), SUM(l.credit)
      FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id
      JOIN accounts a ON a.id=l.account_id
      WHERE e.source_type='sale' AND e.source_ref=? GROUP BY a.code ORDER BY a.code
    """, (str(bill_id),))
    return {code: (debit, credit) for code, debit, credit in rows}


def journal_date(db_path, source_type, source_ref):
    rows = db_rows(db_path, "SELECT entry_date FROM journal_entries WHERE source_type=? AND source_ref=?",
                   (source_type, str(source_ref)))
    assert len(rows) == 1
    return rows[0][0]


def database_snapshot(db_path):
    con = sqlite3.connect(db_path)
    try:
        master = con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        tables = [name for kind, name, _sql in master if kind == "table"]
        rows = {}
        for name in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            rows[name] = con.execute(f"SELECT * FROM {quoted} ORDER BY rowid").fetchall()
        return master, rows
    finally:
        con.close()


def seed_direct_posted_bill(db_path, *, item_id, invoice_no, business_date, taxable, cgst, sgst,
                            gst_rate_bp=500, hsn="TEST-HSN-B", gross=None):
    """Direct SQL is reserved for the deliberately unreachable corruption/orphan fixtures."""
    gross = taxable + cgst + sgst if gross is None else gross
    con = sqlite3.connect(db_path)
    try:
        bill_id = con.execute("""INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,
          taxable,cgst,sgst,igst,round_off,net_total,credit_due,status)
          VALUES (?, ?, NULL, 1, 'inclusive', ?, ?, ?, 0, 0, ?, 0, 'open')""",
          (invoice_no, f"{business_date} 12:00:00", taxable, cgst, sgst, gross)).lastrowid
        con.execute("""INSERT INTO bill_lines(bill_id,line_no,item_id,product,hsn,qty_milli,unit_price,
          discount,taxable,gst_rate_bp,cgst,sgst,igst,line_total,unit_cost,cogs)
          VALUES (?,1,?,'Synthetic direct bill',?,1000,?,0,?,?,?, ?,0,?,0,0)""",
          (bill_id, item_id, hsn, gross, taxable, gst_rate_bp, cgst, sgst, gross))
        con.execute("INSERT INTO payments(bill_id,mode,amount,tendered) VALUES (?,'cash',?,?)", (bill_id, gross, gross))
        con.execute("UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
        con.commit()
        return bill_id
    finally:
        con.close()


def seed_direct_journal(db_path, *, journal_no, source_type, source_ref, entry_date, lines):
    con = sqlite3.connect(db_path)
    try:
        entry_id = con.execute("""INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref,
          memo,posted_by,status) VALUES (?,?,?,?,?,1,'draft')""",
          (journal_no, entry_date, source_type, source_ref, "Synthetic GST fixture")).lastrowid
        for code, debit, credit in lines:
            account_id = con.execute("SELECT id FROM accounts WHERE code=?", (code,)).fetchone()[0]
            con.execute("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (?,?,?,?)",
                        (entry_id, account_id, debit, credit))
        con.execute("UPDATE journal_entries SET status='posted' WHERE id=?", (entry_id,))
        con.commit()
        return entry_id
    finally:
        con.close()


def seed_direct_posted_purchase(db_path, *, supplier_id, item_id, bill_no, bill_date,
                                entry_date, taxable=10000, cgst=250, sgst=250):
    """Controlled document/journal pair for the immutable purchase-date mismatch case."""
    con = sqlite3.connect(db_path)
    try:
        purchase_id = con.execute("""INSERT INTO purchases(supplier_id,bill_no,bill_date,supply_type,
          payment_mode,taxable,cgst,sgst,igst,total,reviewed_by,status)
          VALUES (?,?,?,'intra','credit',?,?,?,0,?,1,'draft')""",
          (supplier_id, bill_no, bill_date, taxable, cgst, sgst, taxable + cgst + sgst)).lastrowid
        con.execute("""INSERT INTO purchase_lines(purchase_id,item_id,hsn,qty_milli,unit_cost,gst_rate_bp,
          taxable,cgst,sgst,igst,line_total) VALUES (?,?, 'TEST-HSN-B',1000,10000,500,?,?,?,0,?)""",
          (purchase_id, item_id, taxable, cgst, sgst, taxable + cgst + sgst))
        con.execute("UPDATE purchases SET status='posted' WHERE id=?", (purchase_id,))
        con.commit()
    finally:
        con.close()
    entry_id = seed_direct_journal(db_path, journal_no=f"JE-{bill_no}", source_type="purchase",
        source_ref=str(purchase_id), entry_date=entry_date,
        lines=[("5000", taxable, 0), ("1201", cgst, 0), ("1202", sgst, 0),
               ("2000", 0, taxable + cgst + sgst)])
    return purchase_id, entry_id


def cess_keys(value, path=""):
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else key
            if re.search(r"(^|_)cess($|_)", key, flags=re.IGNORECASE) and child_path != "labels.cess":
                yield child_path
            yield from cess_keys(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from cess_keys(child, f"{path}[{index}]")


@pytest.mark.parametrize("user_id", [1, 2], ids=["owner", "manager"])
def test_slice_a_owner_manager_get_approved_report_shape(gst_env, user_id):
    client, _db = gst_env
    with client.acting_as(user_id):
        response = client.get(REPORT, params=PERIOD)
    assert response.status_code == 200, response.text
    report = response.json()
    assert set(report) == EXPECTED_RESPONSE_KEYS
    assert report["period_type"] == "month"
    assert report["period_key"] == PERIOD_KEY
    assert report["start_date"] == TODAY.replace(day=1).isoformat()
    next_month = (TODAY.replace(day=28) + timedelta(days=4)).replace(day=1)
    assert report["end_date"] == (next_month - timedelta(days=1)).isoformat()
    assert report["report_status"] == "operational_not_filing"
    assert report["filing_readiness"] == "not_ready_to_file"
    assert set(report["opening"]) == {"status", "unresolved", "balances_by_account"}
    assert set(report["counts"]) == {"posted_sales", "return_postings", "voids", "posted_purchases",
                                      "purchase_returns", "draft_purchases"}
    assert set(report["data_gaps"]) == {"gstin_exception_documents", "missing_hsn_lines",
        "unresolved_zero_rate_lines", "unresolved_zero_rate_documents", "document_journal_differences",
        "orphan_documents", "orphan_journals", "draft_purchases", "undated_drafts",
        "unclassified_ledger_movement"}
    assert report["labels"]["input_tax"] == "per_books_eligibility_not_assessed"
    # P1G2 S2 (deliberate): the stale "unavailable_unit_uqc_not_saved" label is replaced by a computed operational value
    assert report["labels"]["hsn_quantity"] == "operational_unverified"
    assert report["labels"]["returns"] == "operational_workings_not_statutory_gst_credit_notes"
    assert report["labels"]["gstin_history"] == "uses_saved_bill_gst_snapshot_current_customer_master_only_for_legacy"
    assert report["labels"]["cess"] == (
        "unsupported_excluded_compensation_cess_nil_from_2026_02_01_pending_owner_confirmation"
    )
    assert set(report["labels"]) == {"input_tax", "hsn_quantity", "returns", "gstin_history", "cess"}
    assert report["warnings"][0] == {
        "code": "not_ready_to_file", "message": "NOT READY TO FILE — operational workings only."
    }
    assert len(report["warnings"]) == 2
    assert "cess is unsupported and excluded" in report["warnings"][1]["message"].lower()
    assert "compensation cess is reported as nil from 2026-02-01" in report["warnings"][1]["message"].lower()
    assert report["opening"]["status"] == "not_posted"
    assert report["opening"]["unresolved"] is True
    opening_balances = report["opening"]["balances_by_account"]
    if opening_balances is not None:
        assert opening_balances == {} or all(value is None for value in opening_balances.values())
    assert report["outward"] == {"b2c": [], "gstin_exception": [], "all_documents": [],
                                 "unclassified_zero_rate": []}
    assert report["hsn_summary"] == []
    assert report["exceptions"] == []
    assert report["unclassified_movements"] == []
    assert "unresolved_gst_opening" in report["readiness_reasons"]
    assert set(report["ledger_bridge"][0]) == {
        "account_code", "opening_signed_paise", "debit_paise", "credit_paise",
        "document_movement_paise", "settlement_correction_movement_paise",
        "unclassified_movement_paise", "closing_signed_paise",
    }
    assert {row["account_code"] for row in report["ledger_bridge"]} == LEDGER_BRIDGE_CODES


@pytest.mark.parametrize("user_id", [3, 4], ids=["cashier", "viewer"])
def test_slice_a_cashier_and_viewer_are_forbidden(gst_env, user_id):
    client, _db = gst_env
    with client.acting_as(user_id):
        response = client.get(REPORT, params=PERIOD)
    assert response.status_code == 403, response.text


def test_slice_a_anonymous_request_is_unauthorized(gst_env):
    client, _db = gst_env
    with client.anonymous():
        assert client.get(REPORT, params=PERIOD).status_code == 401


def test_slice_a_empty_current_period_is_zero_and_future_period_is_rejected(gst_env):
    client, _db = gst_env
    with client.acting_as(1):
        opening = client.post("/api/opening", json={"as_of": TODAY.replace(day=1).isoformat(), "cash": 1,
            "equity_account": "3000", "lines": [], "gst_opening": {
                "status": "verified", "input_cgst": 0, "input_sgst": 0, "input_igst": 0,
                "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0,
            }})
        assert opening.status_code == 201, opening.text
        current = client.get(REPORT, params=PERIOD)
        future_month = (TODAY.replace(day=28) + timedelta(days=4)).replace(day=1)
        future = client.get(REPORT, params={"period_type": "month", "period_key": future_month.strftime("%Y-%m")})
        prelaunch = client.get(REPORT, params={"period_type": "month", "period_key": "0001-01"})
        fy_start = TODAY.year if TODAY.month >= 4 else TODAY.year - 1
        quarter = ((TODAY.month - 4) % 12) // 3 + 1
        quarter_start_year = fy_start if quarter < 4 else fy_start + 1
        quarter_start_month = 4 + (quarter - 1) * 3 if quarter < 4 else 1
        quarter_end_month = quarter_start_month + 2
        quarter_end_year = quarter_start_year + (1 if quarter_end_month > 12 else 0)
        quarter_end_month = quarter_end_month - 12 if quarter_end_month > 12 else quarter_end_month
        quarter_key = f"{fy_start}-{(fy_start + 1) % 100:02d}-Q{quarter}"
        quarter_response = client.get(REPORT, params={"period_type": "quarter", "period_key": quarter_key})
    assert current.status_code == 200, current.text
    assert current.json()["counts"] == {
        "posted_sales": 0, "return_postings": 0, "voids": 0,
        "posted_purchases": 0, "purchase_returns": 0, "draft_purchases": 0,
    }
    assert current.json()["readiness_reasons"] == []
    cash_row = next(row for row in current.json()["ledger_bridge"] if row["account_code"] == "1000")
    assert cash_row["debit_paise"] == 1
    assert cash_row["document_movement_paise"] == 0
    assert "unclassified_ledger_movement" not in current.json()["readiness_reasons"]
    assert future.status_code == 422, future.text
    assert prelaunch.status_code == 200, prelaunch.text
    assert prelaunch.json()["start_date"] == "0001-01-01"
    assert prelaunch.json()["end_date"] == "0001-01-31"
    assert quarter_response.status_code == 200, quarter_response.text
    expected_quarter_start = date(quarter_start_year, quarter_start_month, 1)
    month_after_end = (date(quarter_end_year, quarter_end_month, 28) + timedelta(days=4)).replace(day=1)
    assert quarter_response.json()["start_date"] == expected_quarter_start.isoformat()
    assert quarter_response.json()["end_date"] == (month_after_end - timedelta(days=1)).isoformat()


def test_slice_a_zero_rate_rows_are_grouped_by_hsn_and_recorded_rate(gst_env):
    client, _db = gst_env
    with client.acting_as(1):
        item_id = create_synthetic_item(client, sku="TEST-ZERO", name="Synthetic zero-rate item", unit="kg",
                                        sell_price=3000, cost_price=0, gst_rate_bp=0,
                                        hsn="TEST-HSN-Z")
        post_synthetic_opening(client, item_id, cost_price=0, opening_cash=3000)
        bill = post_synthetic_sale(client, item_id=item_id, amount=3000)
        assert bill["lines"][0]["gst_rate_bp"] == 0 and bill["lines"][0]["hsn"] == "TEST-HSN-Z"
        assert (bill["taxable"], bill["cgst"], bill["sgst"]) == (3000, 0, 0)
        response = client.get(REPORT, params=PERIOD)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["outward"]["unclassified_zero_rate"] == [{
        "hsn": "TEST-HSN-Z", "gst_rate_bp": 0, "line_count": 1,
        "taxable_paise": 3000, "cgst_paise": 0, "sgst_paise": 0, "igst_paise": 0,
    }]
    assert "unresolved_zero_rate_lines" in report["readiness_reasons"]
    assert report["readiness_reasons"] == ["unresolved_zero_rate_lines"]
    assert "cess" in report["labels"]
    assert list(cess_keys(report)) == []


def test_t03a_two_zero_rate_lines_are_two_lines_on_one_reconciled_document(gst_env):
    client, db_path = gst_env
    with client.acting_as(1):
        first = create_synthetic_item(client, sku="TEST-ZERO-A", name="Synthetic zero A", unit="kg",
                                      sell_price=3000, cost_price=0, gst_rate_bp=0, hsn="TEST-HSN-Z")
        second = create_synthetic_item(client, sku="TEST-ZERO-B", name="Synthetic zero B", unit="kg",
                                       sell_price=2000, cost_price=0, gst_rate_bp=0, hsn="TEST-HSN-Z")
        post_synthetic_opening(client, first, cost_price=0, opening_cash=1, extra_item_ids=[second])
        bill = post_synthetic_sale(client, item_id=first, amount=5000, extra_item_ids=[second])
        assert len(bill["lines"]) == 2
        assert all(line["gst_rate_bp"] == 0 and line["cgst"] == line["sgst"] == line["igst"] == 0
                   for line in bill["lines"])
        journal = sale_journal(db_path, bill["id"])
        assert not ({"1201", "1202", "1203", "2100", "2101", "2102"} & journal.keys())
        response = client.get(REPORT, params=PERIOD)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["data_gaps"]["unresolved_zero_rate_lines"] == 2
    assert report["data_gaps"]["unresolved_zero_rate_documents"] == 1
    assert report["outward"]["unclassified_zero_rate"] == [{
        "hsn": "TEST-HSN-Z", "gst_rate_bp": 0, "line_count": 2,
        "taxable_paise": 5000, "cgst_paise": 0, "sgst_paise": 0, "igst_paise": 0,
    }]
    assert not any(row["type"] == "missing_journal" for row in report["exceptions"])


def test_t02_rate_grouping_hsn_missing_bucket_and_multiline_journal(gst_env):
    client, db_path = gst_env
    with client.acting_as(1):
        a = create_synthetic_item(client, sku="TEST-RATE-A", name="Rate A", unit="Pack",
                                  sell_price=11800, cost_price=0, gst_rate_bp=1800, hsn="TEST-HSN-A")
        b = create_synthetic_item(client, sku="TEST-RATE-B", name="Rate B", unit="Pack",
                                  sell_price=10500, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        c = create_synthetic_item(client, sku="TEST-RATE-C", name="Rate C", unit="Pack",
                                  sell_price=10500, cost_price=0, gst_rate_bp=500, hsn=None)
        post_synthetic_opening(client, a, cost_price=0, opening_cash=1, extra_item_ids=[b, c])
        bill = client.post("/api/bills", json={
            "lines": [{"item_id": a, "qty_milli": 1000}, {"item_id": b, "qty_milli": 1000},
                      {"item_id": c, "qty_milli": 1000}],
            "payments": [{"mode": "cash", "amount": 32800, "tendered": 32800}],
        }, headers={"Idempotency-Key": f"gst-multi-{uuid4()}"})
        assert bill.status_code == 201, bill.text
        saved = bill.json()
        assert [(line["taxable"], line["cgst"], line["sgst"], line["gst_rate_bp"], line["hsn"])
                for line in saved["lines"]] == [
            (10000, 900, 900, 1800, "TEST-HSN-A"),
            (10000, 250, 250, 500, "TEST-HSN-B"),
            (10000, 250, 250, 500, None),
        ]
        assert (saved["taxable"], saved["cgst"], saved["sgst"], saved["net_total"]) == (30000, 1400, 1400, 32800)
        journal = sale_journal(db_path, saved["id"])
        assert journal["2100"] == (0, 1400) and journal["2101"] == (0, 1400)
        assert journal["4000"] == (0, 30000)
        response = client.get(REPORT, params=PERIOD)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["outward"]["b2c"] == [
        {"gst_rate_bp": 500, "taxable_paise": 20000, "cgst_paise": 500, "sgst_paise": 500,
         "igst_paise": 0, "document_count": 1},
        {"gst_rate_bp": 1800, "taxable_paise": 10000, "cgst_paise": 900, "sgst_paise": 900,
         "igst_paise": 0, "document_count": 1},
    ]
    hsn_rows = report["hsn_summary"]
    expected_hsn_keys = {"hsn", "gst_rate_bp", "taxable_paise", "cgst_paise", "sgst_paise", "igst_paise",
                         # P1G2 S2 (deliberate): UQC, exact integer quantities and review flags; amounts are unchanged
                         "uqc", "mapping_status", "unit_labels", "sale_qty_milli", "return_qty_milli", "total_qty_milli",
                         "total_qty_display_3dp_operational", "review_flags"}
    assert all(set(row) == expected_hsn_keys for row in hsn_rows)
    hsn_by_key = {(row["hsn"], row["gst_rate_bp"]): row for row in hsn_rows if row["hsn"]}
    assert (hsn_by_key[("TEST-HSN-A", 1800)]["taxable_paise"],
            hsn_by_key[("TEST-HSN-A", 1800)]["cgst_paise"],
            hsn_by_key[("TEST-HSN-A", 1800)]["sgst_paise"]) == (10000, 900, 900)
    assert (hsn_by_key[("TEST-HSN-B", 500)]["taxable_paise"],
            hsn_by_key[("TEST-HSN-B", 500)]["cgst_paise"],
            hsn_by_key[("TEST-HSN-B", 500)]["sgst_paise"]) == (10000, 250, 250)
    missing_hsn_rows = [row for row in hsn_rows if not row["hsn"]]
    assert len(missing_hsn_rows) == 1
    assert (missing_hsn_rows[0]["gst_rate_bp"], missing_hsn_rows[0]["taxable_paise"],
            missing_hsn_rows[0]["cgst_paise"], missing_hsn_rows[0]["sgst_paise"]) == (500, 10000, 250, 250)
    assert sum(row["taxable_paise"] for row in hsn_rows) == 30000
    assert report["data_gaps"]["missing_hsn_lines"] == 1
    assert report["readiness_reasons"] == ["missing_hsn"]
    assert any(row["type"] == "missing_hsn" and row["document_ref"] == saved["invoice_no"]
               for row in report["exceptions"])


def test_customer_lock_still_applies_after_the_only_bill_is_voided(gst_env, monkeypatch):
    """Owner rule (2026-11-27): a voided bill still locks the customer's tax identity."""
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-LOCK-VOID", name="Lock void", unit="Pack",
                                     sell_price=11800, cost_price=0, gst_rate_bp=1800, hsn="TEST-HSN-A")
        customer = client.post("/api/customers", json={"name": "Void lock customer", "gstin": "SYNTHETIC-LOCK",
                                                        "address": "Old address"})
        assert customer.status_code == 201, customer.text
        cid = customer.json()["id"]
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, as_of="2026-04-30")
        monkeypatch.setattr(billing, "now_ist", lambda: "2026-06-30 12:00:00")
        sale = post_synthetic_sale(client, item_id=item, amount=11800, customer_id=cid)
        monkeypatch.setattr(sales_returns, "now_ist", lambda: "2026-07-01 12:00:00")
        voided = client.post(f"/api/bills/{sale['id']}/void", json={
            "refund_mode": "cash", "approved_by": 1, "reason": "synthetic lock void"})
        assert voided.status_code == 201, voided.text
        assert db_rows(db_path, "SELECT COUNT(*) FROM bill_voids WHERE bill_id=?", (sale["id"],)) == [(1,)]
        for body in ({"gstin": "SYNTHETIC-NEW"}, {"gstin": ""}, {"name": "Renamed"}, {"address": "New address"}):
            refused = client.put(f"/api/customers/{cid}", json=body)
            assert refused.status_code == 409, (body, refused.text)
        allowed = client.put(f"/api/customers/{cid}", json={"phone": "9000000009", "notes": "after void"})
        assert allowed.status_code == 200, allowed.text
        locks = client.get(f"/api/customers/{cid}/locks")
    assert locks.json() == {"has_bills": True, "locked_fields": ["gstin", "name", "address"]}


def test_t05a_walk_in_and_whitespace_gstin_customer_are_b2c(gst_env):
    client, _db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-B2C-IDENTITY", name="B2C identity", unit="Pack",
                                     sell_price=10500, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        customer = client.post("/api/customers", json={"name": "Whitespace GSTIN", "gstin": "   "})
        assert customer.status_code == 201, customer.text
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, qty_milli=2000)
        walk_in = post_synthetic_sale(client, item_id=item, amount=10500)
        whitespace = post_synthetic_sale(client, item_id=item, amount=10500, customer_id=customer.json()["id"])
        assert walk_in["customer_id"] is None
        assert whitespace["customer_id"] == customer.json()["id"]
        response = client.get(REPORT, params=PERIOD)
    assert response.status_code == 200, response.text
    assert response.json()["outward"]["gstin_exception"] == []


def test_t04_gstin_exception_full_void_remains_outside_b2c(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-GSTIN-VOID", name="GSTIN void", unit="Pack",
                                     sell_price=11800, cost_price=0, gst_rate_bp=1800, hsn="TEST-HSN-A")
        customer = client.post("/api/customers", json={"name": "Synthetic marked customer",
                                                        "gstin": "SYNTHETIC-MARKER", "address": "1 Marker Road"})
        assert customer.status_code == 201, customer.text
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, as_of="2026-04-30")
        monkeypatch.setattr(billing, "now_ist", lambda: "2026-06-30 12:00:00")
        sale = post_synthetic_sale(client, item_id=item, amount=11800, customer_id=customer.json()["id"])
        monkeypatch.setattr(sales_returns, "now_ist", lambda: "2026-07-01 12:00:00")
        voided = client.post(f"/api/bills/{sale['id']}/void", json={
            "refund_mode": "cash", "approved_by": 1, "reason": "synthetic GSTIN void"})
        assert voided.status_code == 201, voided.text
        assert voided.json()["return"]["refund_amount"] == 11800
        assert db_rows(db_path, "SELECT COUNT(*) FROM bill_voids WHERE bill_id=?", (sale["id"],)) == [(1,)]
        june = client.get(REPORT, params={"period_type": "month", "period_key": "2026-06"})
        july = client.get(REPORT, params={"period_type": "month", "period_key": "2026-07"})
    assert june.status_code == 200, june.text
    assert july.status_code == 200, july.text
    assert june.json()["outward"]["b2c"] == []
    assert june.json()["outward"]["gstin_exception"] == [{
        "gst_rate_bp": 1800, "taxable_paise": 10000, "cgst_paise": 900,
        "sgst_paise": 900, "igst_paise": 0, "document_count": 1,
    }]
    assert july.json()["outward"]["b2c"] == []
    assert july.json()["outward"]["gstin_exception"] == [{
        "gst_rate_bp": 1800, "taxable_paise": -10000, "cgst_paise": -900,
        "sgst_paise": -900, "igst_paise": 0, "document_count": 1,
    }]
    assert june.json()["readiness_reasons"] == ["gstin_exception_documents"]
    assert july.json()["readiness_reasons"] == ["gstin_exception_documents"]


def test_t05_and_t06_saved_tax_survives_customer_and_item_master_edits(gst_env, monkeypatch):
    client, _db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-SNAPSHOT", name="Snapshot item", unit="Pack",
                                     sell_price=10500, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-OLD")
        customer = client.post("/api/customers", json={"name": "Snapshot customer", "gstin": "SYNTHETIC-OLD",
                                                        "address": "2 Snapshot Road"})
        assert customer.status_code == 201, customer.text
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, qty_milli=2000, as_of="2026-04-30")
        monkeypatch.setattr(billing, "now_ist", lambda: "2026-05-20 12:00:00")
        sale = post_synthetic_sale(client, item_id=item, amount=10500, customer_id=customer.json()["id"])
        assert (sale["lines"][0]["gst_rate_bp"], sale["lines"][0]["hsn"]) == (500, "TEST-HSN-OLD")
        first_report = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
        updated_customer = client.put(f"/api/customers/{customer.json()['id']}", json={"gstin": ""})
        assert updated_customer.status_code == 409, updated_customer.text   # customer lock: GSTIN is fixed after a bill
        # Legacy data: simulates a GSTIN edit made before the customer lock existed. Keep this; it is not a
        # workaround. The GST report must still follow the current master for such legacy rows.
        con = sqlite3.connect(_db_path)
        con.execute("UPDATE customers SET gstin = '' WHERE id = ?", (customer.json()["id"],))
        con.commit()
        con.close()
        updated_item = client.put(f"/api/items/{item}", json={"gst_rate_bp": 1800, "hsn": "TEST-HSN-NEW"})
        assert updated_item.status_code == 200, updated_item.text
        monkeypatch.setattr(sales_returns, "now_ist", lambda: "2026-05-25 12:00:00")
        returned = client.post("/api/returns", json={"bill_id": sale["id"], "refund_mode": "cash",
            "approved_by": 1, "lines": [{"bill_line_id": sale["lines"][0]["id"], "qty_milli": 1000}]})
        assert returned.status_code == 201, returned.text
        assert (returned.json()["taxable"], returned.json()["cgst"], returned.json()["sgst"]) == (10000, 250, 250)
        second_report = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
    assert first_report.status_code == 200, first_report.text
    assert second_report.status_code == 200, second_report.text
    assert first_report.json()["outward"]["gstin_exception"]
    assert second_report.json()["outward"]["gstin_exception"] == []
    b2c_rows = second_report.json()["outward"]["b2c"]
    assert sum(row["taxable_paise"] for row in b2c_rows) == 0
    assert sum(row["cgst_paise"] + row["sgst_paise"] + row["igst_paise"] for row in b2c_rows) == 0
    assert b2c_rows == [{"gst_rate_bp": 500, "taxable_paise": 0, "cgst_paise": 0,
                         "sgst_paise": 0, "igst_paise": 0, "document_count": 2}]


def test_t10_t11_purchase_tax_and_same_period_return_are_per_books(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-PURCHASE-TAX", name="Purchase tax item", unit="kg",
                                     sell_price=10000, cost_price=10000, gst_rate_bp=500, hsn="TEST-HSN-B")
        post_synthetic_opening(client, item, cost_price=10000, opening_cash=1, as_of="2026-04-30")
        supplier = client.post("/api/suppliers", json={"name": "Purchase tax supplier", "state_code": "18"})
        assert supplier.status_code == 201, supplier.text
        created = client.post("/api/purchases", json={
            "supplier_id": supplier.json()["id"], "bill_no": "GST-P-LOCAL", "bill_date": "2026-05-03",
            "supply_type": "intra", "payment_mode": "credit",
            "lines": [{"item_id": item, "qty_milli": 2000, "unit_cost": 10000, "gst_rate_bp": 500}],
        })
        assert created.status_code == 201, created.text
        purchase_id = created.json()["id"]
        assert (created.json()["taxable"], created.json()["cgst"], created.json()["sgst"]) == (20000, 500, 500)
        assert client.post(f"/api/purchases/{purchase_id}/review", json={}).status_code == 200
        posted = client.post(f"/api/purchases/{purchase_id}/post", json={})
        assert posted.status_code == 200, posted.text
        monkeypatch.setattr(purchase_returns, "now_ist", lambda: "2026-05-25 12:00:00")
        returned = client.post("/api/purchase-returns", json={"purchase_id": purchase_id,
            "settlement_mode": "credit_adjust",
            "lines": [{"purchase_line_id": posted.json()["lines"][0]["id"], "qty_milli": 1000}]},
            headers={"Idempotency-Key": "gst-workings-pr-may-001"})
        assert returned.status_code == 201, returned.text
        assert (returned.json()["taxable"], returned.json()["cgst"], returned.json()["sgst"]) == (10000, 250, 250)
        assert journal_date(db_path, "purchase", purchase_id) == "2026-05-03"
        assert journal_date(db_path, "purchase_return", returned.json()["id"]) == "2026-05-25"
        report_response = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
    assert report_response.status_code == 200, report_response.text
    report = report_response.json()
    assert report["counts"]["posted_purchases"] == 1
    assert report["counts"]["purchase_returns"] == 1
    assert report["labels"]["input_tax"] == "per_books_eligibility_not_assessed"
    bridge = {row["account_code"]: row for row in report["ledger_bridge"]}
    assert bridge["1201"]["document_movement_paise"] == 250
    assert bridge["1202"]["document_movement_paise"] == 250


def test_t13_balanced_per_head_tax_mismatch_is_reported_by_source_key(gst_env):
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-T13", name="T13 source", unit="Pack",
                                     sell_price=21000, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, as_of="2026-04-30")
        bill_id = seed_direct_posted_bill(db_path, item_id=item, invoice_no="S-102-SYNTHETIC",
            business_date="2026-05-20", taxable=20000, cgst=500, sgst=500, gross=21000)
        entry_id = seed_direct_journal(db_path, journal_no="JE-T13-ALTERED", source_type="sale",
            source_ref=str(bill_id), entry_date="2026-05-20",
            lines=[("1000", 21000, 0), ("4000", 0, 20000), ("2101", 0, 1000)])
        assert db_rows(db_path, "SELECT SUM(debit),SUM(credit) FROM journal_lines WHERE entry_id=?", (entry_id,)) == [(21000, 21000)]
        assert db_rows(db_path, "SELECT source_type,source_ref FROM journal_entries WHERE id=?", (entry_id,)) == [("sale", str(bill_id))]
        response = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
    assert response.status_code == 200, response.text
    report = response.json()
    tax_diffs = {(row["account_code"], row["difference_paise"]) for row in report["exceptions"]
                 if row["type"] == "tax_difference" and row["document_ref"] == "S-102-SYNTHETIC"}
    assert tax_diffs == {("2100", 500), ("2101", -500)}
    assert all(set(row) == {"type", "document_ref", "document_line_id", "source_type", "source_ref",
                            "journal_entry_id", "account_code", "head", "difference_paise",
                            "document_date", "journal_entry_date"}
               for row in report["exceptions"])
    assert report["readiness_reasons"].count("document_journal_differences") == 1
    assert "orphan_documents_or_journals" not in report["readiness_reasons"]
    assert report["readiness_reasons"] == ["document_journal_differences"]


def test_t14_duplicate_source_is_rejected_by_schema_and_reported_defensively(gst_env):
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-T14", name="T14 source", unit="Pack",
                                     sell_price=21000, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, as_of="2026-04-30")
        bill_id = seed_direct_posted_bill(db_path, item_id=item, invoice_no="T-14-BILL",
            business_date="2026-05-20", taxable=20000, cgst=500, sgst=500, gross=21000)
        seed_direct_journal(db_path, journal_no="JE-T14-ONE", source_type="sale", source_ref=str(bill_id),
            entry_date="2026-05-20", lines=[("1000", 21000, 0), ("4000", 0, 20000),
                                          ("2100", 0, 500), ("2101", 0, 500)])
        con = sqlite3.connect(db_path)
        try:
            try:
                con.execute("INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref,status) "
                            "VALUES ('JE-T14-REJECTED','2026-05-20','sale',?,'draft')", (str(bill_id),))
            except sqlite3.IntegrityError:
                con.rollback()
            else:
                pytest.fail("frozen uq_journal_source accepted a duplicate source")
            con.execute("DROP INDEX uq_journal_source")
            con.commit()
        finally:
            con.close()
        duplicate_id = seed_direct_journal(db_path, journal_no="JE-T14-TWO", source_type="sale",
            source_ref=str(bill_id), entry_date="2026-05-20",
            lines=[("1000", 21000, 0), ("4000", 0, 20000), ("2100", 0, 500), ("2101", 0, 500)])
        assert db_rows(db_path, "SELECT status FROM journal_entries WHERE id=?", (duplicate_id,)) == [("posted",)]
        response = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert sum(row["taxable_paise"] for row in report["outward"]["all_documents"]) == 20000
    assert sum(row["credit_paise"] for row in report["ledger_bridge"] if row["account_code"] in {"2100", "2101"}) == 2000
    duplicates = [row for row in report["exceptions"] if row["type"] == "duplicate_journal"]
    assert len(duplicates) == 1 and duplicates[0]["document_ref"] == "T-14-BILL"


def test_t15_t15a_document_journal_orphans_and_unclassified_gst_movement(gst_env):
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-T15", name="T15 orphan", unit="Pack",
                                     sell_price=7700, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, as_of="2026-04-30")
        orphan_bill_id = seed_direct_posted_bill(db_path, item_id=item, invoice_no="ORPHAN-BILL-9002",
            business_date="2026-05-28", taxable=7000, cgst=350, sgst=350, gst_rate_bp=1000,
            gross=7700)
        seed_direct_journal(db_path, journal_no="JE-ORPHAN-SALE-9001", source_type="sale",
            source_ref="ORPHAN-SALE-9001", entry_date="2026-05-28",
            lines=[("1000", 700, 0), ("2100", 0, 700)])
        unclassified_id = seed_direct_journal(db_path, journal_no="JE-UNCLASS-1", source_type="manual_gst_adjustment",
            source_ref="UNCLASS-1", entry_date="2026-05-28",
            lines=[("1000", 700, 0), ("2100", 0, 700)])
        assert db_rows(db_path, "SELECT status FROM bills WHERE id=?", (orphan_bill_id,)) == [("posted",)]
        assert db_rows(db_path, "SELECT source_type,source_ref FROM journal_entries WHERE id=?", (unclassified_id,)) == [
            ("manual_gst_adjustment", "UNCLASS-1")]
        assert not db_rows(db_path, "SELECT id FROM journal_entries WHERE source_type='sale' AND source_ref=?",
                           (str(orphan_bill_id),))
        response = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
    assert response.status_code == 200, response.text
    report = response.json()
    orphan_journal_rows = [row for row in report["exceptions"]
                           if row["type"] == "orphan_journal" and row["source_ref"] == "ORPHAN-SALE-9001"]
    assert len(orphan_journal_rows) == 1
    assert set(orphan_journal_rows[0]) == {"type", "document_ref", "document_line_id", "source_type",
        "source_ref", "journal_entry_id", "account_code", "head", "difference_paise",
        "document_date", "journal_entry_date"}
    assert (orphan_journal_rows[0]["account_code"], orphan_journal_rows[0]["difference_paise"]) == ("2100", -700)
    orphan_document_diffs = {(row["account_code"], row["difference_paise"]) for row in report["exceptions"]
        if row["type"] == "orphan_document" and row["document_ref"] == "ORPHAN-BILL-9002"}
    assert orphan_document_diffs == {("2100", 350), ("2101", 350)}
    assert all(set(row) == {"type", "document_ref", "document_line_id", "source_type", "source_ref",
                            "journal_entry_id", "account_code", "head", "difference_paise",
                            "document_date", "journal_entry_date"}
               for row in report["exceptions"])
    unknown_movements = [row for row in report["unclassified_movements"]
                         if row["source_type"] == "manual_gst_adjustment" and row["source_ref"] == "UNCLASS-1"]
    assert len(unknown_movements) == 1
    assert set(unknown_movements[0]) == {"source_type", "source_ref", "journal_entry_id", "journal_entry_date",
        "account_code", "head", "debit_paise", "credit_paise", "net_paise"}
    assert (unknown_movements[0]["account_code"], unknown_movements[0]["credit_paise"]) == ("2100", 700)
    assert unknown_movements[0]["net_paise"] == -700
    assert "orphan_documents_or_journals" in report["readiness_reasons"]
    assert "unclassified_ledger_movement" in report["readiness_reasons"]
    assert set(report["readiness_reasons"]) == {
        "orphan_documents_or_journals", "unclassified_ledger_movement"
    }


def test_t16_t18_opening_setoff_correction_and_payment_rollforward(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        opening = client.post("/api/opening", json={
            "as_of": "2026-04-30", "cash": 8000, "equity_account": "3000", "lines": [],
            "gst_opening": {"status": "verified", "input_cgst": 8000, "input_sgst": 6000,
                "input_igst": 3000, "output_cgst": 12000, "output_sgst": 8000,
                "output_igst": 5000, "gst_payable": 0},
        })
        assert opening.status_code == 201, opening.text
        setoff_body = {"period_end": "2026-05-31", "cgst_credit_used": 8000,
                       "sgst_credit_used": 6000, "igst_credit_used": 3000,
                       "payable_cgst": 4000, "payable_sgst": 2000, "payable_igst": 2000}
        setoff = client.post("/api/gst/setoffs", json=setoff_body,
                             headers={"Idempotency-Key": f"gst-setoff-{uuid4()}"})
        assert setoff.status_code == 201, setoff.text
        correction_body = {key: value for key, value in setoff_body.items() if key != "period_end"}
        correction_body.update({"cgst_credit_used": 7000, "payable_cgst": 5000, "reason": "synthetic correction"})
        correction = client.post("/api/gst/setoffs/2026-05-31/corrections", json=correction_body,
                                 headers={"Idempotency-Key": f"gst-correction-{uuid4()}"})
        assert correction.status_code == 201, correction.text
        monkeypatch.setattr(c6_support, "today_ist", lambda: "2026-06-02")
        payment = client.post("/api/gst/payments", json={"amount": 3000, "mode": "bank",
            "challan_reference": "SYNTHETIC-GST-PAYMENT"},
            headers={"Idempotency-Key": f"gst-payment-{uuid4()}"})
        assert payment.status_code == 201, payment.text
        assert payment.json()["payment_date"] == "2026-06-02"
        entries = db_rows(db_path, """SELECT journal_no, source_type, source_ref, entry_date
          FROM journal_entries WHERE source_type IN ('gst_setoff','gst_setoff_reversal','gst_payment')
          ORDER BY id""")
        assert entries == [
            ("JE-GSTSO-2026-05-31", "gst_setoff", "2026-05-31", "2026-05-31"),
            ("JE-GSTSO-2026-05-31-X1", "gst_setoff_reversal", "2026-05-31#1", "2026-05-31"),
            ("JE-GSTSO-2026-05-31-R1", "gst_setoff", "2026-05-31#1", "2026-05-31"),
            (payment.json()["journal_no"], "gst_payment", payment.json()["payment_no"], "2026-06-02"),
        ]
        assert db_rows(db_path, """SELECT SUM(l.debit), SUM(l.credit) FROM journal_lines l
          JOIN journal_entries e ON e.id=l.entry_id
          WHERE e.source_type IN ('gst_setoff','gst_setoff_reversal')""") == [(75000, 75000)]
        assert db_rows(db_path, """SELECT SUM(l.debit), SUM(l.credit) FROM journal_lines l
          JOIN journal_entries e ON e.id=l.entry_id WHERE e.source_type='opening'""") == [(25000, 25000)]
        assert db_rows(db_path, """SELECT SUM(l.debit), SUM(l.credit) FROM journal_lines l
          JOIN journal_entries e ON e.id=l.entry_id WHERE e.source_type='gst_payment'""") == [(3000, 3000)]
        april = client.get(REPORT, params={"period_type": "month", "period_key": "2026-04"})
        may = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
        june = client.get(REPORT, params={"period_type": "month", "period_key": "2026-06"})
        q1 = client.get(REPORT, params={"period_type": "quarter", "period_key": "2026-27-Q1"})
    assert april.status_code == 200, april.text
    april_report, may_report, june_report, q1_report = april.json(), may.json(), june.json(), q1.json()
    april_rows = {row["account_code"]: row for row in april_report["ledger_bridge"]}
    assert april_rows["1201"]["debit_paise"] == 8000
    assert april_rows["1202"]["debit_paise"] == 6000
    assert april_rows["1203"]["debit_paise"] == 3000
    assert april_rows["2100"]["credit_paise"] == 12000
    assert april_rows["2101"]["credit_paise"] == 8000
    assert april_rows["2102"]["credit_paise"] == 5000
    assert not any(row["account_code"] == "1000" for row in april_report["unclassified_movements"])
    assert "unclassified_ledger_movement" not in april_report["readiness_reasons"]
    assert may.status_code == 200, may.text
    assert june.status_code == 200, june.text
    assert q1.status_code == 200, q1.text
    may_rows = {row["account_code"]: row for row in may_report["ledger_bridge"]}
    expected_may = {
        "2100": (24000, 12000, 0), "2101": (16000, 8000, 0), "2102": (10000, 5000, 0),
        "1201": (8000, 15000, 1000), "1202": (6000, 12000, 0),
        "1203": (3000, 6000, 0), "2200": (8000, 17000, -9000),
    }
    for code, (debit, credit, net) in expected_may.items():
        assert (may_rows[code]["debit_paise"], may_rows[code]["credit_paise"],
                may_rows[code]["closing_signed_paise"]) == (debit, credit, net)
    june_rows = {row["account_code"]: row for row in june_report["ledger_bridge"]}
    assert (june_rows["2200"]["debit_paise"], june_rows["2200"]["credit_paise"],
            june_rows["2200"]["closing_signed_paise"]) == (3000, 0, -6000)
    assert june_rows["1010"]["credit_paise"] == 3000
    q1_rows = {row["account_code"]: row for row in q1_report["ledger_bridge"]}
    assert q1_report["start_date"] == "2026-04-01" and q1_report["end_date"] == "2026-06-30"
    assert q1_rows["1201"]["closing_signed_paise"] == 1000
    assert q1_rows["2200"]["closing_signed_paise"] == -6000


def test_t16_unresolved_gst_opening_is_not_shown_as_zero(gst_env):
    client, _db_path = gst_env
    with client.acting_as(1):
        response = client.post("/api/opening", json={"as_of": "2026-04-30", "cash": 1,
            "equity_account": "3000", "lines": [], "gst_opening": {"status": "unresolved"}})
        assert response.status_code == 201, response.text
        report_response = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
    assert report_response.status_code == 200, report_response.text
    opening = report_response.json()["opening"]
    assert opening["status"] == "unresolved" and opening["unresolved"] is True
    assert "unresolved_gst_opening" in report_response.json()["readiness_reasons"]
    assert report_response.json()["readiness_reasons"] == ["unresolved_gst_opening"]


def test_t04_t12_shared_sale_return_purchase_draft_fixture(gst_env, monkeypatch):
    """Build the frozen May/June/July source fixture through APIs before checking report totals."""
    client, db_path = gst_env

    def business_day(day):
        monkeypatch.setattr(billing, "now_ist", lambda: f"{day} 12:00:00")
        monkeypatch.setattr(sales_returns, "now_ist", lambda: f"{day} 12:00:00")
        monkeypatch.setattr(purchase_returns, "now_ist", lambda: f"{day} 12:00:00")

    with client.acting_as(1):
        item_a = create_synthetic_item(client, sku="TEST-A", name="TEST-A", unit="kg",
                                       sell_price=23600, cost_price=10000, gst_rate_bp=1800, hsn="TEST-HSN-A")
        item_b = create_synthetic_item(client, sku="TEST-B", name="TEST-B", unit="kg",
                                       sell_price=21000, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        customer = client.post("/api/customers", json={"name": "Synthetic GSTIN customer",
                                                        "gstin": "SYNTHETIC-NONBLANK", "address": "3 Nonblank Road"})
        assert customer.status_code == 201, customer.text
        zeros = {"status": "verified", "input_cgst": 0, "input_sgst": 0, "input_igst": 0,
                 "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0}
        opening = client.post("/api/opening", json={
            "as_of": "2026-04-30", "cash": 8000, "equity_account": "3000",
            "lines": [{"item_id": item_a, "qty_milli": 10000, "unit_cost": 10000}],
            "gst_opening": zeros,
        })
        assert opening.status_code == 201, opening.text
        supplier = client.post("/api/suppliers", json={"name": "Synthetic supplier", "state_code": "18"})
        assert supplier.status_code == 201, supplier.text
        supplier_id = supplier.json()["id"]

        def purchase(bill_no, bill_date, item_id, qty, unit_cost, rate, supply_type, *, draft=False):
            created = client.post("/api/purchases", json={
                "supplier_id": supplier_id, "bill_no": bill_no, "bill_date": bill_date,
                "supply_type": supply_type, "payment_mode": "credit",
                "lines": [{"item_id": item_id, "qty_milli": qty, "unit_cost": unit_cost,
                           "gst_rate_bp": rate}],
            })
            assert created.status_code == 201, created.text
            doc = created.json()
            if draft:
                return doc
            reviewed = client.post(f"/api/purchases/{doc['id']}/review", json={})
            assert reviewed.status_code == 200, reviewed.text
            posted = client.post(f"/api/purchases/{doc['id']}/post", json={})
            assert posted.status_code == 200, posted.text
            return posted.json()

        p301 = purchase("P-301", "2026-05-03", item_b, 5000, 20000, 500, "intra")
        p303 = purchase("P-303", "2026-05-08", item_b, 1000, 25000, 500, "intra", draft=True)
        assert (p301["taxable"], p301["cgst"], p301["sgst"], p301["igst"]) == (100000, 2500, 2500, 0)
        assert (p303["status"], p303["cgst"], p303["sgst"]) == ("draft", 625, 625)

        business_day("2026-05-15")
        s101 = post_synthetic_sale(client, item_id=item_a, amount=118000, qty_milli=5000)
        business_day("2026-05-20")
        s102 = post_synthetic_sale(client, item_id=item_b, amount=21000)
        business_day("2026-05-25")
        sr201 = client.post("/api/returns", json={"bill_id": s101["id"], "refund_mode": "cash",
            "approved_by": 1, "lines": [{"bill_line_id": s101["lines"][0]["id"], "qty_milli": 1000}]})
        assert sr201.status_code == 201, sr201.text

        # June sales and return cases use distinct documents so void count is a strict subset.
        updated_b = client.put(f"/api/items/{item_b}", json={"sell_price": 10500})
        assert updated_b.status_code == 200, updated_b.text
        business_day("2026-06-10")
        s104 = post_synthetic_sale(client, item_id=item_b, amount=10500)
        business_day("2026-06-12")
        voided = client.post(f"/api/bills/{s104['id']}/void", json={
            "refund_mode": "cash", "approved_by": 1, "reason": "synthetic fixture void"})
        assert voided.status_code == 201, voided.text
        business_day("2026-06-15")
        s106 = post_synthetic_sale(client, item_id=item_b, amount=10500)
        business_day("2026-06-16")
        sr204 = client.post("/api/returns", json={"bill_id": s106["id"], "refund_mode": "cash",
            "approved_by": 1, "lines": [{"bill_line_id": s106["lines"][0]["id"], "qty_milli": 1000}]})
        assert sr204.status_code == 201, sr204.text

        # Finish the remaining June 30 business before the July returns, in chronological order.
        updated = client.put(f"/api/items/{item_a}", json={"sell_price": 5900})
        assert updated.status_code == 200, updated.text
        p302 = purchase("P-302", "2026-06-30", item_a, 5000, 10000, 1800, "inter")
        assert (p302["taxable"], p302["igst"]) == (50000, 9000)
        business_day("2026-06-30")
        s103 = post_synthetic_sale(client, item_id=item_a, amount=11800, qty_milli=2000,
                                   customer_id=customer.json()["id"])

        business_day("2026-07-02")
        sr202 = client.post("/api/returns", json={"bill_id": s103["id"], "refund_mode": "cash",
            "approved_by": 1, "lines": [{"bill_line_id": s103["lines"][0]["id"], "qty_milli": 1000}]})
        assert sr202.status_code == 201, sr202.text
        business_day("2026-07-03")
        sr203 = client.post("/api/returns", json={"bill_id": s102["id"], "refund_mode": "cash",
            "approved_by": 1, "lines": [{"bill_line_id": s102["lines"][0]["id"], "qty_milli": 1000}]})
        assert sr203.status_code == 201, sr203.text
        pr401 = client.post("/api/purchase-returns", json={"purchase_id": p302["id"],
            "settlement_mode": "credit_adjust", "lines": [{"purchase_line_id": p302["lines"][0]["id"], "qty_milli": 1000}]},
            headers={"Idempotency-Key": "gst-workings-pr-june-001"})
        assert pr401.status_code == 201, pr401.text

        # Validate every source document/journal pairing before the missing report route is reached.
        for source_type, source_ref, business_date in [
            ("sale", s101["id"], "2026-05-15"), ("sale", s102["id"], "2026-05-20"),
            ("sale", s104["id"], "2026-06-10"), ("sale", s106["id"], "2026-06-15"),
            ("purchase", p301["id"], "2026-05-03"),
            ("sale", s103["id"], "2026-06-30"),
            ("purchase", p302["id"], "2026-06-30"),
        ]:
            assert journal_date(db_path, source_type, source_ref) == business_date
        assert len(db_rows(db_path, "SELECT id FROM sales_returns")) == 5
        assert len(db_rows(db_path, "SELECT id FROM bill_voids")) == 1
        assert len(db_rows(db_path, "SELECT id FROM purchase_returns")) == 1
        assert db_rows(db_path, "SELECT status FROM purchases WHERE id=?", (p303["id"],)) == [("draft",)]
        assert db_rows(db_path, "SELECT return_at FROM sales_returns WHERE id=?", (sr201.json()["id"],)) == [
            ("2026-05-25 12:00:00",)]
        assert journal_date(db_path, "sales_return", sr201.json()["id"]) == "2026-05-25"
        assert journal_date(db_path, "sales_return", voided.json()["return"]["id"]) == "2026-06-12"
        assert journal_date(db_path, "sales_return", sr204.json()["id"]) == "2026-06-16"
        assert journal_date(db_path, "sales_return", sr202.json()["id"]) == "2026-07-02"
        assert journal_date(db_path, "sales_return", sr203.json()["id"]) == "2026-07-03"
        assert journal_date(db_path, "purchase_return", pr401.json()["id"]) == "2026-07-03"

        may = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
        june = client.get(REPORT, params={"period_type": "month", "period_key": "2026-06"})
        july = client.get(REPORT, params={"period_type": "month", "period_key": "2026-07"})
    assert may.status_code == 200, may.text
    may_report, june_report, july_report = may.json(), june.json(), july.json()
    assert may_report["counts"] == {
        "posted_sales": 2, "return_postings": 1, "voids": 0,
        "posted_purchases": 1, "purchase_returns": 0, "draft_purchases": 1,
    }
    assert june.status_code == 200, june.text
    assert july.status_code == 200, july.text
    assert may_report["outward"]["b2c"] == [
        {"gst_rate_bp": 500, "taxable_paise": 20000, "cgst_paise": 500, "sgst_paise": 500,
         "igst_paise": 0, "document_count": 1},
        {"gst_rate_bp": 1800, "taxable_paise": 80000, "cgst_paise": 7200, "sgst_paise": 7200,
         "igst_paise": 0, "document_count": 2},
    ]
    def grouped_outward(rows):
        result = {}
        for row in rows:
            totals = result.setdefault(row["gst_rate_bp"], [0, 0, 0, 0, 0])
            for index, field in enumerate(("taxable_paise", "cgst_paise", "sgst_paise", "igst_paise")):
                totals[index] += row[field]
            totals[4] += row["document_count"]
        return result

    for period_report in (may_report, june_report, july_report):
        outward = period_report["outward"]
        for rows in (outward["b2c"], outward["gstin_exception"], outward["all_documents"]):
            assert all(set(row) == OUTWARD_ROW_KEYS for row in rows)
        classified = grouped_outward(outward["b2c"] + outward["gstin_exception"])
        assert grouped_outward(outward["all_documents"]) == classified
        ledger_rows = {row["account_code"]: row for row in period_report["ledger_bridge"]}
        for account_code, field in (("2100", "cgst_paise"), ("2101", "sgst_paise"), ("2102", "igst_paise")):
            outward_tax = sum(row[field] for row in outward["all_documents"])
            assert outward_tax == -ledger_rows[account_code]["document_movement_paise"]
    assert may_report["opening"]["status"] == "verified"
    assert may_report["data_gaps"]["draft_purchases"] == 1
    assert may_report["data_gaps"]["document_journal_differences"] == 0
    assert may_report["ledger_bridge"]
    may_ledger = {row["account_code"]: row for row in may_report["ledger_bridge"]}
    assert (may_ledger["2100"]["debit_paise"], may_ledger["2100"]["credit_paise"]) == (1800, 9500)
    assert (may_ledger["2101"]["debit_paise"], may_ledger["2101"]["credit_paise"]) == (1800, 9500)
    assert (may_ledger["1201"]["debit_paise"], may_ledger["1202"]["debit_paise"]) == (2500, 2500)
    assert june_report["counts"] == {
        "posted_sales": 3, "return_postings": 2, "voids": 1,
        "posted_purchases": 1, "purchase_returns": 0, "draft_purchases": 0,
    }
    assert june_report["outward"]["b2c"] == [{
        "gst_rate_bp": 500, "taxable_paise": 0, "cgst_paise": 0, "sgst_paise": 0,
        "igst_paise": 0, "document_count": 4,
    }]
    assert june_report["outward"]["gstin_exception"] == [{
        "gst_rate_bp": 1800, "taxable_paise": 10000, "cgst_paise": 900,
        "sgst_paise": 900, "igst_paise": 0, "document_count": 1,
    }]
    june_ledger = {row["account_code"]: row for row in june_report["ledger_bridge"]}
    assert (june_ledger["2100"]["debit_paise"], june_ledger["2100"]["credit_paise"]) == (500, 1400)
    assert (june_ledger["2101"]["debit_paise"], june_ledger["2101"]["credit_paise"]) == (500, 1400)
    assert june_ledger["1203"]["debit_paise"] == 9000
    assert july_report["counts"] == {
        "posted_sales": 0, "return_postings": 2, "voids": 0,
        "posted_purchases": 0, "purchase_returns": 1, "draft_purchases": 0,
    }
    assert july_report["outward"]["b2c"] == [{
        "gst_rate_bp": 500, "taxable_paise": -20000, "cgst_paise": -500,
        "sgst_paise": -500, "igst_paise": 0, "document_count": 1,
    }]
    assert july_report["outward"]["gstin_exception"] == [{
        "gst_rate_bp": 1800, "taxable_paise": -5000, "cgst_paise": -450,
        "sgst_paise": -450, "igst_paise": 0, "document_count": 1,
    }]
    july_ledger = {row["account_code"]: row for row in july_report["ledger_bridge"]}
    assert (july_ledger["2100"]["debit_paise"], july_ledger["2101"]["debit_paise"]) == (950, 950)
    assert july_ledger["1203"]["credit_paise"] == 1800


@pytest.mark.parametrize("period_type,period_key", [
    ("month", "2026-13"), ("month", "2026-5"), ("month", "0000-01"),
    ("month", "9999-12"), ("quarter", "2026-27-Q5"), ("quarter", "2026-28-Q1"),
    ("quarter", "2090-91-Q1"),
    ("quarter", "2026-27-q1"), ("month", "2026-27-Q1"),
])
def test_period_validation_rejects_malformed_or_future_keys(gst_env, period_type, period_key):
    client, _db = gst_env
    with client.acting_as(1):
        response = client.get(REPORT, params={"period_type": period_type, "period_key": period_key})
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("params", [{"period_type": "month"}, {"period_key": PERIOD_KEY},
                                    {"period_type": "year", "period_key": PERIOD_KEY}])
def test_period_validation_requires_supported_complete_period_key(gst_env, params):
    client, _db = gst_env
    with client.acting_as(1):
        response = client.get(REPORT, params=params)
    assert response.status_code == 422, response.text


def test_t21_expired_inactive_anonymous_and_cashier_check_order(gst_env):
    client, db_path = gst_env
    owner_token = client.token_for(1)
    expired_key = f"auth:session:{auth.token_hash(owner_token)}"
    con = sqlite3.connect(db_path)
    try:
        con.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps({"u": 1, "c": 1, "l": 1}), expired_key))
        con.commit()
    finally:
        con.close()
    with client.raw():
        expired = client.get(REPORT, params={"period_type": "month", "period_key": "2026-13"},
                             headers={"Cookie": f"axomkart_session={owner_token}"})
    with client.anonymous():
        anonymous_future = client.get(REPORT, params={"period_type": "month", "period_key": "9999-12"})
    with client.acting_as(3):
        cashier_malformed = client.get(REPORT, params={"period_type": "month", "period_key": "2026-13"})
    con = sqlite3.connect(db_path)
    try:
        con.execute("UPDATE users SET active=0 WHERE id=4")
        con.commit()
    finally:
        con.close()
    with client.acting_as(4):
        inactive = client.get(REPORT, params=PERIOD)
    assert expired.status_code == 401, expired.text
    assert anonymous_future.status_code == 401, anonymous_future.text
    assert cashier_malformed.status_code == 403, cashier_malformed.text
    assert inactive.status_code == 401, inactive.text


def test_t23_report_get_does_not_change_database(gst_env, monkeypatch):
    client, db_path = gst_env
    token = client.token_for(1)
    session_key = f"auth:session:{auth.token_hash(token)}"
    session_data = json.loads(db_rows(db_path, "SELECT value FROM settings WHERE key=?", (session_key,))[0][0])
    monkeypatch.setattr(auth, "now", lambda: session_data["l"])
    engine = app.state.gst_workings_test_engine
    forbidden = {
        sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
        sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TRIGGER,
        sqlite3.SQLITE_CREATE_VIEW, sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_TABLE,
        sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_VIEW, sqlite3.SQLITE_ALTER_TABLE,
        sqlite3.SQLITE_REINDEX, sqlite3.SQLITE_ANALYZE, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
    }

    # This test-only get_conn engine authorizer denies DML/DDL, including temp-table writes.
    # The read path is required not to materialize temp tables; a separate release review checks
    # that production uses this same request-scoped dependency rather than opening another DB path.
    def deny_mutations(dbapi_connection, _connection_record):
        dbapi_connection.set_authorizer(
            lambda action, _arg1, _arg2, _db, _trigger:
                sqlite3.SQLITE_DENY if action in forbidden else sqlite3.SQLITE_OK
        )

    event.listen(engine, "connect", deny_mutations)
    engine.dispose()
    try:
        before_master, before_rows = database_snapshot(db_path)
        with client.acting_as(1):
            response = client.get(REPORT, params=PERIOD)
        after_master, after_rows = database_snapshot(db_path)
    finally:
        event.remove(engine, "connect", deny_mutations)
        engine.dispose()
    assert response.status_code == 200, response.text
    assert after_master == before_master
    assert after_rows == before_rows


def test_t19_ist_boundary_and_cross_period_document_journal_date_mismatch(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        boundary_item = create_synthetic_item(client, sku="TEST-T19-BOUNDARY", name="T19 boundary",
            unit="Pack", sell_price=11800, cost_price=0, gst_rate_bp=1800, hsn="TEST-HSN-A")
        mismatch_item = create_synthetic_item(client, sku="TEST-T19-MISMATCH", name="T19 mismatch",
            unit="Pack", sell_price=10500, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        post_synthetic_opening(client, boundary_item, cost_price=0, opening_cash=1,
                               extra_item_ids=[mismatch_item], as_of="2026-04-30", qty_milli=2000)

        # The billing service stores local IST strings; the boundary sides must retain their own dates.
        monkeypatch.setattr(billing, "now_ist", lambda: "2026-05-31 23:59:00")
        may_boundary_sale = post_synthetic_sale(client, item_id=boundary_item, amount=11800)
        monkeypatch.setattr(billing, "now_ist", lambda: "2026-06-01 00:01:00")
        june_boundary_sale = post_synthetic_sale(client, item_id=boundary_item, amount=11800)
        assert may_boundary_sale["bill_at"] == "2026-05-31 23:59:00"
        assert june_boundary_sale["bill_at"] == "2026-06-01 00:01:00"
        assert journal_date(db_path, "sale", may_boundary_sale["id"]) == "2026-05-31"
        assert journal_date(db_path, "sale", june_boundary_sale["id"]) == "2026-06-01"

        supplier = client.post("/api/suppliers", json={"name": "T19 mismatch supplier", "state_code": "18"})
        assert supplier.status_code == 201, supplier.text
        purchase_id, entry_id = seed_direct_posted_purchase(db_path, supplier_id=supplier.json()["id"],
            item_id=mismatch_item, bill_no="T19-DATE-MISMATCH", bill_date="2026-05-31",
            entry_date="2026-06-01")
        assert db_rows(db_path, "SELECT bill_date FROM purchases WHERE id=?", (purchase_id,)) == [("2026-05-31",)]
        assert db_rows(db_path, "SELECT entry_date,source_type,source_ref FROM journal_entries WHERE id=?",
                       (entry_id,)) == [("2026-06-01", "purchase", str(purchase_id))]
        may = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
        june = client.get(REPORT, params={"period_type": "month", "period_key": "2026-06"})
    for response in (may, june):
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["counts"]["posted_sales"] == 1
        assert report["outward"]["b2c"] == [{
            "gst_rate_bp": 1800, "taxable_paise": 10000, "cgst_paise": 900,
            "sgst_paise": 900, "igst_paise": 0, "document_count": 1,
        }]
        assert report["readiness_reasons"] == ["document_journal_differences"]
        date_exceptions = [row for row in report["exceptions"]
                           if row["type"] == "date_mismatch" and row["source_ref"] == str(purchase_id)]
        assert len(date_exceptions) == 1
        assert set(date_exceptions[0]) == {"type", "document_ref", "document_line_id", "source_type",
            "source_ref", "journal_entry_id", "account_code", "head", "difference_paise",
            "document_date", "journal_entry_date"}
        assert (date_exceptions[0]["document_date"], date_exceptions[0]["journal_entry_date"]) == (
            "2026-05-31", "2026-06-01")
        assert (date_exceptions[0]["account_code"], date_exceptions[0]["head"],
                date_exceptions[0]["difference_paise"]) == (None, None, 0)


def test_t26_dated_and_undated_drafts_have_separate_scopes(gst_env):
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku="TEST-T26", name="T26 draft", unit="Pack",
                                     sell_price=10500, cost_price=0, gst_rate_bp=500, hsn="TEST-HSN-B")
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, as_of="2026-04-30")
        supplier = client.post("/api/suppliers", json={"name": "T26 synthetic supplier", "state_code": "18"})
        assert supplier.status_code == 201, supplier.text
        draft = client.post("/api/purchases", json={
            "supplier_id": supplier.json()["id"], "bill_no": "T26-DATED", "bill_date": "2026-05-08",
            "supply_type": "intra", "payment_mode": "credit",
            "lines": [{"item_id": item, "qty_milli": 1000, "unit_cost": 10000, "gst_rate_bp": 500}],
        })
        assert draft.status_code == 201, draft.text
        dated_may = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
        con = sqlite3.connect(db_path)
        try:
            con.execute("UPDATE purchases SET bill_date='' WHERE id=?", (draft.json()["id"],))
            con.commit()
        finally:
            con.close()
        may = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
        june = client.get(REPORT, params={"period_type": "month", "period_key": "2026-06"})
    for response in (dated_may, may, june):
        assert response.status_code == 200, response.text
    dated_report = dated_may.json()
    assert dated_report["readiness_reasons"] == ["draft_purchases"]
    assert dated_report["data_gaps"]["draft_purchases"] == 1
    assert dated_report["data_gaps"]["undated_drafts"] == 0
    for response in (may, june):
        report = response.json()
        assert report["data_gaps"]["draft_purchases"] == 0
        assert report["data_gaps"]["undated_drafts"] == 1
        assert "draft_purchases" not in report["readiness_reasons"]
    assert may.json()["counts"]["draft_purchases"] == 0
    assert june.json()["counts"]["draft_purchases"] == 0


@pytest.mark.parametrize("trigger,expected_reason", [
    ("orphan_document", "orphan_documents_or_journals"),
    ("orphan_journal", "orphan_documents_or_journals"),
    ("unclassified", "unclassified_ledger_movement"),
])
def test_t25_isolated_orphan_and_unclassified_readiness_reasons(gst_env, trigger, expected_reason):
    client, db_path = gst_env
    with client.acting_as(1):
        item = create_synthetic_item(client, sku=f"TEST-T25-{trigger}", name=f"T25 {trigger}",
                                     unit="Pack", sell_price=10500, cost_price=0,
                                     gst_rate_bp=500, hsn="TEST-HSN-B")
        post_synthetic_opening(client, item, cost_price=0, opening_cash=1, as_of="2026-04-30")
        if trigger == "orphan_document":
            seed_direct_posted_bill(db_path, item_id=item, invoice_no="T25-ORPHAN-DOC",
                business_date="2026-05-20", taxable=10000, cgst=250, sgst=250, gross=10500)
        elif trigger == "orphan_journal":
            seed_direct_journal(db_path, journal_no="JE-T25-ORPHAN", source_type="sale",
                source_ref="T25-NO-DOCUMENT", entry_date="2026-05-20",
                lines=[("1000", 10500, 0), ("4000", 0, 10000), ("2100", 0, 250), ("2101", 0, 250)])
        else:
            seed_direct_journal(db_path, journal_no="JE-T25-UNCLASSIFIED", source_type="manual_gst_adjustment",
                source_ref="T25-UNCLASSIFIED", entry_date="2026-05-20",
                lines=[("1000", 500, 0), ("2100", 0, 500)])
        response = client.get(REPORT, params={"period_type": "month", "period_key": "2026-05"})
    assert response.status_code == 200, response.text
    assert response.json()["readiness_reasons"] == [expected_reason]

