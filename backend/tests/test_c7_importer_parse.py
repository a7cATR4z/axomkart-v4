"""C7: strict workbook parsing for the V3 import (dummy workbook only; no server needed)."""
import json
import sys
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(ROOT / "tools"))

import import_v3_workbook as importer  # noqa: E402

PACK = BACKEND / "tests" / "data" / "AxomKart_Test_Data_Pack.xlsx"


def parse(tmp_path, edit=None, equity="3000"):
    wb = openpyxl.load_workbook(PACK)
    if edit:
        edit(wb)
    path = tmp_path / "w.xlsx"
    wb.save(path)
    return importer.read_workbook(str(path), equity_account=equity)


def set_cell(wb, sheet, row, header, value):
    ws = wb[sheet]
    ws.cell(row, [c.value for c in ws[1]].index(header) + 1).value = value


def sheet_row(wb, code):
    ws = wb["Opening_Balances"]
    return next(r for r in range(2, ws.max_row + 1) if str(ws.cell(r, 1).value) == code)


def has(parsed_list, *needles):
    return any(all(n.lower() in line.lower() for n in needles) for line in parsed_list)


# ---------- the pack itself ----------
def test_pack_parses_clean_and_every_opening_figure_is_checked(tmp_path):
    parsed = parse(tmp_path)
    assert parsed.errors == []
    assert parsed.sheet_accounts == {"1000": (500000, 0), "1010": (2000000, 0), "1100": (6237400, 0),
                                     "1200": (170000, 0), "2000": (0, 300000), "3000": (0, 8607400)}
    assert len(parsed.checks) == 3 and all(c.endswith("OK") for c in parsed.checks)             # unchanged Module 4 contract
    assert len(parsed.extra_checks) == 3 and all(c.endswith("OK") for c in parsed.extra_checks)   # cash, bank, equity


def test_equity_account_is_the_explicit_choice_not_read_from_the_workbook(tmp_path):
    parsed = parse(tmp_path, equity="9990")
    assert has(parsed.errors, "9990") and has(parsed.errors, "3000")
    assert parsed.equity_account == "9990"


def test_payload_is_plain_json_integers_only(tmp_path):
    parsed = parse(tmp_path)
    body = importer.build_payload(parsed, "2026-11-01", "3000")
    assert json.loads(json.dumps(body)) == body

    def walk(value):
        assert not isinstance(value, (float, Decimal)), value
        if isinstance(value, dict):
            [walk(v) for v in value.values()]
        elif isinstance(value, list):
            [walk(v) for v in value]
    walk(body)
    assert (len(body["suppliers"]), len(body["customers"]), len(body["items"]), len(body["stock_lines"])) == (5, 11, 40, 38)
    assert body["cash"] == 500000 and body["bank"] == 2000000 and body["equity_account"] == "3000"
    assert {a["code"] for a in body["workbook"]["accounts"]} == {"1000", "1010", "1100", "1200", "2000", "3000"}
    assert next(i for i in body["items"] if i["sku"] == "EGG-H15")["base_sku"] == "EGG-PC"
    assert any(i["active"] is False for i in body["items"]) and any(c["active"] is False for c in body["customers"])


# ---------- malformed cells: a row reference, never a traceback ----------
CELLS = [
    ("Product_Master", 2, "Purchase Price", "abc", "not a number"),
    ("Product_Master", 2, "Purchase Price", "1,200", "not a number"),
    ("Product_Master", 2, "Selling Price", "NaN", "not a number"),
    ("Product_Master", 2, "Selling Price", "Infinity", "not a number"),
    ("Product_Master", 2, "Purchase Price", -1, "negative"),
    ("Product_Master", 2, "Selling Price", -0.01, "negative"),
    ("Product_Master", 2, "Opening Stock", -5, "negative"),
    ("Product_Master", 2, "Reorder Level", -1, "negative"),
    ("Product_Master", 2, "GST %", 101, "0 and 100"),
    ("Product_Master", 2, "GST %", -5, "0 and 100"),
    ("Product_Master", 2, "GST %", 5.005, "more than 2 decimals"),
    ("Product_Master", 2, "Opening Stock", 20.0005, "more than 3 decimals"),
    ("Product_Master", 2, "Opening Stock", 20.5, "whole units"),               # RICE001 is a Bag: fractions not allowed
    ("Customers", 2, "Opening Balance", "x", "not a number"),
    ("Suppliers", 2, "Opening Balance", "1e999999", "not a number"),
]


