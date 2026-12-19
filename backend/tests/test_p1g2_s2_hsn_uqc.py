"""P1G2 Slice S2: GST workings HSN summary grouped by (HSN, applied UQC, rate) (design v2 sections 5.4 to 5.6).

Pinned here: the HSN summary resolves each line's UQC from the effective-dated S1 mapping using the DOCUMENT date, groups by
(HSN, applied UQC, rate), adds exact integer quantity fields plus a clearly labelled three-decimal operational display, and
adds the review flags of design section 5.6. Taxable and tax amounts are unchanged. The report stays operational and NOT
ready to file: no value anywhere may mean "ready". S1 mapping APIs are untouched (mapping rows are seeded directly, and one
test goes through the unchanged S1 API).

Not in S2: billing, tax maths, posted documents, schema, migrations, dependencies, receipts, logo, Offers, UI.
"""
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from test_gst_workings import PERIOD, PERIOD_KEY, REPORT, TODAY, database_snapshot, gst_env  # noqa: F401  (fixture re-export)

M_START = TODAY.replace(day=1)
PREV_LAST = M_START - timedelta(days=1)
PREV_KEY = PREV_LAST.strftime("%Y-%m")
SENTINEL = "0000-01-01"
ROW_KEYS = {"hsn", "gst_rate_bp", "taxable_paise", "cgst_paise", "sgst_paise", "igst_paise", "uqc", "mapping_status",
            "unit_labels", "sale_qty_milli", "return_qty_milli", "total_qty_milli", "total_qty_display_3dp_operational",
            "review_flags"}
FLAG_ORDER = ["uqc_unmapped", "uqc_oth_chosen", "fractional_qty_count_uqc", "net_qty_zero", "net_qty_negative",
              "mixed_uqc_same_hsn", "mapping_changed_in_period"]
GAP_KEYS = {"gstin_exception_documents", "missing_hsn_lines", "unresolved_zero_rate_lines", "unresolved_zero_rate_documents",
            "document_journal_differences", "orphan_documents", "orphan_journals", "draft_purchases", "undated_drafts",
            "unclassified_ledger_movement"}


def day(n):                       # a day in the current month (1..28 exist in every month)
    return f"{M_START:%Y-%m}-{n:02d}"


def prev_day(n):
    return f"{PREV_LAST:%Y-%m}-{n:02d}"


