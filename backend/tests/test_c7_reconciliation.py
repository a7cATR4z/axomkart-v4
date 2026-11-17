"""C7: atomic V3 migration import and the opening reconciliation report (service level, dummy data only).

Hand-computed figures (integer paise / milli-units) for the small dataset below:
  inventory  RICE 20 bags x 50000 = 1,000,000 | DAL 25.5 kg x 9000 = 229,500 | MLT 0.001 x 500 = 0.5 -> 1 (half-up)
             MILK 25 x 2400 = 60,000                                         => 1,289,501
  cash 500,000, bank 2,000,000, receivables Dr 50,000 / Cr 20,000 (advance), payables Dr 10,000 (overpaid) / Cr 300,000
  debits 3,849,501 - credits 320,000 => equity credit 3,529,501
"""
import copy
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "tools"))

import import_v3_workbook as importer  # noqa: E402
from app.services import gst, migration_import, opening, reconciliation  # noqa: E402
from app.services.errors import ServiceError  # noqa: E402
from app.services.ledger import atomic, post_journal  # noqa: E402

SCHEMA = ROOT / "schema.sql"
PACK = BACKEND / "tests" / "data" / "AxomKart_Test_Data_Pack.xlsx"


# ---------- fixtures and helpers ----------
@pytest.fixture()
def db_env(tmp_path):
    """A fresh database from the frozen schema with a real Db wrapper; yields (db, path)."""
    from app.db.engine import build_engine
    from app.services.db import Db

    path = tmp_path / "c7.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{path.as_posix()}")
    with engine.connect() as conn:
        db = Db(conn)
        db.execute("INSERT INTO users(name, role) VALUES ('Owner', 'owner')")
        db.commit()
        yield db, path
    engine.dispose()


def acct(code, debit, credit):
    return {"code": code, "debit": debit, "credit": credit}


def payload():
    return copy.deepcopy({
        "as_of": "2026-11-01", "user_id": 1, "equity_account": "3000", "cash": 500000, "bank": 2000000,
        "workbook": {"accounts": [acct("1000", 500000, 0), acct("1010", 2000000, 0), acct("1100", 1289501, 0),
                                  acct("1200", 50000, 20000), acct("2000", 10000, 300000), acct("3000", 0, 3529501)]},
        "suppliers": [{"code": "S1", "name": "Wholesale", "opening_balance": 300000},
                      {"code": "S2", "name": "Overpaid supplier", "opening_balance": -10000}],
        "customers": [{"code": "C1", "name": "Owes us", "opening_balance": 50000},
                      {"code": "C2", "name": "Advance", "opening_balance": -20000},
                      {"code": "C3", "name": "Inactive", "opening_balance": 0, "active": False}],
        "items": [
            {"sku": "RICE", "name": "Rice 10kg", "unit": "Bag", "cost_price": 50000, "sell_price": 65000,
             "barcode": "0890000000001", "supplier_code": "S1"},
            {"sku": "DAL", "name": "Dal loose", "unit": "Kg", "allow_fraction": 1, "cost_price": 9000, "sell_price": 12000},
            {"sku": "DAL-500G", "name": "Dal 500g pack", "unit": "Pack", "cost_price": 4500, "sell_price": 6000,
             "base_sku": "DAL", "base_units_milli": 500},
            {"sku": "MLT", "name": "Liquid per ml", "unit": "Ml", "allow_fraction": 1, "cost_price": 500, "sell_price": 1},
            {"sku": "MILK", "name": "Milk pouch", "unit": "Pkt", "cost_price": 2400, "sell_price": 3000, "track_expiry": 1},
            {"sku": "OLD", "name": "Discontinued", "unit": "Pc", "cost_price": 100, "sell_price": 200, "active": False},
        ],
        "stock_lines": [
            {"sku": "RICE", "qty_milli": 20000},
            {"sku": "DAL", "qty_milli": 25500},
            {"sku": "MLT", "qty_milli": 1},
            {"sku": "MILK", "qty_milli": 10000, "batch_no": "B1", "expiry_date": "2026-11-10"},
            {"sku": "MILK", "qty_milli": 15000, "batch_no": "B2", "expiry_date": "2026-12-01"},
        ],
    })