@pytest.mark.parametrize(("sheet", "row", "header", "value", "needle"), CELLS)
def test_bad_cell_is_an_error_with_its_row_and_nothing_crashes(tmp_path, sheet, row, header, value, needle):
    parsed = parse(tmp_path, lambda wb: set_cell(wb, sheet, row, header, value))
    assert has(parsed.errors, sheet, f"row {row}", needle), parsed.errors


def test_bad_opening_balance_cells_are_errors(tmp_path):
    for value, needle in (("abc", "not a number"), (-100, "negative")):
        parsed = parse(tmp_path, lambda wb, v=value: set_cell(wb, "Opening_Balances", sheet_row(wb, "1000"), "Opening Debit", v))
        assert has(parsed.errors, "Opening_Balances", needle), parsed.errors


def test_negative_cash_is_never_parsed_into_the_import(tmp_path):
    parsed = parse(tmp_path, lambda wb: set_cell(wb, "Opening_Balances", sheet_row(wb, "1000"), "Opening Debit", -100))
    assert parsed.errors and parsed.cash >= 0


# ---------- Opening_Balances sheet rules ----------
def test_duplicate_account_row_is_an_error_not_last_one_wins(tmp_path):
    parsed = parse(tmp_path, lambda wb: wb["Opening_Balances"].append(["1000", "Cash", 7777, 0, "dup"]))
    assert has(parsed.errors, "1000", "twice")


def test_credit_on_cash_or_bank_is_an_error(tmp_path):
    parsed = parse(tmp_path, lambda wb: set_cell(wb, "Opening_Balances", sheet_row(wb, "1010"), "Opening Credit", 50))
    assert has(parsed.errors, "1010", "credit")


def test_unsupported_account_with_a_balance_is_an_error(tmp_path):
    parsed = parse(tmp_path, lambda wb: wb["Opening_Balances"].append(["8888", "Unknown account", 50, 0, "x"]))
    assert has(parsed.errors, "8888")


def test_unsupported_account_with_zero_balance_is_ignored(tmp_path):
    parsed = parse(tmp_path, lambda wb: wb["Opening_Balances"].append(["1201", "Input CGST", 0, 0, "x"]))
    assert parsed.errors == []


@pytest.mark.parametrize(("code", "side", "value", "label"), [
    ("1100", "Opening Debit", 62000, "Inventory"), ("1200", "Opening Debit", 1699, "Customer Receivables"),
    ("2000", "Opening Credit", 2999, "Supplier Payables"), ("3000", "Opening Credit", 86073, "3000")])
def test_a_sheet_figure_that_differs_from_the_other_sheets_blocks_with_an_error(tmp_path, code, side, value, label):
    parsed = parse(tmp_path, lambda wb: set_cell(wb, "Opening_Balances", sheet_row(wb, code), side, value))
    assert has(parsed.errors, label, "correct"), parsed.errors
    assert not has(parsed.warnings, "other sheets are used")                    # no more warn-and-continue


def test_missing_opening_balances_sheet_is_an_error(tmp_path):
    parsed = parse(tmp_path, lambda wb: wb.remove(wb["Opening_Balances"]))
    assert has(parsed.errors, "Opening_Balances")


def test_missing_required_column_is_an_error(tmp_path):
    parsed = parse(tmp_path, lambda wb: set_cell(wb, "Opening_Balances", 1, "Opening Credit", "Wrong"))
    assert has(parsed.errors, "Opening Credit")