def run(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def add_items(db_path):
    con = sqlite3.connect(db_path)
    con.executemany(
        "INSERT INTO items(id,sku,name,unit,allow_fraction,sell_price,gst_rate_bp,hsn) VALUES (?,?,?,?,?,?,?,?)", [
            (1, "S1", "Rice loose", "Kg", 1, 5000, 500, "1006"),
            (2, "S2", "Sugar loose", "kg", 1, 4000, 500, "1006"),            # same HSN and rate, other spelling of the unit
            (3, "S3", "Soap", "Pc", 0, 3000, 1800, "3401"),
            (4, "S4", "Rice pack", "Pack", 0, 6000, 500, "1006"),            # same HSN and rate, count unit
            (5, "S5", "Egg tray", "Tray", 0, 20000, 500, "0407"),
            (6, "S6", "Oil", "L", 1, 16000, 500, "1514"),
            (7, "S7", "Loose pieces", "Loose pc", 1, 100, 1800, "3402"),     # a unit that has a fractional item
            (8, "S8", "No HSN item", "Kg", 1, 100, 500, None),
            (9, "S9", "Zero rated", "Kg", 1, 100, 0, "0713"),
        ])
    con.commit()
    con.close()


def set_map(db_path, unit_key, effective_from, uqc):
    run(db_path, "INSERT INTO settings(key,value) VALUES (?,?)", (f"uqc_map:{unit_key}:{effective_from}", uqc))


def seed_bill(db_path, *, on, lines, invoice_no, customer_id=None):
    """lines: (item_id, qty_milli, taxable, cgst, sgst). Direct SQL for synthetic posted documents."""
    con = sqlite3.connect(db_path)
    try:
        total = sum(t + c + s for _i, _q, t, c, s in lines)
        bill_id = con.execute(
            "INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,igst,round_off,net_total,"
            "credit_due,status) VALUES (?,?,?,1,'inclusive',?,?,?,0,0,?,0,'open')",
            (invoice_no, f"{on} 12:00:00", customer_id, sum(l[2] for l in lines), sum(l[3] for l in lines),
             sum(l[4] for l in lines), total)).lastrowid
        for number, (item_id, qty, taxable, cgst, sgst) in enumerate(lines, start=1):
            hsn, rate = con.execute("SELECT hsn, gst_rate_bp FROM items WHERE id=?", (item_id,)).fetchone()
            con.execute(
                "INSERT INTO bill_lines(bill_id,line_no,item_id,product,hsn,qty_milli,unit_price,discount,taxable,gst_rate_bp,"
                "cgst,sgst,igst,line_total,unit_cost,cogs) VALUES (?,?,?,'Synthetic',?,?,?,0,?,?,?,?,0,?,0,0)",
                (bill_id, number, item_id, hsn, qty, taxable + cgst + sgst, taxable, rate, cgst, sgst, taxable + cgst + sgst))
        con.execute("INSERT INTO payments(bill_id,mode,amount,tendered) VALUES (?,'cash',?,?)", (bill_id, total, total))
        con.execute("UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
        con.commit()
        return bill_id
    finally:
        con.close()


def seed_return(db_path, *, bill_id, line_no, qty_milli, taxable, cgst, sgst, on, return_no):
    con = sqlite3.connect(db_path)
    try:
        bill_line_id, item_id = con.execute("SELECT id, item_id FROM bill_lines WHERE bill_id=? AND line_no=?",
                                            (bill_id, line_no)).fetchone()
        return_id = con.execute(
            "INSERT INTO sales_returns(return_no,return_at,bill_id,refund_mode,refund_amount,taxable,cgst,sgst,igst,cashier_id,"
            "status) VALUES (?,?,?,'cash',?,?,?,?,0,1,'open')",
            (return_no, f"{on} 15:00:00", bill_id, taxable + cgst + sgst, taxable, cgst, sgst)).lastrowid
        con.execute("INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable,cgst,sgst,igst) "
                    "VALUES (?,?,?,?,?,?,?,0)", (return_id, bill_line_id, item_id, qty_milli, taxable, cgst, sgst))
        con.execute("UPDATE sales_returns SET status='posted' WHERE id=?", (return_id,))
        con.commit()
    finally:
        con.close()


def report(client, period=None, who=1):
    with client.acting_as(who):
        response = client.get(REPORT, params=period or PERIOD)
    assert response.status_code == 200, response.text
    return response.json()


def rows_by(rep):
    return {(r["hsn"], r["uqc"], r["gst_rate_bp"]): r for r in rep["hsn_summary"]}


def strings_in(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from strings_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from strings_in(child)
    elif isinstance(value, str):
        yield value


def numbers_in(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from numbers_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from numbers_in(child)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield value


# =====================================================================
# A. Shape and unchanged amounts
# =====================================================================
def test_rows_gain_the_new_fields_and_keep_the_old_amounts_exactly(gst_env):
    client, db = gst_env
    add_items(db)
    seed_bill(db, on=day(3), invoice_no="A-1", lines=[(1, 2500, 10000, 250, 250), (3, 3000, 10000, 900, 900)])
    seed_bill(db, on=day(4), invoice_no="A-2", lines=[(2, 1250, 20000, 500, 500)])
    rep = report(client)
    assert all(set(row) == ROW_KEYS for row in rep["hsn_summary"])
    rows = rows_by(rep)
    assert set(rows) == {("1006", None, 500), ("3401", None, 1800)}          # nothing mapped yet: one row per (HSN, rate)
    rice = rows[("1006", None, 500)]
    assert (rice["taxable_paise"], rice["cgst_paise"], rice["sgst_paise"], rice["igst_paise"]) == (30000, 750, 750, 0)
    soap = rows[("3401", None, 1800)]
    assert (soap["taxable_paise"], soap["cgst_paise"], soap["sgst_paise"], soap["igst_paise"]) == (10000, 900, 900, 0)
    assert sum(r["taxable_paise"] for r in rep["hsn_summary"]) == 40000
    assert sum(b["taxable_paise"] for b in rep["outward"]["b2c"]) == 40000     # the rate table is the same total


def test_amounts_per_hsn_and_rate_are_identical_whatever_the_mapping(gst_env):
    client, db = gst_env
    add_items(db)
    seed_bill(db, on=day(3), invoice_no="B-1", lines=[(1, 1000, 10000, 250, 250), (4, 2000, 5000, 125, 125), (2, 500, 7000, 175, 175)])
    seed_bill(db, on=day(20), invoice_no="B-2", lines=[(1, 1500, 8000, 200, 200)])

    def totals(rep):
        out = {}
        for row in rep["hsn_summary"]:
            key = (row["hsn"], row["gst_rate_bp"])
            acc = out.setdefault(key, [0, 0, 0, 0])
            for n, field in enumerate(("taxable_paise", "cgst_paise", "sgst_paise", "igst_paise")):
                acc[n] += row[field]
        return out

    before = totals(report(client))
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "kg", day(15), "GMS")
    set_map(db, "pack", SENTINEL, "PAC")
    after = report(client)
    assert totals(after) == before == {("1006", 500): [30000, 750, 750, 0]}
    assert len(after["hsn_summary"]) == 3                                       # KGS, GMS and PAC rows


# =====================================================================
# B. Grouping and date resolution
# =====================================================================
def test_rows_group_by_hsn_applied_uqc_and_rate(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "pack", SENTINEL, "PAC")
    seed_bill(db, on=day(3), invoice_no="G-1", lines=[(1, 2000, 10000, 250, 250), (4, 1000, 5000, 125, 125)])
    rep = report(client)
    rows = rows_by(rep)
    assert [(r["hsn"], r["uqc"], r["gst_rate_bp"]) for r in rep["hsn_summary"]] == [("1006", "KGS", 500), ("1006", "PAC", 500)]
    assert rows[("1006", "KGS", 500)]["taxable_paise"] == 10000 and rows[("1006", "PAC", 500)]["taxable_paise"] == 5000
    assert rows[("1006", "KGS", 500)]["unit_labels"] == ["Kg"] and rows[("1006", "PAC", 500)]["unit_labels"] == ["Pack"]
    assert rows[("1006", "KGS", 500)]["mapping_status"] == "mapped"


def test_spelling_variants_of_one_unit_share_the_mapping_and_one_row(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="V-1", lines=[(1, 2000, 10000, 250, 250), (2, 1000, 5000, 125, 125)])
    rep = report(client)
    assert [(r["uqc"], r["taxable_paise"], r["unit_labels"], r["total_qty_milli"]) for r in rep["hsn_summary"]] == [
        ("KGS", 15000, ["Kg", "kg"], 3000)]


def test_unmapped_units_with_the_same_hsn_and_rate_merge_into_one_unmapped_row(gst_env):
    client, db = gst_env
    add_items(db)
    seed_bill(db, on=day(3), invoice_no="U-1", lines=[(1, 2000, 10000, 250, 250), (4, 1000, 5000, 125, 125)])
    rep = report(client)
    assert len(rep["hsn_summary"]) == 1
    row = rep["hsn_summary"][0]
    assert row["uqc"] is None and row["mapping_status"] == "unmapped"
    assert row["unit_labels"] == ["Kg", "Pack"] and row["taxable_paise"] == 15000
    assert row["review_flags"] == ["uqc_unmapped"]                              # two unmapped units are not "mixed UQCs"


def test_the_uqc_is_resolved_from_the_document_date_so_one_month_can_hold_two_rows(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "kg", day(15), "GMS")
    seed_bill(db, on=day(2), invoice_no="D-1", lines=[(1, 1000, 10000, 250, 250)])
    seed_bill(db, on=day(14), invoice_no="D-2", lines=[(1, 1000, 1000, 25, 25)])
    seed_bill(db, on=day(15), invoice_no="D-3", lines=[(1, 2000, 20000, 500, 500)])     # the effective date itself uses the new row
    rows = rows_by(report(client))
    assert rows[("1006", "KGS", 500)]["taxable_paise"] == 11000 and rows[("1006", "KGS", 500)]["sale_qty_milli"] == 2000
    assert rows[("1006", "GMS", 500)]["taxable_paise"] == 20000 and rows[("1006", "GMS", 500)]["sale_qty_milli"] == 2000
    assert "mapping_changed_in_period" in rows[("1006", "KGS", 500)]["review_flags"]
    assert "mapping_changed_in_period" in rows[("1006", "GMS", 500)]["review_flags"]
    previous = report(client, {"period_type": "month", "period_key": PREV_KEY})
    assert previous["hsn_summary"] == []                                          # nothing posted last month


def test_a_mapping_that_changed_before_the_period_does_not_raise_the_change_flag(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "kg", prev_day(10), "GMS")                                         # changed last month
    seed_bill(db, on=day(5), invoice_no="P-1", lines=[(1, 1000, 10000, 250, 250)])
    row = report(client)["hsn_summary"][0]
    assert row["uqc"] == "GMS" and "mapping_changed_in_period" not in row["review_flags"]


def test_a_returns_uqc_comes_from_the_return_date_not_the_original_sale(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "kg", day(2), "GMS")
    bill_id = seed_bill(db, on=prev_day(20), invoice_no="R-0", lines=[(1, 2000, 10000, 250, 250)])
    seed_return(db, bill_id=bill_id, line_no=1, qty_milli=500, taxable=2500, cgst=62, sgst=62, on=day(3), return_no="RET-1")
    rep = report(client)
    assert [(r["uqc"], r["sale_qty_milli"], r["return_qty_milli"], r["total_qty_milli"], r["taxable_paise"])
            for r in rep["hsn_summary"]] == [("GMS", 0, 500, -500, -2500)]
    previous = report(client, {"period_type": "month", "period_key": PREV_KEY})
    assert [(r["uqc"], r["total_qty_milli"]) for r in previous["hsn_summary"]] == [("KGS", 2000)]


def test_rows_are_ordered_by_hsn_then_uqc_then_rate(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "pack", SENTINEL, "PAC")
    set_map(db, "pc", SENTINEL, "PCS")
    seed_bill(db, on=day(3), invoice_no="O-1", lines=[(3, 1000, 10000, 900, 900), (4, 1000, 5000, 125, 125), (1, 1000, 1000, 25, 25),
                                                     (5, 1000, 700, 17, 17)])
    keys = [(r["hsn"], r["uqc"], r["gst_rate_bp"]) for r in report(client)["hsn_summary"]]
    assert keys == sorted(keys, key=lambda k: (k[0] or "", k[1] or "", k[2]))
    assert keys[0][0] == "0407" and keys[-1][0] == "3401"


# =====================================================================
# C. Quantities
# =====================================================================
def test_quantities_are_exact_integers_with_a_labelled_three_decimal_display(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    bill_id = seed_bill(db, on=day(3), invoice_no="Q-1", lines=[(1, 2500, 10000, 250, 250)])
    seed_bill(db, on=day(4), invoice_no="Q-2", lines=[(2, 1250, 20000, 500, 500)])
    seed_return(db, bill_id=bill_id, line_no=1, qty_milli=500, taxable=2000, cgst=50, sgst=50, on=day(5), return_no="RET-Q")
    rep = report(client)
    row = rep["hsn_summary"][0]
    assert (row["sale_qty_milli"], row["return_qty_milli"], row["total_qty_milli"]) == (3750, 500, 3250)
    assert all(type(row[key]) is int for key in ("sale_qty_milli", "return_qty_milli", "total_qty_milli"))
    assert row["total_qty_display_3dp_operational"] == "3.250" and isinstance(row["total_qty_display_3dp_operational"], str)
    assert not any(isinstance(n, float) for n in numbers_in(rep["hsn_summary"]))     # integers only, never floats


@pytest.mark.parametrize("milli,text", [(0, "0.000"), (1, "0.001"), (999, "0.999"), (1000, "1.000"), (12345, "12.345"), (-500, "-0.500"),
                                        (-1, "-0.001"), (-1234567, "-1234.567")])
def test_display_helper_uses_integer_arithmetic_only(milli, text):
    from app.services import gst_workings

    assert gst_workings.format_milli_3dp(milli) == text


def test_the_display_field_name_and_notice_say_it_is_operational(gst_env):
    client, db = gst_env
    add_items(db)
    seed_bill(db, on=day(3), invoice_no="N-1", lines=[(1, 1000, 10000, 250, 250)])
    rep = report(client)
    assert "total_qty_display_3dp_operational" in rep["hsn_summary"][0]
    notice = rep["uqc_notice"].lower()
    assert "not ready to file" in notice and "not verified" in notice and "three decimals" in notice


# =====================================================================
# D. Review flags
# =====================================================================
def flags(rep, hsn, uqc, rate=500):
    return rows_by(rep)[(hsn, uqc, rate)]["review_flags"]


def test_oth_is_flagged_and_labelled(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "tray", SENTINEL, "OTH")
    seed_bill(db, on=day(3), invoice_no="F-1", lines=[(5, 1000, 10000, 250, 250)])
    rep = report(client)
    row = rows_by(rep)[("0407", "OTH", 500)]
    assert row["mapping_status"] == "mapped_oth" and row["review_flags"] == ["uqc_oth_chosen"]


def test_unmapped_is_flagged(gst_env):
    client, db = gst_env
    add_items(db)
    seed_bill(db, on=day(3), invoice_no="F-2", lines=[(5, 1000, 10000, 250, 250)])
    assert flags(report(client), "0407", None) == ["uqc_unmapped"]


def test_a_fractional_quantity_with_a_count_code_is_flagged_but_not_with_a_measure_code(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "pc", SENTINEL, "PCS")                    # count code
    set_map(db, "kg", SENTINEL, "KGS")                    # measure code
    seed_bill(db, on=day(3), invoice_no="F-3", lines=[(3, 1500, 10000, 900, 900), (1, 1500, 10000, 250, 250)])
    rep = report(client)
    assert flags(rep, "3401", "PCS", 1800) == ["fractional_qty_count_uqc"]
    assert flags(rep, "1006", "KGS") == []


def test_an_integer_quantity_with_a_count_code_is_not_flagged_when_no_item_of_the_unit_is_fractional(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "pc", SENTINEL, "PCS")
    seed_bill(db, on=day(3), invoice_no="F-4", lines=[(3, 2000, 10000, 900, 900)])
    assert flags(report(client), "3401", "PCS", 1800) == []


def test_a_count_code_on_a_unit_that_has_a_fractional_item_is_flagged_even_for_whole_quantities(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "loose pc", SENTINEL, "PCS")              # item 7 has allow_fraction = 1
    seed_bill(db, on=day(3), invoice_no="F-5", lines=[(7, 1000, 10000, 900, 900)])
    assert flags(report(client), "3402", "PCS", 1800) == ["fractional_qty_count_uqc"]


def test_zero_and_negative_net_quantities_are_flagged_and_rows_are_kept(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "l", SENTINEL, "LTR")
    zero_bill = seed_bill(db, on=day(3), invoice_no="F-6", lines=[(1, 1000, 10000, 250, 250)])
    seed_return(db, bill_id=zero_bill, line_no=1, qty_milli=1000, taxable=10000, cgst=250, sgst=250, on=day(4), return_no="RET-Z")
    old = seed_bill(db, on=prev_day(10), invoice_no="F-7", lines=[(6, 2000, 10000, 250, 250)])
    seed_return(db, bill_id=old, line_no=1, qty_milli=500, taxable=2500, cgst=62, sgst=62, on=day(4), return_no="RET-N")
    rep = report(client)
    zero = rows_by(rep)[("1006", "KGS", 500)]
    assert zero["total_qty_milli"] == 0 and zero["review_flags"] == ["net_qty_zero"]
    negative = rows_by(rep)[("1514", "LTR", 500)]
    assert negative["total_qty_milli"] == -500 and negative["review_flags"] == ["net_qty_negative"]
    assert negative["total_qty_display_3dp_operational"] == "-0.500"


def test_mixed_uqcs_for_one_hsn_is_informational_and_listed_in_flag_order(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "pack", SENTINEL, "PAC")
    seed_bill(db, on=day(3), invoice_no="F-8", lines=[(1, 1000, 10000, 250, 250), (4, 1000, 5000, 125, 125)])
    rep = report(client)
    assert flags(rep, "1006", "KGS") == ["mixed_uqc_same_hsn"] and flags(rep, "1006", "PAC") == ["mixed_uqc_same_hsn"]
    assert rep["review_required"] == 0                                           # informational flags never need review
    assert rep["uqc_readiness_reasons"] == []


def test_flags_always_appear_in_the_design_order(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    set_map(db, "kg", day(15), "GMS")
    set_map(db, "pack", SENTINEL, "PAC")
    bill = seed_bill(db, on=day(2), invoice_no="F-9", lines=[(1, 1000, 10000, 250, 250), (4, 1000, 5000, 125, 125)])
    seed_return(db, bill_id=bill, line_no=1, qty_milli=1000, taxable=10000, cgst=250, sgst=250, on=day(3), return_no="RET-O")
    for row in report(client)["hsn_summary"]:
        positions = [FLAG_ORDER.index(flag) for flag in row["review_flags"]]
        assert positions == sorted(positions) and len(set(row["review_flags"])) == len(row["review_flags"])
    kgs = rows_by(report(client))[("1006", "KGS", 500)]
    assert kgs["review_flags"] == ["net_qty_zero", "mixed_uqc_same_hsn", "mapping_changed_in_period"]


def test_a_missing_hsn_row_gets_the_fields_but_never_the_mixed_flag(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="F-10", lines=[(8, 1000, 10000, 250, 250), (1, 1000, 1000, 25, 25)])
    rep = report(client)
    row = rows_by(rep)[(None, "KGS", 500)]
    assert set(row) == ROW_KEYS and row["review_flags"] == []
    assert rep["data_gaps"]["missing_hsn_lines"] == 1                           # existing gap accounting untouched


# =====================================================================
# E. Report-level fields: operational, never "ready"
# =====================================================================
def test_review_required_status_and_reasons_for_a_mixed_report(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "tray", SENTINEL, "OTH")
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="E-1", lines=[(5, 1000, 10000, 250, 250), (3, 1000, 10000, 900, 900), (1, 1000, 1000, 25, 25)])
    rep = report(client)
    assert rep["review_required"] == 2                                           # OTH row and the unmapped Pc row
    assert rep["uqc_status"] == "unmapped_units"
    assert rep["uqc_readiness_reasons"] == ["unmapped_unit", "uqc_quantity_review"]


def test_a_clean_report_is_still_only_operational_not_verified(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="E-2", lines=[(1, 1000, 10000, 250, 250)])
    rep = report(client)
    assert rep["review_required"] == 0 and rep["uqc_readiness_reasons"] == []
    assert rep["uqc_status"] == "operational_not_verified_for_filing"
    empty = report(client, {"period_type": "month", "period_key": PREV_KEY})
    assert empty["hsn_summary"] == [] and empty["uqc_status"] == "operational_not_verified_for_filing"


def test_no_value_anywhere_in_the_report_means_ready(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="E-3", lines=[(1, 1000, 10000, 250, 250)])
    rep = report(client)
    assert rep["report_status"] == "operational_not_filing" and rep["filing_readiness"] == "not_ready_to_file"
    assert rep["uqc_status"] in {"operational_not_verified_for_filing", "unmapped_units"}
    assert {"not_ready_to_file", "cess_unsupported"} <= {w["code"] for w in rep["warnings"]}
    forbidden = {"ready", "ready_to_file", "filing_ready", "ready_for_filing", "ready_to_file_ok"}
    assert not [s for s in strings_in(rep) if s.strip().lower() in forbidden]
    assert "ready" not in rep["labels"]["hsn_quantity"].replace("not_ready", "")


def test_existing_gap_readiness_and_label_structures_keep_their_shape(gst_env):
    client, db = gst_env
    add_items(db)
    seed_bill(db, on=day(3), invoice_no="E-4", lines=[(1, 1000, 10000, 250, 250)])
    rep = report(client)
    assert set(rep["data_gaps"]) == GAP_KEYS                                     # no new data-gap counter
    assert not {"unmapped_unit", "uqc_quantity_review"} & set(rep["readiness_reasons"])   # the existing list is not touched
    assert set(rep["labels"]) == {"input_tax", "hsn_quantity", "returns", "gstin_history", "cess"}
    assert rep["labels"]["hsn_quantity"] == "unmapped_units"                     # replaces the stale "unavailable_unit_uqc_not_saved"
    set_map(db, "kg", SENTINEL, "KGS")
    assert report(client)["labels"]["hsn_quantity"] == "operational_unverified"


def test_the_notice_names_the_unverified_portal_facts(gst_env):
    client, db = gst_env
    notice = report(client)["uqc_notice"].lower()
    assert "not ready to file" in notice and "dropdown" in notice and "precision" in notice and "not verified" in notice


# =====================================================================
# F. Untouched behaviour
# =====================================================================
def test_gstin_documents_stay_out_of_the_hsn_summary_and_its_quantities(gst_env):
    client, db = gst_env
    add_items(db)
    run(db, "INSERT INTO customers(id,code,name,gstin,address) VALUES (1,'C001','Buyer','27AAPFU0939F1ZV','Somewhere')")
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="X-1", lines=[(1, 1000, 10000, 250, 250)])
    seed_bill(db, on=day(3), invoice_no="X-2", lines=[(1, 9000, 90000, 2250, 2250)], customer_id=1)
    rep = report(client)
    assert [(r["taxable_paise"], r["total_qty_milli"]) for r in rep["hsn_summary"]] == [(10000, 1000)]
    assert rep["data_gaps"]["gstin_exception_documents"] == 1


def test_zero_rate_rows_keep_their_shape_and_also_appear_in_the_hsn_summary(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="Z-1", lines=[(9, 1000, 10000, 0, 0)])
    rep = report(client)
    assert all(set(r) == {"hsn", "gst_rate_bp", "line_count", "taxable_paise", "cgst_paise", "sgst_paise", "igst_paise"}
               for r in rep["outward"]["unclassified_zero_rate"])
    row = rows_by(rep)[("0713", "KGS", 0)]
    assert row["taxable_paise"] == 10000 and row["total_qty_milli"] == 1000


def test_the_report_stays_read_only(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="W-1", lines=[(1, 1000, 10000, 250, 250)])
    before = database_snapshot(db)
    report(client)
    report(client, {"period_type": "month", "period_key": PREV_KEY})
    assert database_snapshot(db) == before


def test_malformed_or_unknown_mapping_rows_are_ignored_and_the_unit_stays_unmapped(gst_env):
    client, db = gst_env
    add_items(db)
    for key, value in (("uqc_map:kg:not-a-date", "KGS"), ("uqc_map:kg:2020-01-01", "NOPE"), ("uqc_map:nocolon", "KGS"),
                       ("uqc_map:Kg:2020-01-01", "KGS")):                       # a non-normalised unit key is also ignored
        run(db, "INSERT INTO settings(key,value) VALUES (?,?)", (key, value))
    seed_bill(db, on=day(3), invoice_no="M-1", lines=[(1, 1000, 10000, 250, 250)])
    row = report(client)["hsn_summary"][0]
    assert row["uqc"] is None and row["review_flags"] == ["uqc_unmapped"]


def test_a_mapping_written_through_the_unchanged_s1_api_is_used_by_the_report(gst_env):
    client, db = gst_env
    add_items(db)
    seed_bill(db, on=day(3), invoice_no="S1-1", lines=[(1, 1000, 10000, 250, 250)])
    with client.acting_as(1):
        saved = client.put("/api/gst-uqc/map", json={"unit": "Kg", "uqc": "KGS", "effective_from": SENTINEL})
    assert saved.status_code == 201, saved.text
    assert report(client)["hsn_summary"][0]["uqc"] == "KGS"


def test_a_quarter_report_carries_the_same_fields(gst_env):
    client, db = gst_env
    add_items(db)
    set_map(db, "kg", SENTINEL, "KGS")
    seed_bill(db, on=day(3), invoice_no="QT-1", lines=[(1, 1000, 10000, 250, 250)])
    year = TODAY.year if TODAY.month >= 4 else TODAY.year - 1
    quarter = ((TODAY.month - 4) % 12) // 3 + 1
    rep = report(client, {"period_type": "quarter", "period_key": f"{year}-{(year + 1) % 100:02d}-Q{quarter}"})
    assert [set(r) for r in rep["hsn_summary"]] == [ROW_KEYS] and rep["uqc_status"] == "operational_not_verified_for_filing"
    assert rep["hsn_summary"][0]["total_qty_milli"] == 1000


def test_s2_adds_no_schema_migration_or_dependency():
    import hashlib
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    assert hashlib.sha256((root / "schema.sql").read_bytes()).hexdigest() in (root / "FROZEN_SCHEMA_SHA256.txt").read_text().lower()
    versions = sorted(p.name for p in (root / "backend" / "alembic" / "versions").glob("*.py") if p.name != "__init__.py")
    assert versions == ["0001_schema_baseline.py", "0002_gst_supply.py", "0003_gst_filing_controls.py", "0004_gst_draft_corrections.py", "0005_gst_draft_bill_corrections.py", "0006_sales_return_credit.py", "0007_gst_seller_snapshot_category.py"]
    assert (root / "requirements.txt").read_text().split() == [
        "fastapi==0.115.12", "uvicorn[standard]==0.34.2", "SQLAlchemy==2.0.41", "alembic==1.16.1", "pytest==8.4.0",
        "httpx==0.28.1", "openpyxl==3.1.5"]