def compare_body(body, **extra):
    """The figures a workbook would send to the read-only report (derived from an import payload)."""
    out = {"equity_account": body["equity_account"], "accounts": copy.deepcopy(body["workbook"]["accounts"])}
    out.update(extra)
    return out


def set_figure(body, code, debit=None, credit=None):
    for row in body["workbook"]["accounts"]:
        if row["code"] == code:
            if debit is not None:
                row["debit"] = debit
            if credit is not None:
                row["credit"] = credit
            return
    body["workbook"]["accounts"].append(acct(code, debit or 0, credit or 0))


def snapshot(path):
    """Hash of every row of every table: proves a failed import or a report changed nothing."""
    con = sqlite3.connect(path)
    out = {}
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        rows = con.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
        out[table] = hashlib.sha256(repr(rows).encode()).hexdigest()
    con.close()
    return out


def count(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


def rejected(db, body, status=422):
    with pytest.raises(ServiceError) as exc:
        migration_import.run(db, body)
    assert exc.value.status_code == status, exc.value.detail
    return exc.value.detail


def row_of(report, code):
    return next(r for r in report["accounts"] if r["account"] == code)


# ---------- matching balances ----------
def test_import_ties_cash_bank_inventory_receivables_payables_and_equity(db_env):
    db, path = db_env
    result = migration_import.run(db, payload())
    assert result["opening"]["inventory"] == 1289501
    assert result["opening"]["gst_opening"]["status"] == "unresolved"
    assert result["opening"]["receivables"] == 30000 and result["opening"]["payables"] == 290000   # net of advances / overpayments
    assert result["opening"]["equity_credit"] == 3529501 and result["opening"]["equity_account"] == "3000"
    report = result["report"]
    assert report["ok"] is True and report["compared"] is True and report["problems"] == []
    assert report["gst_opening"]["status"] == "unresolved"
    assert report["gst_opening"]["compared"] is False
    expected = {"1000": (500000, 0), "1010": (2000000, 0), "1100": (1289501, 0), "1200": (50000, 20000),
                "2000": (10000, 300000), "1201": (None, None), "1202": (None, None), "1203": (None, None),
                "2100": (None, None), "2101": (None, None), "2102": (None, None), "2200": (None, None),
                "3000": (0, 3529501)}
    assert {r["account"]: (r["v4_debit"], r["v4_credit"]) for r in report["accounts"]} == expected
    assert all((r["ok"] and r["difference_debit"] == 0 and r["difference_credit"] == 0)
               for r in report["accounts"] if r["account"] not in reconciliation.GST_CODES)
    assert all(r["ok"] is None for r in report["accounts"] if r["account"] in reconciliation.GST_CODES)
    assert report["complete"] is False and report["gst_opening"]["compared"] is False
    assert result["counts"] == {"suppliers": 2, "customers": 3, "items": 6, "stock_lines": 5, "barcodes": 1}
    # the ledger really holds it
    assert count(path, "SELECT COUNT(*) FROM journal_entries WHERE source_type='opening'") == 1
    assert count(path, "SELECT SUM(value_change) FROM stock_movements") == 1289501
    assert count(path, "SELECT COUNT(*) FROM item_batches") == 2
    assert count(path, "SELECT COUNT(*) FROM items WHERE active=0") == 1            # OLD deactivated after the opening
    assert count(path, "SELECT COUNT(*) FROM customers WHERE active=0") == 1
    assert count(path, "SELECT COUNT(*) FROM unbalanced_entries") == 0


def test_both_party_signs_are_kept_customer_advance_and_supplier_debit(db_env):
    db, _ = db_env
    result = migration_import.run(db, payload())
    customers = {r["code"]: r for r in result["report"]["parties"]["customers"]}
    suppliers = {r["code"]: r for r in result["report"]["parties"]["suppliers"]}
    assert customers["C1"]["v4_balance"] == 50000 and customers["C2"]["v4_balance"] == -20000
    assert suppliers["S1"]["v4_balance"] == 300000 and suppliers["S2"]["v4_balance"] == -10000
    assert all(r["ok"] for r in list(customers.values()) + list(suppliers.values()))
    assert db.one("SELECT balance FROM customer_balance WHERE customer_id = 2")["balance"] == -20000
    assert db.one("SELECT balance FROM supplier_balance WHERE supplier_id = 2")["balance"] == -10000


def test_suspense_account_selected_explicitly_is_reported_against_the_sheet(db_env):
    db, path = db_env
    body = payload()
    body["equity_account"] = "9990"
    body["workbook"]["accounts"] = [a for a in body["workbook"]["accounts"] if a["code"] != "3000"] + [acct("9990", 0, 3529501)]
    result = migration_import.run(db, body)
    assert result["opening"]["equity_account"] == "9990" and result["report"]["ok"] is True
    assert row_of(result["report"], "9990")["v4_credit"] == 3529501
    assert count(path, "SELECT COUNT(*) FROM journal_lines l JOIN accounts a ON a.id=l.account_id WHERE a.code='3000'") == 0


def test_debit_equity_when_liabilities_exceed_assets(db_env):
    db, _ = db_env
    body = payload()
    body.update({"cash": 0, "bank": 0, "items": [], "stock_lines": [], "customers": [],
                 "suppliers": [{"code": "S1", "name": "Big payable", "opening_balance": 100000}],
                 "workbook": {"accounts": [acct("2000", 0, 100000), acct("3000", 100000, 0)]}})
    result = migration_import.run(db, body)
    assert result["opening"]["equity_credit"] == -100000                        # negative = debit equity
    assert (row_of(result["report"], "3000")["v4_debit"], row_of(result["report"], "3000")["v4_credit"]) == (100000, 0)
    assert result["report"]["ok"] is True


# ---------- mismatches: every supported category, nothing written ----------
MISMATCHES = [("1000", "debit"), ("1010", "debit"), ("1100", "debit"), ("1200", "debit"), ("1200", "credit"),
              ("2000", "debit"), ("2000", "credit"), ("3000", "credit"), ("3000", "debit")]


@pytest.mark.parametrize(("code", "side"), MISMATCHES)
def test_a_one_paisa_mismatch_blocks_the_import_before_any_write(db_env, code, side):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    row = next(r for r in body["workbook"]["accounts"] if r["code"] == code)
    row[side] += 1
    detail = rejected(db, body)
    assert any(code in p and "correct" in p.lower() for p in detail["problems"])
    bad = row_of(detail["report"], code)
    assert bad["ok"] is False and bad["difference_" + side] == -1               # V4 would post 1 paisa less than the workbook
    assert detail["report"]["ok"] is False
    assert snapshot(path) == before
    assert db.one("SELECT COUNT(*) AS n FROM items")["n"] == 0 and opening.status(db)["can_post"] is True


def test_workbook_credit_on_cash_is_a_mismatch_not_ignored(db_env):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    set_figure(body, "1000", credit=50)
    detail = rejected(db, body)
    assert row_of(detail["report"], "1000")["ok"] is False
    assert snapshot(path) == before


def test_account_on_the_sheet_that_v4_opening_does_not_post_is_a_mismatch(db_env):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    body["workbook"]["accounts"].append(acct("8888", 5000, 0))                 # unsupported ledger account
    detail = rejected(db, body)
    assert any("8888" in p for p in detail["problems"])
    assert snapshot(path) == before


def test_v3_import_posts_explicit_gst_opening_heads_and_reconciles(db_env):
    db, path = db_env
    body = payload()
    gst_rows = [acct("1201", 5000, 0), acct("1202", 0, 0), acct("1203", 1000, 0),
                acct("2100", 0, 2500), acct("2101", 0, 1500), acct("2102", 0, 0), acct("2200", 0, 3000)]
    body["workbook"]["accounts"].extend(gst_rows)
    body["workbook"]["accounts"] = [
        acct(row["code"], row["debit"], row["credit"] - 1000 if row["code"] == "3000" else row["credit"])
        for row in body["workbook"]["accounts"]
    ]
    result = migration_import.run(db, body)
    assert result["opening"]["gst_opening"]["status"] == "verified"
    assert result["report"]["ok"] is True
    gst_accounts = {"1201", "1202", "1203", "2100", "2101", "2102", "2200"}
    posted_gst = {row["account"]: (row["debit"], row["credit"]) for row in opening.status(db)["lines"] if row["account"] in gst_accounts}
    assert posted_gst == {
        "1201": (5000, 0), "1203": (1000, 0), "2100": (0, 2500),
        "2101": (0, 1500), "2200": (0, 3000),
    }
    # Journal lines cannot be zero-value rows, so verified zero GST heads are omitted.
    assert "1202" not in posted_gst and "2102" not in posted_gst
    assert count(path, "SELECT COUNT(*) FROM journal_entries WHERE source_type='opening'") == 1
    assert count(path, "SELECT COUNT(*) FROM unbalanced_entries") == 0


def test_nonzero_gst_import_requires_a_complete_explicit_gst_position(db_env):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    body["workbook"]["accounts"].append(acct("1201", 5000, 0))
    detail = rejected(db, body)
    assert any("GST" in problem and "complete" in problem.lower() for problem in detail["problems"])
    assert snapshot(path) == before


@pytest.mark.parametrize(("code", "debit", "credit"), [
    ("1201", 0, 25), ("1201", 25, 25), ("2100", 25, 0), ("2200", 25, 0),
])
def test_gst_import_wrong_sides_are_refused_without_writes(db_env, code, debit, credit):
    db, path = db_env
    body = payload()
    rows = {"1201": (0, 0), "1202": (0, 0), "1203": (0, 0),
            "2100": (0, 0), "2101": (0, 0), "2102": (0, 0), "2200": (0, 0)}
    rows[code] = (debit, credit)
    body["workbook"]["accounts"].extend(acct(c, *amounts) for c, amounts in rows.items())
    before = snapshot(path)
    detail = rejected(db, body)
    assert detail["problems"]
    assert snapshot(path) == before


def test_complete_explicit_zero_gst_schedule_is_verified(db_env):
    db, _path = db_env
    body = payload()
    body["workbook"]["accounts"].extend(acct(code, 0, 0) for code in
                                         ("1201", "1202", "1203", "2100", "2101", "2102", "2200"))
    result = migration_import.run(db, body)
    assert result["opening"]["gst_opening"] == {
        "status": "verified", "balances": {
            "input_cgst": 0, "input_sgst": 0, "input_igst": 0,
            "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0,
        },
    }
    report = reconciliation.opening_report(db)
    assert report["gst_opening"]["status"] == "verified" and report["complete"] is True
    gst_rows = {row["account"]: row for row in report["accounts"] if row["account"] in reconciliation.GST_CODES}
    assert len(gst_rows) == 7
    assert all((row["v4_debit"], row["v4_credit"]) == (0, 0) for row in gst_rows.values())
    without_workbook_schedule = reconciliation.opening_report(db, compare_body(payload()))
    assert without_workbook_schedule["ok"] is True
    assert without_workbook_schedule["gst_opening"]["status"] == "verified"


def test_unresolved_gst_opening_is_not_reported_as_zero_or_all_figures_tied(db_env):
    db, _path = db_env
    migration_import.run(db, payload())
    report = reconciliation.opening_report(db, compare_body(payload()))
    assert report["gst_opening"]["status"] == "unresolved"
    assert report["gst_opening"]["compared"] is False
    gst_rows = {row["account"]: row for row in report["accounts"] if row["account"] in
                {"1201", "1202", "1203", "2100", "2101", "2102", "2200"}}
    assert len(gst_rows) == 7
    assert all(row["ok"] is None and row["v4_debit"] is None and row["v4_credit"] is None for row in gst_rows.values())
    lines = importer.format_report(report)
    assert any("GST opening position: UNRESOLVED" in line for line in lines)
    assert any("not compared" in line for line in lines if "GST opening position" in line)
    assert any("figures tie" in line and "not all" in line.lower() for line in lines)
    assert importer.reconciliation_exit_code(report) == 4
    assert importer.reconciliation_exit_code({"ok": True, "complete": True}) == 0
    assert importer.reconciliation_exit_code({"ok": False, "complete": False}) == 3
    no_workbook = reconciliation.opening_report(db)
    assert no_workbook["gst_opening"]["status"] == "unresolved"
    assert no_workbook["complete"] is False


def test_c6_setoff_correction_is_blocked_for_unresolved_opening(db_env):
    db, path = db_env
    migration_import.run(db, payload())
    before = snapshot(path)
    figures = {
        "user_id": 1, "reason": "Test correction", "igst_credit_used": 0,
        "cgst_credit_used": 0, "sgst_credit_used": 0,
        "payable_igst": 0, "payable_cgst": 0, "payable_sgst": 0,
    }
    with pytest.raises(ServiceError, match="opening GST position") as exc:
        gst.correct_setoff(db, "2026-10-31", figures, "unresolved-opening-correction")
    assert exc.value.status_code == 409
    assert snapshot(path) == before


def test_figure_on_the_other_equity_account_is_a_mismatch(db_env):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    body["workbook"]["accounts"].append(acct("9990", 0, 1))
    detail = rejected(db, body)
    assert any("9990" in p for p in detail["problems"])
    assert snapshot(path) == before


def test_missing_equity_row_is_reported_not_guessed(db_env):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    body["workbook"]["accounts"] = [a for a in body["workbook"]["accounts"] if a["code"] != "3000"]
    detail = rejected(db, body)
    row = row_of(detail["report"], "3000")
    assert row["workbook_debit"] == 0 and row["workbook_credit"] == 0 and row["v4_credit"] == 3529501 and row["ok"] is False
    assert snapshot(path) == before


def test_duplicate_account_rows_in_the_workbook_figures_are_refused(db_env):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    body["workbook"]["accounts"].append(acct("1000", 1, 0))
    detail = rejected(db, body)
    assert any("1000" in p and "twice" in p for p in detail["problems"])
    assert snapshot(path) == before


# ---------- malformed or inconsistent import data ----------
def _dup_supplier(b): b["suppliers"].append(dict(b["suppliers"][0]))
def _dup_customer(b): b["customers"].append(dict(b["customers"][0]))
def _dup_sku(b): b["items"].append(dict(b["items"][0], barcode=None))
def _dup_barcode(b): b["items"][1]["barcode"] = b["items"][0]["barcode"]
def _unknown_supplier(b): b["items"][0]["supplier_code"] = "NOPE"
def _unknown_base(b): b["items"][2]["base_sku"] = "NOPE"
def _pack_of_pack(b): b["items"].append({"sku": "P2", "name": "x", "unit": "Pack", "cost_price": 1, "sell_price": 1, "base_sku": "DAL-500G", "base_units_milli": 1000})
def _pack_with_stock(b): b["stock_lines"].append({"sku": "DAL-500G", "qty_milli": 1000})
def _stock_unknown_sku(b): b["stock_lines"].append({"sku": "NOPE", "qty_milli": 1000})
def _fraction_on_whole_unit(b): b["stock_lines"][0]["qty_milli"] = 20500
def _duplicate_batch(b): b["stock_lines"][4]["batch_no"] = "B1"
def _pack_without_size(b): b["items"][2]["base_units_milli"] = None
def _active_pack_inactive_base(b): b["items"][1]["active"] = False
def _nothing_to_post(b):
    b.update({"cash": 0, "bank": 0, "items": [], "stock_lines": [], "customers": [], "suppliers": [], "workbook": {"accounts": []}})


INVALID = [
    (_dup_supplier, "Duplicate supplier code"), (_dup_customer, "Duplicate customer code"), (_dup_sku, "Duplicate SKU"),
    (_dup_barcode, "Duplicate barcode"), (_unknown_supplier, "NOPE"), (_unknown_base, "NOPE"),
    (_pack_of_pack, "pack"), (_pack_with_stock, "pack"), (_stock_unknown_sku, "NOPE"),
    (_fraction_on_whole_unit, "fraction"), (_duplicate_batch, "batch"), (_pack_without_size, "pack"),
    (_active_pack_inactive_base, "inactive"), (_nothing_to_post, "Nothing to post"),
]


@pytest.mark.parametrize(("mutate", "needle"), INVALID)
def test_inconsistent_data_is_refused_before_any_write(db_env, mutate, needle):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    mutate(body)
    detail = rejected(db, body)
    assert any(needle.lower() in p.lower() for p in detail["problems"]), detail["problems"]
    assert snapshot(path) == before


# ---------- target database preflight ----------
def test_existing_master_data_blocks_the_import(db_env):
    db, path = db_env
    db.execute("INSERT INTO customers(code, name) VALUES ('OLD', 'Existing')")
    db.commit()
    before = snapshot(path)
    rejected(db, payload(), status=409)
    assert snapshot(path) == before


def test_existing_journal_blocks_the_import(db_env):
    db, path = db_env
    with atomic(db):
        post_journal(db, journal_no="JE-X", entry_date="2026-10-01", source_type="manual", source_ref="1", memo="t", posted_by=1,
                     lines=[("1000", 100, 0, None, None), ("3000", 0, 100, None, None)])
    before = snapshot(path)
    rejected(db, payload(), status=409)
    assert snapshot(path) == before


def test_second_import_is_refused_and_changes_nothing(db_env):
    db, path = db_env
    migration_import.run(db, payload())
    before = snapshot(path)
    rejected(db, payload(), status=409)
    assert snapshot(path) == before


@pytest.mark.parametrize(("user_id", "deactivate"), [(99, False), (1, True)])
def test_unknown_or_inactive_posting_user_is_refused(db_env, user_id, deactivate):
    db, path = db_env
    if deactivate:
        db.execute("UPDATE users SET active = 0 WHERE id = 1")
        db.commit()
    before = snapshot(path)
    body = payload()
    body["user_id"] = user_id
    rejected(db, body, status=400)
    assert snapshot(path) == before


# ---------- rounding and quantity conversion boundaries ----------
ROUNDING = [(500, 1, 1), (499, 1, 0), (500, 3, 2), (500, 2, 1), (1, 999, 1), (1, 499, 0), (1, 500, 1), (12345, 1, 12),
            (99999, 7, 700), (50000, 20000, 1000000), (9000, 25500, 229500)]


@pytest.mark.parametrize(("cost", "qty", "value"), ROUNDING)
def test_stock_value_rounds_half_up_to_the_paisa_per_line(db_env, cost, qty, value):
    db, _ = db_env
    body = payload()
    body.update({
        "cash": 100, "bank": 0, "suppliers": [], "customers": [],
        "items": [{"sku": "X", "name": "x", "unit": "Ml", "allow_fraction": 1, "cost_price": cost, "sell_price": 1}],
        "stock_lines": [{"sku": "X", "qty_milli": qty}],
        "workbook": {"accounts": [acct("1000", 100, 0), acct("1100", value, 0), acct("3000", 0, 100 + value)]},
    })
    result = migration_import.run(db, body)
    assert result["opening"]["inventory"] == value and result["report"]["ok"] is True
    assert db.one("SELECT value_paise, qty_milli FROM stock_valuation")["value_paise"] == value
    assert db.one("SELECT value_paise, qty_milli FROM stock_valuation")["qty_milli"] == qty


def test_workbook_figure_that_ignores_rounding_is_reported_as_a_difference(db_env):
    db, path = db_env
    before = snapshot(path)
    body = payload()
    body.update({"cash": 100, "bank": 0, "suppliers": [], "customers": [],
                 "items": [{"sku": "X", "name": "x", "unit": "Ml", "allow_fraction": 1, "cost_price": 500, "sell_price": 1}],
                 "stock_lines": [{"sku": "X", "qty_milli": 1}],
                 "workbook": {"accounts": [acct("1000", 100, 0), acct("1100", 0, 0), acct("3000", 0, 100)]}})   # 0.5 paisa dropped
    detail = rejected(db, body)
    assert row_of(detail["report"], "1100")["difference_debit"] == 1
    assert snapshot(path) == before


# ---------- all-or-nothing ----------
def test_failure_while_posting_rolls_back_masters_stock_and_journal(db_env, monkeypatch):
    db, path = db_env
    before = snapshot(path)

    def boom(_db, _body):
        raise RuntimeError("simulated crash while posting")

    monkeypatch.setattr(opening, "_post_locked", boom)
    with pytest.raises(RuntimeError):
        migration_import.run(db, payload())
    assert snapshot(path) == before


def test_untied_ledger_after_posting_rolls_everything_back(db_env, monkeypatch):
    db, path = db_env
    before = snapshot(path)
    monkeypatch.setattr(reconciliation, "opening_report", lambda _db, workbook=None: {"ok": False, "problems": ["forced"]})
    with pytest.raises(ServiceError) as exc:
        migration_import.run(db, payload())
    assert exc.value.status_code == 500 and "rolled back" in str(exc.value.detail).lower()
    assert snapshot(path) == before


def test_database_error_mid_post_rolls_back_and_the_retry_needs_no_reset(db_env):
    db, path = db_env
    before = snapshot(path)
    con = sqlite3.connect(path)
    con.execute("CREATE TRIGGER sabotage BEFORE INSERT ON journal_lines BEGIN SELECT RAISE(ABORT, 'sabotage'); END")
    con.commit()
    con.close()
    detail = rejected(db, payload(), status=400)
    assert "sabotage" in str(detail)
    assert snapshot(path) == before                                            # no suppliers, items, movements or journal left behind
    assert opening.status(db)["posted"] is False and opening.status(db)["can_post"] is True
    con = sqlite3.connect(path)
    con.execute("DROP TRIGGER sabotage")
    con.commit()
    con.close()
    assert migration_import.run(db, payload())["report"]["ok"] is True          # normal retry on the same database


# ---------- the report ----------
def test_report_before_the_opening_entry_exists(db_env):
    db, _ = db_env
    report = reconciliation.opening_report(db)
    assert report["opening"]["posted"] is False and report["ok"] is False
    assert any("not been posted" in p for p in report["problems"])


def test_report_without_workbook_figures_checks_the_ledger_and_says_nothing_was_compared(db_env):
    db, _ = db_env
    migration_import.run(db, payload())
    report = reconciliation.opening_report(db)
    assert report["compared"] is False and report["ok"] is True
    assert report["complete"] is False and report["gst_opening"]["status"] == "unresolved"
    assert all(r["workbook_debit"] is None and r["ok"] is None for r in report["accounts"])
    assert report["integrity"]["inventory"]["ok"] is True
    assert report["integrity"]["receivables"]["ok"] is True and report["integrity"]["payables"]["ok"] is True
    assert report["integrity"]["opening_entry"]["ok"] is True and report["integrity"]["unbalanced_entries"] == []


def test_report_matches_workbook_figures_after_the_fact(db_env):
    db, _ = db_env
    body = payload()
    migration_import.run(db, body)
    report = reconciliation.opening_report(db, compare_body(body))
    assert report["compared"] is True and report["ok"] is True


@pytest.mark.parametrize(("code", "side"), MISMATCHES)
def test_report_shows_exactly_which_category_differs(db_env, code, side):
    db, _ = db_env
    body = payload()
    migration_import.run(db, body)
    figures = compare_body(body)
    next(r for r in figures["accounts"] if r["code"] == code)[side] += 7
    report = reconciliation.opening_report(db, figures)
    assert report["ok"] is False
    bad = [r["account"] for r in report["accounts"] if r["ok"] is False]
    assert bad == [code] and row_of(report, code)["difference_" + side] == -7
    assert "adjust" in row_of(report, code)["explain"].lower()                  # says what to correct, and that V4 will not force a tie


def test_current_ledger_balances_are_information_only_and_never_compared_to_opening(db_env):
    db, _ = db_env
    body = payload()
    migration_import.run(db, body)
    with atomic(db):                                                           # trading after the opening: Rs 1,000 cash banked
        post_journal(db, journal_no="JE-BD-1", entry_date="2026-11-12", source_type="bank_deposit", source_ref="1",
                     memo="t", posted_by=1, lines=[("1010", 100000, 0, None, None), ("1000", 0, 100000, None, None)])
    report = reconciliation.opening_report(db, compare_body(body))
    assert report["ok"] is True                                                # opening figures still tie to the opening entry
    assert row_of(report, "1000")["v4_debit"] == 500000
    current = {r["account"]: r for r in report["current_position"]["accounts"]}
    assert current["1000"]["net"] == 400000 and current["1010"]["net"] == 2100000
    assert "information" in report["current_position"]["note"].lower()


def test_party_and_item_lists_are_compared_one_by_one(db_env):
    db, _ = db_env
    body = payload()
    migration_import.run(db, body)
    figures = compare_body(
        body,
        customers=[{"code": "C1", "balance": 50000}, {"code": "C2", "balance": -20000}],
        suppliers=[{"code": "S1", "balance": 300000}, {"code": "S2", "balance": -10000}],
        items=[{"sku": "RICE", "qty_milli": 20000, "value": 1000000}, {"sku": "DAL", "qty_milli": 25500, "value": 229500},
               {"sku": "MLT", "qty_milli": 1, "value": 1}, {"sku": "MILK", "qty_milli": 25000, "value": 60000}])
    assert reconciliation.opening_report(db, figures)["ok"] is True
    bad = copy.deepcopy(figures)
    bad["customers"][0]["balance"] = 50001                                      # one wrong customer
    bad["suppliers"].append({"code": "S9", "balance": 5})                       # a supplier V4 does not have
    bad["items"][1]["qty_milli"] = 25501                                        # a quantity off by one milli-unit
    bad["items"].pop()                                                          # MILK missing from the workbook list
    report = reconciliation.opening_report(db, bad)
    assert report["ok"] is False
    assert [r["code"] for r in report["parties"]["customers"] if not r["ok"]] == ["C1"]
    assert [r["code"] for r in report["parties"]["suppliers"] if not r["ok"]] == ["S9"]
    assert sorted(r["sku"] for r in report["items"] if not r["ok"]) == ["DAL", "MILK"]


def test_direct_sql_tampering_with_party_balances_or_stock_is_caught(db_env):
    db, path = db_env
    migration_import.run(db, payload())
    con = sqlite3.connect(path)
    con.execute("UPDATE customers SET opening_balance = opening_balance + 100 WHERE code = 'C1'")
    con.execute("UPDATE suppliers SET opening_balance = opening_balance + 100 WHERE code = 'S1'")
    con.execute("INSERT INTO stock_movements(item_id, moved_at, qty_change_milli, value_change, reason) "
                "VALUES (1, '2026-11-02 00:00:00', 1000, 5000, 'purchase')")
    con.commit()
    con.close()
    report = reconciliation.opening_report(db)
    assert report["ok"] is False
    assert report["integrity"]["opening_entry"]["ok"] is False
    assert report["integrity"]["receivables"]["ok"] is False and report["integrity"]["payables"]["ok"] is False
    assert report["integrity"]["inventory"]["ok"] is False and report["integrity"]["inventory"]["difference"] == -5000
    assert len(report["problems"]) >= 4


def test_the_report_is_read_only_even_when_it_finds_differences(db_env):
    db, path = db_env
    body = payload()
    migration_import.run(db, body)
    before = snapshot(path)
    reconciliation.opening_report(db)
    figures = compare_body(body)
    figures["accounts"][0]["debit"] += 1
    assert reconciliation.opening_report(db, figures)["ok"] is False
    db.commit()
    assert snapshot(path) == before


# ---------- the real dummy workbook, end to end through the importer's payload builder ----------
def test_dummy_workbook_imports_and_ties_to_the_v3_opening_sheet(db_env):
    import import_v3_workbook as importer

    db, path = db_env
    parsed = importer.read_workbook(str(PACK))
    assert parsed.errors == []
    result = migration_import.run(db, importer.build_payload(parsed, "2026-11-01", "3000", user_id=1))
    assert result["report"]["ok"] is True
    opening_result = result["opening"]
    assert (opening_result["inventory"], opening_result["receivables"], opening_result["payables"]) == (6237400, 170000, 300000)
    assert opening_result["equity_credit"] == 8607400
    assert result["counts"]["items"] == 40 and result["counts"]["customers"] == 11 and result["counts"]["suppliers"] == 5
    assert count(path, "SELECT SUM(balance) FROM customer_balance") == 170000
    assert count(path, "SELECT SUM(balance) FROM supplier_balance") == 300000
    assert json.dumps(result)                                                   # plain JSON types only