# ---------- Expiry_Tracking ----------
def test_batch_for_an_unknown_sku_is_an_error(tmp_path):
    parsed = parse(tmp_path, lambda wb: wb["Expiry_Tracking"].append(["x", "NOSUCH", "p", "B1", "2026-12-01", 3, "SUP004"]))
    assert has(parsed.errors, "NOSUCH")


def test_duplicate_batch_row_is_an_error(tmp_path):
    parsed = parse(tmp_path, lambda wb: wb["Expiry_Tracking"].append([c.value for c in wb["Expiry_Tracking"][2]]))
    assert has(parsed.errors, "duplicate", "batch")


@pytest.mark.parametrize(("header", "value", "needle"), [
    ("Expiry Date", "not a date", "date"), ("Expiry Date", None, "expiry date"), ("Batch/Lot", None, "batch"),
    ("Qty", 0, "positive"), ("Qty", -3, "negative")])
def test_bad_batch_fields_are_errors(tmp_path, header, value, needle):
    parsed = parse(tmp_path, lambda wb: set_cell(wb, "Expiry_Tracking", 2, header, value))
    assert has(parsed.errors, "Expiry_Tracking", "row 2", needle), parsed.errors


def test_batches_that_do_not_add_up_stay_a_warning_for_the_stock_quantity(tmp_path):
    parsed = parse(tmp_path)
    assert has(parsed.warnings, "BISC001", "without batches")                    # dummy pack: batches 80 vs opening stock 50


# ---------- rows hidden behind a blank row ----------
def test_data_after_a_blank_row_is_an_error_not_silently_dropped(tmp_path):
    parsed = parse(tmp_path, lambda wb: wb["Customers"].insert_rows(3))
    assert has(parsed.errors, "Customers", "blank row")


# ---------- rounding and conversion boundaries ----------
@pytest.mark.parametrize(("cell", "paise", "warned"), [
    (500, 50000, False), ("0.01", 1, False), (0.005, 1, True), ("0.004", 0, True), ("0.1", 10, False),
    (0.30000000000000004, 30, True), ("999999.99", 99999999, False)])
def test_prices_convert_to_integer_paise_half_up(cell, paise, warned):
    parsed = importer.Parsed()
    assert importer.to_paise(cell, "t", parsed) == paise
    assert bool(parsed.warnings) is warned and parsed.errors == []


@pytest.mark.parametrize(("cell", "milli", "error"), [
    ("0.001", 1, False), (1, 1000, False), (999999.999, 999999999, False), ("0.0005", 0, True), (20.0005, 0, True)])
def test_quantities_convert_to_integer_milli_units_or_fail(cell, milli, error):
    parsed = importer.Parsed()
    assert importer.to_milli(cell, "t", parsed) == milli
    assert bool(parsed.errors) is error


def test_half_paisa_price_is_a_warning_and_the_sheet_must_then_carry_the_rounded_figures(tmp_path):
    def edit(wb):
        set_cell(wb, "Product_Master", 2, "Purchase Price", 500.005)             # RICE001: Rs 500.005 -> 500.01, 20 bags
        set_cell(wb, "Opening_Balances", sheet_row(wb, "1100"), "Opening Debit", 62374.2)
        set_cell(wb, "Opening_Balances", sheet_row(wb, "3000"), "Opening Credit", 86074.2)
    parsed = parse(tmp_path, edit)
    assert parsed.errors == [] and has(parsed.warnings, "RICE001", "paisa")
    assert importer.stock_value(parsed) == 6237420


def test_half_paisa_price_without_correcting_the_sheet_is_blocked(tmp_path):
    parsed = parse(tmp_path, lambda wb: set_cell(wb, "Product_Master", 2, "Purchase Price", 500.005))
    assert has(parsed.errors, "Inventory", "correct")


@pytest.mark.parametrize(("report", "expected"), [
    ({"ok": True, "complete": True}, 0),
    ({"ok": False, "complete": True}, 3),
    ({"ok": True, "complete": False}, 4),
])
def test_reconciliation_cli_distinguishes_mismatch_from_incomplete(report, expected):
    assert importer.reconciliation_exit_code(report) == expected
