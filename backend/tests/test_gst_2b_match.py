"""GSTR-2B document matching (slice 04 sub-slice): engine unit tests plus end-to-end API tests on throw-away
databases built from schema.sql.

Nothing here is filing, upload or ITC eligibility. The synthetic fixture
(tests/data/gstr2b-synthetic-documents.json) is shape evidence for this slice's normalized import format only;
it is not portal-format evidence, and no real taxpayer data is used.
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

from app.services import gst_2b_match  # noqa: E402
from app.services.errors import ServiceError  # noqa: E402
from test_module6 import env, q  # noqa: E402,F401

FIXTURE = BACKEND / "tests" / "data" / "gstr2b-synthetic-documents.json"
G1 = "18AAACS1234K1Z5"          # synthetic Assam GSTIN (format-valid; check digit not validated by the matcher)
G2 = "27AAACG5678M1Z2"          # synthetic Maharashtra GSTIN


def run(db, script, params=()):
    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute(script, params)
        con.commit()
    finally:
        con.close()


# ---------- engine helpers (pure dicts, no database) ----------
def book(purchase_id=1, gstin_value=G1, bill_no="INV-1", bill_date="2026-12-05",
         taxable=100000, cgst=5000, sgst=5000, igst=0):
    return {"purchase_id": purchase_id, "supplier_id": 10, "supplier_code": "SUP001",
            "supplier_name": "Test Supplier", "supplier_gstin": gstin_value, "bill_no": bill_no,
            "bill_date": bill_date, "taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": igst,
            "total": taxable + cgst + sgst + igst}


def doc(gstin_value=G1, invoice_no="INV-1", invoice_date="2026-12-05", return_period="122026",
        taxable=100000, cgst=5000, sgst=5000, igst=0, cess=0, doctype="invoice", note=None):
    return {"supplier_gstin": gstin_value, "invoice_no": invoice_no, "invoice_date": invoice_date,
            "taxable_value": taxable, "igst": igst, "cgst": cgst, "sgst": sgst, "cess": cess,
            "return_period": return_period, "doctype": doctype, "note": note}


def report(books, docs, statement_period="122026"):
    return gst_2b_match.match(books, docs, statement_period)


def by_purchase_id(rows):
    return {row["purchase_id"]: row for row in rows}


def by_index(rows):
    return {row["index"]: row for row in rows}


def all_keys(value, found):
    if isinstance(value, dict):
        for key, child in value.items():
            found.append(key)
            all_keys(child, found)
    elif isinstance(value, list):
        for child in value:
            all_keys(child, found)
    return found


# ---------- engine: clean matches ----------
def test_clean_intra_state_match():
    result = report([book()], [doc()])
    purchase, statement = result["purchase_documents"][0], result["gstr2b_documents"][0]
    assert purchase["status"] == "matched"
    assert statement["status"] == "matched"
    assert purchase["period_match"] is True and statement["period_match"] is True
    assert purchase["differences"] == [] and statement["differences"] == []
    assert purchase["matched_gstr2b_index"] == 0
    assert statement["matched_purchase_id"] == 1
    assert result["summary"]["purchase_status_counts"] == {"matched": 1}
    assert result["summary"]["gstr2b_status_counts"] == {"matched": 1}


def test_clean_inter_state_match():
    result = report([book(taxable=100000, cgst=0, sgst=0, igst=18000)],
                    [doc(taxable=100000, cgst=0, sgst=0, igst=18000)])
    assert result["purchase_documents"][0]["status"] == "matched"
    assert result["gstr2b_documents"][0]["status"] == "matched"


def test_gstin_case_and_whitespace_normalize():
    result = report([book(gstin_value=" 18aaacs1234k1z5 ")], [doc(gstin_value=G1)])
    assert result["purchase_documents"][0]["status"] == "matched"
    assert result["purchase_documents"][0]["supplier_gstin_valid"] is True
    assert result["gstr2b_documents"][0]["supplier_gstin_valid"] is True


def test_invoice_number_case_and_whitespace_normalize():
    result = report([book(bill_no="inv-1")], [doc(invoice_no="  INV-1  ")])
    assert result["purchase_documents"][0]["status"] == "matched"


def test_punctuation_difference_is_not_matched():
    # A bookkeeping typo must surface as two unmatched documents, never as a false match.
    result = report([book(bill_no="INV/1")], [doc(invoice_no="INV-1")])
    assert result["purchase_documents"][0]["status"] == "not_in_2b"
    assert result["gstr2b_documents"][0]["status"] == "not_in_books"


# ---------- engine: amount differences ----------
def test_taxable_difference_is_discrepant():
    result = report([book(taxable=100000)], [doc(taxable=100001)])
    purchase, statement = result["purchase_documents"][0], result["gstr2b_documents"][0]
    assert purchase["status"] == "discrepant" and statement["status"] == "discrepant"
    assert purchase["differences"] == [{"head": "taxable", "books_paise": 100000, "gstr2b_paise": 100001,
                                        "delta_paise": 1}]
    assert statement["differences"] == purchase["differences"]


def test_small_sgst_difference_is_reported():
    result = report([book(sgst=5000)], [doc(sgst=4999)])
    assert result["purchase_documents"][0]["status"] == "discrepant"
    assert result["purchase_documents"][0]["differences"] == [
        {"head": "sgst", "books_paise": 5000, "gstr2b_paise": 4999, "delta_paise": -1}]


def test_intra_vs_inter_head_swap_is_discrepant():
    result = report([book(cgst=5000, sgst=5000, igst=0)], [doc(cgst=0, sgst=0, igst=10000)])
    differences = result["purchase_documents"][0]["differences"]
    assert result["purchase_documents"][0]["status"] == "discrepant"
    assert differences == [
        {"head": "cgst", "books_paise": 5000, "gstr2b_paise": 0, "delta_paise": -5000},
        {"head": "sgst", "books_paise": 5000, "gstr2b_paise": 0, "delta_paise": -5000},
        {"head": "igst", "books_paise": 0, "gstr2b_paise": 10000, "delta_paise": 10000},
    ]


def test_cess_in_2b_is_discrepant():
    result = report([book()], [doc(cess=500)])
    purchase = result["purchase_documents"][0]
    assert purchase["status"] == "discrepant"
    assert purchase["differences"] == [{"head": "cess", "books_paise": 0, "gstr2b_paise": 500, "delta_paise": 500,
                                        "note": "books have no cess head"}]


# ---------- engine: period and date differences ----------
def test_period_difference_only():
    # Amounts agree; the supplier reported a November invoice in the December return period.
    result = report([book(bill_date="2026-11-20")],
                    [doc(invoice_date="2026-11-20", return_period="122026")])
    purchase, statement = result["purchase_documents"][0], result["gstr2b_documents"][0]
    assert purchase["status"] == "matched_period_difference"
    assert statement["status"] == "matched_period_difference"
    assert purchase["period_match"] is False
    assert purchase["expected_return_period"] == "112026"
    assert statement["return_period"] == "122026"


def test_period_and_amount_difference_is_discrepant():
    result = report([book(bill_date="2026-11-20")], [doc(taxable=100001, return_period="122026")])
    purchase = result["purchase_documents"][0]
    assert purchase["status"] == "discrepant"
    assert purchase["period_match"] is False


def test_invoice_date_mismatch_is_informational_only():
    result = report([book(bill_date="2026-12-05")], [doc(invoice_date="2026-12-06")])
    purchase, statement = result["purchase_documents"][0], result["gstr2b_documents"][0]
    assert purchase["status"] == "matched" and statement["status"] == "matched"
    assert purchase["invoice_date_mismatch"] is True
    assert statement["invoice_date_mismatch"] is True


# ---------- engine: unmatched documents ----------
def test_not_in_2b_with_population_totals():
    result = report([book(taxable=90000, cgst=4500, sgst=4500)], [])
    assert result["purchase_documents"][0]["status"] == "not_in_2b"
    assert result["summary"]["purchase_populations"]["not_in_2b"] == {
        "count": 1, "taxable_paise": 90000, "cgst_paise": 4500, "sgst_paise": 4500, "igst_paise": 0}
    reconciliation = result["summary"]["reconciliation"]
    assert reconciliation["books_side"]["balanced"] is True
    assert reconciliation["books_side"]["monetary_balanced"] is True
    assert reconciliation["gstr2b_side"]["balanced"] is True
    assert reconciliation["gstr2b_side"]["monetary_balanced"] is True


def test_not_in_books_with_population_totals():
    result = report([], [doc(taxable=250000, cgst=0, sgst=0, igst=45000)])
    assert result["gstr2b_documents"][0]["status"] == "not_in_books"
    assert result["summary"]["gstr2b_populations"]["not_in_books"] == {
        "count": 1, "taxable_value_paise": 250000, "cgst_paise": 0, "sgst_paise": 0,
        "igst_paise": 45000, "cess_paise": 0}
    assert result["summary"]["reconciliation"]["gstr2b_side"]["balanced"] is True
    assert result["summary"]["reconciliation"]["gstr2b_side"]["monetary_balanced"] is True


def test_empty_statement_lists_everything_not_in_2b():
    result = report([book(purchase_id=1), book(purchase_id=2, bill_no="INV-2")], [])
    assert [row["purchase_id"] for row in result["purchase_documents"]] == [1, 2]
    assert all(row["status"] == "not_in_2b" for row in result["purchase_documents"])
    assert result["gstr2b_documents"] == []
    assert result["summary"]["purchase_status_counts"] == {"not_in_2b": 2}


def test_missing_supplier_gstin_cannot_match():
    # Without a supplier GSTIN there is no match key: the purchase is listed separately and the 2B document
    # with the same invoice number under some GSTIN stays not_in_books. Invoice numbers alone never match.
    result = report([book(purchase_id=1, gstin_value=None, bill_no="INV-9"),
                     book(purchase_id=2, gstin_value="   ", bill_no="INV-10")],
                    [doc(invoice_no="INV-9")])
    purchases = by_purchase_id(result["purchase_documents"])
    assert purchases[1]["status"] == "cannot_match_no_supplier_gstin"
    assert purchases[2]["status"] == "cannot_match_no_supplier_gstin"
    assert purchases[1]["flags"] == ["supplier_gstin_missing"]
    assert result["gstr2b_documents"][0]["status"] == "not_in_books"
    assert result["gstr2b_documents"][0]["matched_purchase_id"] is None


# ---------- engine: duplicate source documents ----------
def test_duplicate_in_books_holds_the_2b_document():
    result = report([book(purchase_id=1), book(purchase_id=2, gstin_value=G1)], [doc()])
    purchases = by_purchase_id(result["purchase_documents"])
    statement = result["gstr2b_documents"][0]
    assert purchases[1]["status"] == "duplicate_in_books"
    assert purchases[2]["status"] == "duplicate_in_books"
    assert purchases[1]["duplicate_purchase_ids"] == [2]
    assert purchases[2]["duplicate_purchase_ids"] == [1]
    assert statement["status"] == "held_duplicate_in_books"
    assert statement["duplicate_purchase_ids"] == [1, 2]
    assert statement["matched_purchase_id"] is None


def test_duplicate_in_2b_holds_the_purchase():
    result = report([book()], [doc(return_period="122026"), doc(return_period="112026")])
    purchase = result["purchase_documents"][0]
    statements = by_index(result["gstr2b_documents"])
    assert purchase["status"] == "held_duplicate_in_2b"
    assert purchase["duplicate_gstr2b_indexes"] == [0, 1]
    assert purchase["matched_gstr2b_index"] is None
    assert statements[0]["status"] == "duplicate_in_2b"
    assert statements[1]["status"] == "duplicate_in_2b"
    assert statements[0]["duplicate_gstr2b_indexes"] == [1]
    assert statements[1]["duplicate_gstr2b_indexes"] == [0]


def test_duplicate_on_both_sides():
    result = report([book(purchase_id=1), book(purchase_id=2)],
                    [doc(return_period="122026"), doc(return_period="112026")])
    purchases = by_purchase_id(result["purchase_documents"])
    statements = by_index(result["gstr2b_documents"])
    assert purchases[1]["status"] == "duplicate_in_books"
    assert purchases[2]["status"] == "duplicate_in_books"
    assert statements[0]["status"] == "held_duplicate_in_books"
    assert statements[1]["status"] == "held_duplicate_in_books"
    assert "duplicate_in_2b" in statements[0]["flags"]


# ---------- engine: deferred credit notes ----------
def test_credit_note_is_listed_and_deferred():
    result = report([book()], [doc(doctype="credit_note", note="synthetic")])
    statement = result["gstr2b_documents"][0]
    assert statement["status"] == "credit_note_deferred"
    assert result["summary"]["gstr2b_credit_notes_deferred"] == 1
    assert "credit_note_deferred" not in result["summary"]["gstr2b_status_counts"]
    # The books side is untouched by a deferred credit note: the single purchase stays not_in_2b.
    assert result["purchase_documents"][0]["status"] == "not_in_2b"


# ---------- second-audit FIX 1: invalid-format GSTINs never match ----------
def test_identical_invalid_gstins_never_match():
    # Both sides carry the identical malformed string: still no match, no cross-references.
    result = report([book(gstin_value="18xx")], [doc(gstin_value="18xx")])
    purchase, statement = result["purchase_documents"][0], result["gstr2b_documents"][0]
    assert purchase["status"] == "cannot_match_invalid_gstin"
    assert statement["status"] == "unsupported_invalid_gstin"
    assert purchase["flags"] == ["gstin_format_invalid"]
    assert statement["flags"] == ["gstin_format_invalid"]
    assert purchase["supplier_gstin_valid"] is False
    assert statement["supplier_gstin_valid"] is False
    assert purchase["matched_gstr2b_index"] is None
    assert statement["matched_purchase_id"] is None
    # Every document is included exactly once in its own side's reconciliation.
    summary = result["summary"]
    assert summary["purchase_status_counts"] == {"cannot_match_invalid_gstin": 1}
    assert summary["gstr2b_status_counts"] == {"unsupported_invalid_gstin": 1}
    assert summary["purchase_populations"]["cannot_match_invalid_gstin"] == {
        "count": 1, "taxable_paise": 100000, "cgst_paise": 5000, "sgst_paise": 5000, "igst_paise": 0}
    assert summary["gstr2b_populations"]["unsupported_invalid_gstin"] == {
        "count": 1, "taxable_value_paise": 100000, "cgst_paise": 5000, "sgst_paise": 5000,
        "igst_paise": 0, "cess_paise": 0}
    assert summary["reconciliation"]["books_side"]["balanced"] is True
    assert summary["reconciliation"]["gstr2b_side"]["balanced"] is True
    assert summary["reconciliation"]["books_side"]["monetary_balanced"] is True
    assert summary["reconciliation"]["gstr2b_side"]["monetary_balanced"] is True
    # No matched population exists at all.
    assert "matched" not in summary["purchase_populations"]
    assert "matched" not in summary["gstr2b_populations"]


def test_invalid_gstin_duplicates_remain_accounted():
    # Two books + two 2B documents sharing an invalid GSTIN and invoice number: all four are held, counted
    # exactly once each, and the duplicate mechanism stays scoped to valid GSTINs.
    books = [book(purchase_id=1, gstin_value="18xx"), book(purchase_id=2, gstin_value="18xx")]
    docs = [doc(gstin_value="18xx"), doc(gstin_value="18xx", return_period="112026")]
    result = report(books, docs)
    summary = result["summary"]
    assert summary["purchase_status_counts"] == {"cannot_match_invalid_gstin": 2}
    assert summary["gstr2b_status_counts"] == {"unsupported_invalid_gstin": 2}
    assert summary["purchase_populations"]["cannot_match_invalid_gstin"]["count"] == 2
    assert summary["gstr2b_populations"]["unsupported_invalid_gstin"]["count"] == 2
    books_rec = summary["reconciliation"]["books_side"]
    assert books_rec["accounted_in_populations"] == 2 and books_rec["balanced"] is True
    assert books_rec["monetary_balanced"] is True
    g2b_rec = summary["reconciliation"]["gstr2b_side"]
    assert g2b_rec["accounted_in_populations"] == 2 and g2b_rec["balanced"] is True
    assert g2b_rec["monetary_balanced"] is True
    assert "duplicate_in_books" not in summary["purchase_status_counts"]
    assert "duplicate_in_2b" not in summary["gstr2b_status_counts"]


def test_invalid_gstin_book_does_not_match_valid_2b_same_invoice_number():
    result = report([book(gstin_value="18xx", bill_no="INV-1")], [doc(gstin_value=G1, invoice_no="INV-1")])
    assert result["purchase_documents"][0]["status"] == "cannot_match_invalid_gstin"
    assert result["gstr2b_documents"][0]["status"] == "not_in_books"


def test_valid_gstins_still_match_and_duplicates_still_hold():
    # FIX 1 must not disturb the valid-GSTIN behaviour: clean match and duplicate hold still work.
    result = report([book(gstin_value=G1)], [doc(gstin_value=G1)])
    assert result["purchase_documents"][0]["status"] == "matched"
    duplicates = report([book(purchase_id=1), book(purchase_id=2)], [doc()])
    assert duplicates["summary"]["purchase_status_counts"] == {"duplicate_in_books": 2}
    assert duplicates["summary"]["gstr2b_status_counts"] == {"held_duplicate_in_books": 1}


# ---------- engine: ITC is never inferred ----------
def test_itc_eligibility_is_never_inferred():
    result = report([book(), book(purchase_id=2, bill_no="INV-2")],
                    [doc(), doc(invoice_no="INV-3"), doc(doctype="credit_note")])
    assert result["itc_eligibility"] == "not_determined"
    assert result["filing_readiness"] == "not_ready_to_file"
    keys = all_keys(result, [])
    # The only eligibility-related key in the whole report is the top-level "not_determined" marker.
    assert keys.count("itc_eligibility") == 1
    assert not [key for key in keys if "eligib" in key.lower() and key != "itc_eligibility"]
    for row in result["purchase_documents"] + result["gstr2b_documents"]:
        assert "itc_eligibility" not in row


def test_output_is_deterministic():
    books = [book(), book(purchase_id=2, bill_no="INV-2", gstin_value=None)]
    docs = [doc(), doc(invoice_no="INV-9"), doc(doctype="credit_note")]
    first = json.dumps(report(books, docs), sort_keys=True)
    second = json.dumps(report(books, docs), sort_keys=True)
    assert first == second


# ---------- engine: input validation ----------
@pytest.mark.parametrize("books,docs,statement_period", [
    ([], [], "2026-13"),
    ([], [], "002026"),            # month 00
    ([], [], "132026"),            # month 13
    ([], [], "992026"),            # month 99
    ([], [], ""),
    ([], [], None),
    ([book()], [doc(return_period="2026-13")], "122026"),
    ([book()], [doc(return_period="002026")], "122026"),
    ([book()], [doc(return_period="132026")], "122026"),
    ([book()], [doc(return_period="992026")], "122026"),
    ([book()], [doc(return_period="122026\n")], "122026"),   # trailing newline: fullmatch, no strip
    ([book()], [doc(return_period=" 122026")], "122026"),    # leading space
    ([book()], [doc(return_period=122026)], "122026"),       # non-string
    ([], [], "122026\n"),                                    # padded statement_period
    ([book()], [doc(taxable=-1)], "122026"),
    ([book()], [doc(taxable=True)], "122026"),
    ([book()], [doc(invoice_no="   ")], "122026"),
    ([book()], [doc(invoice_date="2026-13-99")], "122026"),
    ([book(bill_date="2026-13-01")], [], "122026"),
    ([book(bill_date="2026-02-30")], [], "122026"),
    ([book(taxable=-5)], [], "122026"),
    ([book(purchase_id=0)], [], "122026"),
])
def test_engine_rejects_invalid_input(books, docs, statement_period):
    with pytest.raises(ServiceError) as error:
        report(books, docs, statement_period)
    assert error.value.status_code == 400


# ---------- FIX 1: valid periods (MMYYYY, month 01-12) ----------
@pytest.mark.parametrize("period", ["012026", "092026", "102026", "122026"])
def test_engine_accepts_valid_statement_periods(period):
    result = report([book()], [doc()], statement_period=period)
    assert result["statement_period"] == period
    assert result["purchase_documents"][0]["status"] == "matched"


@pytest.mark.parametrize("period", ["012026", "092026", "102026", "122026"])
def test_engine_accepts_valid_return_periods(period):
    # A valid period is accepted whatever the invoice month; a period other than the invoice month of the
    # books becomes matched_period_difference, never an error.
    result = report([book(bill_date="2026-01-15")], [doc(invoice_date="2026-01-15", return_period=period)])
    assert result["purchase_documents"][0]["status"] in ("matched", "matched_period_difference")


@pytest.mark.parametrize("period", ["002026", "132026", "992026"])
def test_engine_rejects_invalid_statement_periods(period):
    with pytest.raises(ServiceError) as error:
        report([book()], [doc()], statement_period=period)
    assert error.value.status_code == 400
    assert "01-12" in str(error.value)


@pytest.mark.parametrize("period", ["002026", "132026", "992026"])
def test_engine_rejects_invalid_return_periods(period):
    with pytest.raises(ServiceError) as error:
        report([book()], [doc(return_period=period)])
    assert error.value.status_code == 400
    assert "01-12" in str(error.value)


@pytest.mark.parametrize("period", ["122026\n", " 122026", "122026 ", "122026\t", "012026\n",
                                    "12202", "1220267", "1220a6", "2026-13"])
def test_engine_rejects_padded_and_wrong_length_return_periods(period):
    # Second-audit FIX 3: exactly six ASCII digits via fullmatch; the engine trims nothing, so a trailing
    # newline or surrounding space is rejected even though Python's $ would let "122026\n" through .match().
    with pytest.raises(ServiceError) as error:
        report([book()], [doc(return_period=period)])
    assert error.value.status_code == 400


@pytest.mark.parametrize("period", ["122026\n", " 122026", "122026 ", "012026\n"])
def test_engine_rejects_padded_statement_periods(period):
    with pytest.raises(ServiceError) as error:
        report([book()], [doc()], statement_period=period)
    assert error.value.status_code == 400


def test_engine_invoice_whitespace_and_leading_zeros():
    # Internal whitespace runs in invoice numbers collapse (documented normalization)...
    result = report([book(bill_no="INV  1")], [doc(invoice_no="INV 1")])
    assert result["purchase_documents"][0]["status"] == "matched"
    # ...but collapsing is NOT removal: "INV 1" and "INV1" are different invoice numbers and must never match.
    spaced = report([book(bill_no="INV 1")], [doc(invoice_no="INV1")])
    assert spaced["purchase_documents"][0]["status"] == "not_in_2b"
    assert spaced["gstr2b_documents"][0]["status"] == "not_in_books"
    # Leading zeros are significant: "0001" and "001" never match "1".
    for book_no, doc_no in (("0001", "1"), ("001", "1")):
        zeros = report([book(bill_no=book_no)], [doc(invoice_no=doc_no)])
        assert zeros["purchase_documents"][0]["status"] == "not_in_2b", book_no
        assert zeros["gstr2b_documents"][0]["status"] == "not_in_books", doc_no
    # ...and punctuation stays significant.
    punct = report([book(bill_no="INV-001")], [doc(invoice_no="INV-1")])
    assert punct["purchase_documents"][0]["status"] == "not_in_2b"
    assert punct["gstr2b_documents"][0]["status"] == "not_in_books"


def test_internal_space_in_gstin_is_invalid_and_never_matches():
    # "18AAACS 1234K1Z5" carries an internal space: normalization trims only the ends, so the format check
    # must reject it, and it must never match the clean GSTIN even with the same invoice number.
    assert gst_2b_match.gstin_format_valid(gst_2b_match.normalize_gstin("18AAACS 1234K1Z5")) is False
    result = report([book(gstin_value="18AAACS 1234K1Z5", bill_no="INV-1")],
                    [doc(gstin_value="18AAACS1234K1Z5", invoice_no="INV-1")])
    purchase, statement = result["purchase_documents"][0], result["gstr2b_documents"][0]
    assert purchase["status"] == "cannot_match_invalid_gstin"
    assert purchase["flags"] == ["gstin_format_invalid"]
    assert purchase["matched_gstr2b_index"] is None
    assert statement["status"] == "not_in_books"
    assert statement["matched_purchase_id"] is None


# ---------- second-audit FIX 2: blank document type never becomes invoice ----------
@pytest.mark.parametrize("doctype", ["", "   ", None, "\t", " debit_note "])
def test_engine_blank_doctype_never_becomes_invoice(doctype):
    result = report([book(bill_no="INV-1")], [doc(doctype=doctype)])
    statement = result["gstr2b_documents"][0]
    assert statement["status"] == "unsupported_document_type"
    # The purchase is never matched by a blank-doctype document.
    assert result["purchase_documents"][0]["status"] == "not_in_2b"
    summary = result["summary"]
    assert summary["gstr2b_unsupported_documents"] == 1
    assert "unsupported_document_type" not in summary["gstr2b_populations"]
    assert summary["reconciliation"]["gstr2b_side"]["unsupported_documents_listed_separately"] == 1
    assert summary["reconciliation"]["gstr2b_side"]["all_documents_accounted"] is True


def test_engine_omitted_doctype_defaults_to_invoice():
    # Compatibility: a genuinely omitted doctype still behaves as an invoice document.
    raw = doc()
    del raw["doctype"]
    result = report([book()], [raw])
    assert result["gstr2b_documents"][0]["status"] == "matched"


def test_engine_whitespace_doctype_is_trimmed_then_unsupported():
    # " debit_note " trims to "debit_note" -> unsupported (not blank, but unsupported either way);
    # a whitespace-only value trims to blank -> unsupported as well. Both never become invoice.
    spaced = report([book(bill_no="INV-1")], [doc(doctype=" debit_note ")])
    assert spaced["gstr2b_documents"][0]["status"] == "unsupported_document_type"
    assert spaced["gstr2b_documents"][0]["doctype"] == "debit_note"
    blank = report([book(bill_no="INV-1")], [doc(doctype="   ")])
    assert blank["gstr2b_documents"][0]["status"] == "unsupported_document_type"
    assert blank["gstr2b_documents"][0]["doctype"] == ""


# ---------- second-audit FIX 4: missing-GSTIN invoice rows stay in the invoice totals ----------
def test_missing_gstin_invoice_totals_reconcile_nonzero():
    # unsupported_missing_gstin rows ARE invoice documents: their non-zero amounts are included in the
    # invoice population and monetary totals, counted exactly once, and the side still reconciles.
    result = report([book(bill_no="INV-1")],
                    [doc(gstin_value="", invoice_no="INV-1", taxable=75000, cgst=3750, sgst=3750),
                     doc(invoice_no="INV-2", taxable=25000, cgst=1250, sgst=1250)])
    summary = result["summary"]
    assert summary["gstr2b_invoice_documents"] == 2
    assert summary["gstr2b_populations"]["unsupported_missing_gstin"] == {
        "count": 1, "taxable_value_paise": 75000, "cgst_paise": 3750, "sgst_paise": 3750,
        "igst_paise": 0, "cess_paise": 0}
    assert summary["gstr2b_populations"]["not_in_books"] == {
        "count": 1, "taxable_value_paise": 25000, "cgst_paise": 1250, "sgst_paise": 1250,
        "igst_paise": 0, "cess_paise": 0}
    rec = summary["reconciliation"]["gstr2b_side"]
    assert rec["accounted_in_populations"] == 2
    assert rec["balanced"] is True
    assert rec["monetary_balanced"] is True
    assert rec["totals_paise"]["taxable_value_paise"] == 100000     # 75,000 + 25,000
    assert rec["totals_paise"]["cgst_paise"] == 5000                # 3,750 + 1,250
    # The books side is unaffected: INV-1 stays not_in_2b because the GSTIN-less row can never match.
    assert summary["purchase_status_counts"] == {"not_in_2b": 1}
    assert summary["reconciliation"]["books_side"]["balanced"] is True


# ---------- FIX 2: population and monetary reconciliation ----------
def test_population_and_monetary_reconciliation():
    # A small mixed report; every figure below is hand-computed from the inputs.
    books = [book(purchase_id=1, taxable=100000, cgst=5000, sgst=5000),                       # matched
             book(purchase_id=2, bill_no="INV-2", taxable=200000, cgst=10000, sgst=10000),    # discrepant
             book(purchase_id=3, bill_no="INV-3", taxable=300000, cgst=15000, sgst=15000),    # not in 2B
             book(purchase_id=4, bill_no="INV-4", gstin_value=None, taxable=40000,
                  cgst=2000, sgst=2000)]                                                      # no supplier GSTIN
    docs = [doc(),                                                                             # matched with p1
            doc(invoice_no="INV-2", taxable=200001, cgst=10000, sgst=10000),                  # discrepant with p2
            doc(invoice_no="INV-5", taxable=500000, cgst=25000, sgst=25000, cess=500)]        # not in books
    summary = report(books, docs)["summary"]

    assert summary["purchase_populations"] == {
        "matched": {"count": 1, "taxable_paise": 100000, "cgst_paise": 5000, "sgst_paise": 5000, "igst_paise": 0},
        "discrepant": {"count": 1, "taxable_paise": 200000, "cgst_paise": 10000, "sgst_paise": 10000,
                       "igst_paise": 0},
        "not_in_2b": {"count": 1, "taxable_paise": 300000, "cgst_paise": 15000, "sgst_paise": 15000,
                      "igst_paise": 0},
        "cannot_match_no_supplier_gstin": {"count": 1, "taxable_paise": 40000, "cgst_paise": 2000,
                                           "sgst_paise": 2000, "igst_paise": 0},
    }
    # Books and 2B amounts are shown separately where they differ: the discrepant population carries the
    # books' 200,000 while the 2B population carries the 2B's 200,001.
    assert summary["gstr2b_populations"] == {
        "matched": {"count": 1, "taxable_value_paise": 100000, "cgst_paise": 5000, "sgst_paise": 5000,
                    "igst_paise": 0, "cess_paise": 0},
        "discrepant": {"count": 1, "taxable_value_paise": 200001, "cgst_paise": 10000, "sgst_paise": 10000,
                       "igst_paise": 0, "cess_paise": 0},
        "not_in_books": {"count": 1, "taxable_value_paise": 500000, "cgst_paise": 25000, "sgst_paise": 25000,
                         "igst_paise": 0, "cess_paise": 500},
    }

    reconciliation = summary["reconciliation"]
    assert reconciliation["books_side"] == {
        "documents": 4, "accounted_in_populations": 4, "balanced": True,
        "totals_paise": {"taxable_paise": 640000, "cgst_paise": 32000, "sgst_paise": 32000, "igst_paise": 0},
        "population_totals_sum_paise": {"taxable_paise": 640000, "cgst_paise": 32000, "sgst_paise": 32000,
                                        "igst_paise": 0},
        "monetary_balanced": True,
    }
    assert reconciliation["gstr2b_side"]["documents_supplied"] == 3
    assert reconciliation["gstr2b_side"]["invoice_documents"] == 3
    assert reconciliation["gstr2b_side"]["accounted_in_populations"] == 3
    assert reconciliation["gstr2b_side"]["balanced"] is True
    assert reconciliation["gstr2b_side"]["monetary_balanced"] is True
    assert reconciliation["gstr2b_side"]["totals_paise"] == {
        "taxable_value_paise": 800001, "cgst_paise": 40000, "sgst_paise": 40000, "igst_paise": 0, "cess_paise": 500}
    assert reconciliation["pairing"] == {
        "matched": {"books": 1, "gstr2b": 1, "balanced": True},
        "matched_period_difference": {"books": 0, "gstr2b": 0, "balanced": True},
        "discrepant": {"books": 1, "gstr2b": 1, "balanced": True},
    }


def test_matched_and_duplicate_documents_counted_exactly_once():
    # Duplicate on the books side: 2 books + 1 doc -> books duplicate_in_books x2, the 2B doc held x1.
    result_books = report([book(purchase_id=1), book(purchase_id=2)], [doc()])
    summary = result_books["summary"]
    assert summary["purchase_populations"]["duplicate_in_books"]["count"] == 2
    assert summary["gstr2b_populations"]["held_duplicate_in_books"]["count"] == 1
    assert summary["reconciliation"]["books_side"]["accounted_in_populations"] == 2
    assert summary["reconciliation"]["gstr2b_side"]["accounted_in_populations"] == 1
    assert "matched" not in summary["purchase_populations"]
    assert "matched" not in summary["gstr2b_populations"]

    # Duplicate on the 2B side: 1 book + 2 docs -> the book held x1, 2B duplicate_in_2b x2.
    result_2b = report([book()], [doc(), doc(return_period="112026")])
    summary = result_2b["summary"]
    assert summary["purchase_populations"]["held_duplicate_in_2b"]["count"] == 1
    assert summary["gstr2b_populations"]["duplicate_in_2b"]["count"] == 2
    assert summary["reconciliation"]["books_side"]["accounted_in_populations"] == 1
    assert summary["reconciliation"]["gstr2b_side"]["accounted_in_populations"] == 2
    assert "matched" not in summary["purchase_populations"]
    assert "matched" not in summary["gstr2b_populations"]


def test_credit_notes_excluded_from_invoice_totals():
    result = report([], [doc(doctype="credit_note", taxable=50000, cgst=2500, sgst=2500),
                         doc(invoice_no="INV-2", taxable=100000, cgst=5000, sgst=5000)])
    summary = result["summary"]
    assert summary["gstr2b_credit_notes_deferred"] == 1
    assert summary["credit_note_totals_paise"] == {"taxable_value_paise": 50000, "cgst_paise": 2500,
                                                   "sgst_paise": 2500, "igst_paise": 0, "cess_paise": 0}
    # The invoice totals carry only the non-credit-note document.
    assert summary["reconciliation"]["gstr2b_side"]["totals_paise"]["taxable_value_paise"] == 100000
    assert summary["reconciliation"]["gstr2b_side"]["credit_notes_excluded_from_invoice_totals"] is True
    assert summary["reconciliation"]["gstr2b_side"]["all_documents_accounted"] is True


# ---------- FIX 3: unsupported/incomplete statement documents ----------
def test_missing_statement_gstin_is_flagged_not_matched():
    # A 2B document without a supplier GSTIN cannot form a match key: it is listed as a flagged, reviewable
    # record and never auto-matched, even when the invoice number matches a booked purchase.
    result = report([book(bill_no="INV-9")], [doc(gstin_value="", invoice_no="INV-9")])
    purchase = result["purchase_documents"][0]
    statement = result["gstr2b_documents"][0]
    assert purchase["status"] == "not_in_2b"
    assert statement["status"] == "unsupported_missing_gstin"
    assert statement["flags"] == ["supplier_gstin_missing"]
    assert statement["matched_purchase_id"] is None
    assert statement["supplier_gstin_valid"] is None
    summary = result["summary"]
    assert summary["gstr2b_populations"]["unsupported_missing_gstin"]["count"] == 1
    assert summary["reconciliation"]["gstr2b_side"]["balanced"] is True
    assert summary["reconciliation"]["gstr2b_side"]["monetary_balanced"] is True


def test_missing_gstin_field_is_listed_individually():
    # None and "" both mean "missing". Two such documents sharing an invoice number are listed separately:
    # without a GSTIN they are never matched to each other and never treated as duplicates.
    result = report([], [doc(gstin_value=None, invoice_no="INV-A"), doc(gstin_value="  ", invoice_no="INV-A")])
    assert [row["status"] for row in result["gstr2b_documents"]] == ["unsupported_missing_gstin",
                                                                     "unsupported_missing_gstin"]
    assert result["summary"]["gstr2b_populations"]["unsupported_missing_gstin"]["count"] == 2
    assert result["summary"]["reconciliation"]["gstr2b_side"]["balanced"] is True


@pytest.mark.parametrize("doctype", ["debit_note", "tax_invoice", "bill_of_supply"])
def test_unsupported_doctype_is_listed_never_matched(doctype):
    result = report([book(bill_no="INV-1")], [doc(doctype=doctype)])
    statement = result["gstr2b_documents"][0]
    assert statement["status"] == "unsupported_document_type"
    assert statement["doctype"] == doctype
    assert statement["matched_purchase_id"] is None
    # The books side is untouched: the purchase stays not_in_2b rather than silently matching.
    assert result["purchase_documents"][0]["status"] == "not_in_2b"
    summary = result["summary"]
    assert summary["gstr2b_unsupported_documents"] == 1
    assert "unsupported_document_type" not in summary["gstr2b_populations"]
    reconciliation = summary["reconciliation"]["gstr2b_side"]
    assert reconciliation["unsupported_documents_listed_separately"] == 1
    assert reconciliation["unsupported_documents_excluded_from_invoice_totals"] is True
    assert reconciliation["unsupported_documents_totals_paise"]["taxable_value_paise"] == 100000
    assert reconciliation["all_documents_accounted"] is True


def test_unsupported_doctype_takes_precedence_over_missing_gstin():
    result = report([], [doc(gstin_value="", doctype="debit_note")])
    statement = result["gstr2b_documents"][0]
    assert statement["status"] == "unsupported_document_type"
    assert statement["flags"] == ["supplier_gstin_missing"]
    assert statement["doctype"] == "debit_note"


# ---------- synthetic fixture sanity ----------
def test_fixture_shape_and_synthetic_gstins():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert fixture["_meta"]["statement_period"] == fixture["statement_period"] == "122026"
    assert len(fixture["documents"]) == 13
    for document in fixture["documents"]:
        assert set(document) == {"supplier_gstin", "invoice_no", "invoice_date", "taxable_value", "igst", "cgst",
                                 "sgst", "cess", "return_period", "doctype", "note"}
        assert gst_2b_match.gstin_format_valid(gst_2b_match.normalize_gstin(document["supplier_gstin"]))
        assert document["return_period"] == "122026" or document["invoice_no"] == "INV-1009"
        for field in ("taxable_value", "igst", "cgst", "sgst", "cess"):
            assert isinstance(document[field], int) and document[field] >= 0
        assert document["doctype"] in ("invoice", "credit_note")


# ---------- API end-to-end on a throw-away database ----------
SUPPLIERS = (
    (10, "SUP-G1-A", "Assam Supplies G1", G1, "18"),
    (11, "SUP-G1-B", "Assam Supplies G1 Duplicate Master", G1, "18"),   # second master, same GSTIN
    (12, "SUP-NOGSTIN", "Unregistered Supplier", None, "18"),
    (13, "SUP-G2", "Maharashtra Trader G2", G2, "27"),
)


def add_purchase(client, supplier_id, bill_no, bill_date, supply_type, taxable_paise, rate_bp, post=True):
    """Create (and by default review+post) one purchase through the real API. qty 1 unit at the taxable amount,
    so the posted heads are exactly the amounts given."""
    response = client.post("/api/purchases", json={
        "supplier_id": supplier_id, "bill_no": bill_no, "bill_date": bill_date,
        "supply_type": supply_type, "payment_mode": "cash",
        "lines": [{"item_id": 3, "qty_milli": 1000, "unit_cost": taxable_paise, "gst_rate_bp": rate_bp}]})
    assert response.status_code == 201, response.text
    purchase_id = response.json()["id"]
    if post:
        assert client.post(f"/api/purchases/{purchase_id}/review").status_code == 200
        assert client.post(f"/api/purchases/{purchase_id}/post").status_code == 200
    return purchase_id


@pytest.fixture()
def match_env(env):
    client, db = env
    for supplier_id, code, name, gstin_value, state_code in SUPPLIERS:
        run(db, "INSERT INTO suppliers(id, code, name, gstin, state_code) VALUES (?,?,?,?,?)",
            (supplier_id, code, name, gstin_value, state_code))
    purchases = {
        "p1": add_purchase(client, 10, "INV-1001", "2026-12-05", "intra", 1000000, 1800),   # clean match
        "p2": add_purchase(client, 10, "INV-1002", "2026-12-08", "intra", 500000, 1000),     # sgst discrepancy
        "p3": add_purchase(client, 10, "INV-1004", "2026-12-10", "intra", 200000, 1000),     # duplicate books
        "p4": add_purchase(client, 11, "INV-1004", "2026-12-10", "intra", 200000, 1000),     # duplicate books
        "p5": add_purchase(client, 10, "INV-1003", "2026-11-20", "intra", 600000, 1000),     # period difference
        "p6": add_purchase(client, 10, "INV-1010", "2026-12-18", "intra", 100000, 1000),     # 2B cess
        "p7": add_purchase(client, 10, "INV-1007", "2026-12-12", "intra", 300000, 1000, post=False),   # stays draft
        "p8": add_purchase(client, 10, "INV-1011", "2026-12-14", "intra", 700000, 1000),     # lower-case 2B GSTIN
        "p9": add_purchase(client, 12, "INV-1006", "2026-12-16", "intra", 80000, 1000),      # no supplier GSTIN
        "p10": add_purchase(client, 10, "INV-1005", "2026-12-17", "intra", 90000, 1000),     # not in 2B
        "p11": add_purchase(client, 13, "INV-1012", "2026-12-11", "inter", 400000, 1800),    # clean inter match
    }
    return client, db, purchases


def post_fixture(client):
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return client.post("/api/gst/gstr2b-match", json={"statement_period": fixture["statement_period"],
                                                      "documents": fixture["documents"]})


def test_full_match_report(match_env):
    client, db, purchases = match_env
    response = post_fixture(client)
    assert response.status_code == 200, response.text
    assert response.headers["X-Itc-Eligibility"] == "not-determined"
    assert response.headers["X-Filing-Readiness"] == "not_ready_to_file"
    result = response.json()
    assert result["report"] == "gstr2b_document_matching"
    assert result["statement_period"] == "122026"
    assert result["itc_eligibility"] == "not_determined"
    assert result["filing_readiness"] == "not_ready_to_file"

    purchase_status = {row["purchase_id"]: row["status"] for row in result["purchase_documents"]}
    assert purchase_status == {
        purchases["p1"]: "matched",
        purchases["p2"]: "discrepant",
        purchases["p3"]: "duplicate_in_books",
        purchases["p4"]: "duplicate_in_books",
        purchases["p5"]: "matched_period_difference",
        purchases["p6"]: "discrepant",
        purchases["p8"]: "matched",
        purchases["p9"]: "cannot_match_no_supplier_gstin",
        purchases["p10"]: "not_in_2b",
        purchases["p11"]: "matched",
    }
    # The draft purchase is never on the book side; its 2B document lands in not_in_books.
    assert purchases["p7"] not in purchase_status

    statement_status = {row["index"]: row["status"] for row in result["gstr2b_documents"]}
    assert statement_status == {
        0: "matched",                     # INV-1001
        1: "discrepant",                  # INV-1002 sgst off by 100 paise
        2: "matched_period_difference",   # INV-1003 reported in December, invoiced in November
        3: "held_duplicate_in_books",     # INV-1004
        4: "not_in_books",                # INV-1007 (books side is draft)
        5: "not_in_books",                # INV-1006 (books side has no supplier GSTIN)
        6: "credit_note_deferred",        # CDNR-1001
        7: "duplicate_in_2b",             # INV-1009 reported twice
        8: "duplicate_in_2b",             # INV-1009 reported twice
        9: "discrepant",                  # INV-1010 has cess the books do not carry
        10: "matched",                    # INV-1011 lower-case GSTIN
        11: "matched",                    # INV-1012 inter-state
        12: "not_in_books",               # INV-1013
    }

    summary = result["summary"]
    assert summary["purchase_documents"] == 10
    assert summary["gstr2b_invoice_documents"] == 12
    assert summary["gstr2b_credit_notes_deferred"] == 1
    assert summary["gstr2b_unsupported_documents"] == 0
    assert summary["purchase_status_counts"] == {
        "matched": 3, "matched_period_difference": 1, "discrepant": 2, "not_in_2b": 1,
        "duplicate_in_books": 2, "cannot_match_no_supplier_gstin": 1}
    assert summary["gstr2b_status_counts"] == {
        "matched": 3, "matched_period_difference": 1, "discrepant": 2, "not_in_books": 3,
        "duplicate_in_2b": 2, "held_duplicate_in_books": 1}

    # FIX 2: counts and integer-paise totals per population. Books side (P1+P8+P11 matched, P5 period
    # difference, P2+P6 discrepant, P10 not in 2B, P3+P4 duplicate books, P9 no supplier GSTIN).
    assert summary["purchase_populations"] == {
        "matched": {"count": 3, "taxable_paise": 2100000, "cgst_paise": 125000, "sgst_paise": 125000,
                    "igst_paise": 72000},
        "matched_period_difference": {"count": 1, "taxable_paise": 600000, "cgst_paise": 30000,
                                      "sgst_paise": 30000, "igst_paise": 0},
        "discrepant": {"count": 2, "taxable_paise": 600000, "cgst_paise": 30000, "sgst_paise": 30000,
                       "igst_paise": 0},
        "not_in_2b": {"count": 1, "taxable_paise": 90000, "cgst_paise": 4500, "sgst_paise": 4500,
                      "igst_paise": 0},
        "duplicate_in_books": {"count": 2, "taxable_paise": 400000, "cgst_paise": 20000, "sgst_paise": 20000,
                               "igst_paise": 0},
        "cannot_match_no_supplier_gstin": {"count": 1, "taxable_paise": 80000, "cgst_paise": 4000,
                                           "sgst_paise": 4000, "igst_paise": 0},
    }
    # 2B side: books and 2B amounts are shown separately where they differ (the discrepant population carries
    # the 2B amounts, e.g. the 24,900 sgst and the 1,000 cess the books do not have).
    assert summary["gstr2b_populations"] == {
        "matched": {"count": 3, "taxable_value_paise": 2100000, "cgst_paise": 125000, "sgst_paise": 125000,
                    "igst_paise": 72000, "cess_paise": 0},
        "matched_period_difference": {"count": 1, "taxable_value_paise": 600000, "cgst_paise": 30000,
                                      "sgst_paise": 30000, "igst_paise": 0, "cess_paise": 0},
        "discrepant": {"count": 2, "taxable_value_paise": 600000, "cgst_paise": 30000, "sgst_paise": 29900,
                       "igst_paise": 0, "cess_paise": 1000},
        "not_in_books": {"count": 3, "taxable_value_paise": 630000, "cgst_paise": 19000, "sgst_paise": 19000,
                         "igst_paise": 45000, "cess_paise": 0},
        "duplicate_in_2b": {"count": 2, "taxable_value_paise": 300000, "cgst_paise": 15000, "sgst_paise": 15000,
                            "igst_paise": 0, "cess_paise": 0},
        "held_duplicate_in_books": {"count": 1, "taxable_value_paise": 200000, "cgst_paise": 10000,
                                    "sgst_paise": 10000, "igst_paise": 0, "cess_paise": 0},
    }
    # Credit notes stay separate from the invoice totals.
    assert summary["credit_note_totals_paise"] == {"taxable_value_paise": 50000, "cgst_paise": 2500,
                                                   "sgst_paise": 2500, "igst_paise": 0, "cess_paise": 0}

    reconciliation = summary["reconciliation"]
    assert reconciliation["books_side"] == {
        "documents": 10, "accounted_in_populations": 10, "balanced": True,
        "totals_paise": {"taxable_paise": 3870000, "cgst_paise": 213500, "sgst_paise": 213500, "igst_paise": 72000},
        "population_totals_sum_paise": {"taxable_paise": 3870000, "cgst_paise": 213500, "sgst_paise": 213500,
                                        "igst_paise": 72000},
        "monetary_balanced": True,
    }
    assert reconciliation["gstr2b_side"] == {
        "documents_supplied": 13, "invoice_documents": 12, "accounted_in_populations": 12, "balanced": True,
        "totals_paise": {"taxable_value_paise": 4430000, "cgst_paise": 229000, "sgst_paise": 228900,
                         "igst_paise": 117000, "cess_paise": 1000},
        "population_totals_sum_paise": {"taxable_value_paise": 4430000, "cgst_paise": 229000, "sgst_paise": 228900,
                                        "igst_paise": 117000, "cess_paise": 1000},
        "monetary_balanced": True,
        "credit_notes_listed_separately": 1,
        "credit_notes_excluded_from_invoice_totals": True,
        "unsupported_documents_listed_separately": 0,
        "unsupported_documents_excluded_from_invoice_totals": True,
        "unsupported_documents_totals_paise": {"taxable_value_paise": 0, "cgst_paise": 0, "sgst_paise": 0,
                                               "igst_paise": 0, "cess_paise": 0},
        "all_documents_accounted": True,
    }
    assert reconciliation["pairing"] == {
        "matched": {"books": 3, "gstr2b": 3, "balanced": True},
        "matched_period_difference": {"books": 1, "gstr2b": 1, "balanced": True},
        "discrepant": {"books": 2, "gstr2b": 2, "balanced": True},
    }

    rows = by_purchase_id(result["purchase_documents"])
    assert rows[purchases["p2"]]["differences"] == [
        {"head": "sgst", "books_paise": 25000, "gstr2b_paise": 24900, "delta_paise": -100}]
    assert rows[purchases["p2"]]["period_match"] is True
    assert rows[purchases["p6"]]["differences"] == [
        {"head": "cess", "books_paise": 0, "gstr2b_paise": 1000, "delta_paise": 1000,
         "note": "books have no cess head"}]
    assert rows[purchases["p5"]]["period_match"] is False
    assert rows[purchases["p5"]]["expected_return_period"] == "112026"
    assert rows[purchases["p9"]]["flags"] == ["supplier_gstin_missing"]
    assert rows[purchases["p3"]]["duplicate_purchase_ids"] == [purchases["p4"]]


def test_match_writes_nothing(match_env):
    # Strengthened per the audit: compare the FULL CONTENT of every table the endpoint could possibly touch,
    # not just row counts. A read-only endpoint must leave every byte of every row unchanged.
    client, db, purchases = match_env
    tables = ("suppliers", "purchases", "purchase_lines", "journal_entries", "journal_lines",
              "stock_movements", "audit_log")

    def snapshot():
        return {table: q(db, f"SELECT * FROM {table}") for table in tables}

    before = snapshot()
    response = post_fixture(client)
    assert response.status_code == 200
    assert snapshot() == before


def test_empty_statement_lists_all_posted_purchases_not_in_2b(match_env):
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={"statement_period": "122026", "documents": []})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["gstr2b_documents"] == []
    # All 10 posted purchases are listed; drafts excluded. The two duplicate-book purchases and the
    # no-supplier-GSTIN purchase keep their own statuses and never become not_in_2b.
    summary = result["summary"]
    assert summary["purchase_status_counts"] == {"not_in_2b": 7, "duplicate_in_books": 2,
                                                 "cannot_match_no_supplier_gstin": 1}
    assert summary["purchase_populations"]["not_in_2b"] == {
        "count": 7, "taxable_paise": 3390000, "cgst_paise": 189500, "sgst_paise": 189500, "igst_paise": 72000}
    assert summary["purchase_populations"]["duplicate_in_books"] == {
        "count": 2, "taxable_paise": 400000, "cgst_paise": 20000, "sgst_paise": 20000, "igst_paise": 0}
    assert summary["purchase_populations"]["cannot_match_no_supplier_gstin"] == {
        "count": 1, "taxable_paise": 80000, "cgst_paise": 4000, "sgst_paise": 4000, "igst_paise": 0}
    reconciliation = summary["reconciliation"]
    assert reconciliation["books_side"]["balanced"] is True
    assert reconciliation["books_side"]["monetary_balanced"] is True
    assert reconciliation["books_side"]["totals_paise"] == {
        "taxable_paise": 3870000, "cgst_paise": 213500, "sgst_paise": 213500, "igst_paise": 72000}


def test_match_requires_login(match_env):
    client, db, purchases = match_env
    with client.anonymous():
        response = client.post("/api/gst/gstr2b-match", json={"statement_period": "122026", "documents": []})
    assert response.status_code == 401


def test_match_is_owner_manager_only(match_env):
    client, db, purchases = match_env
    with client.acting_as(2):                     # user 2 is the seeded cashier
        response = client.post("/api/gst/gstr2b-match", json={"statement_period": "122026", "documents": []})
    assert response.status_code == 403


@pytest.mark.parametrize("body", [
    {"documents": []},                                                     # statement_period missing
    {"statement_period": "2026-13", "documents": []},                       # not MMYYYY
    {"statement_period": "002026", "documents": []},                        # FIX 1: month 00
    {"statement_period": "132026", "documents": []},                        # FIX 1: month 13
    {"statement_period": "992026", "documents": []},                        # FIX 1: month 99
    {"statement_period": "122026", "documents": [{"supplier_gstin": G1, "invoice_no": "X", "taxable_value": 1,
                                                  "return_period": "122026", "unexpected": 1}]},   # extra field
    {"statement_period": "122026", "documents": [{"supplier_gstin": G1, "invoice_no": "X", "taxable_value": -1,
                                                  "return_period": "122026"}]},                     # negative
    {"statement_period": "122026", "documents": [{"supplier_gstin": G1, "invoice_no": "X", "taxable_value": 1,
                                                  "return_period": "2026-13"}]},                    # bad period
    {"statement_period": "122026", "documents": [{"supplier_gstin": G1, "invoice_no": "X", "taxable_value": 1,
                                                  "return_period": "002026"}]},                     # FIX 1: month 00
    {"statement_period": "122026", "documents": [{"supplier_gstin": G1, "invoice_no": "X", "taxable_value": 1,
                                                  "return_period": "132026"}]},                     # FIX 1: month 13
    {"statement_period": "122026", "documents": [{"supplier_gstin": G1, "invoice_no": "X", "taxable_value": 1,
                                                  "return_period": "992026"}]},                     # FIX 1: month 99
])
def test_match_rejects_bad_payloads(match_env, body):
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json=body)
    assert response.status_code == 422, response.text


# ---------- FIX 1: API period validation ----------
@pytest.mark.parametrize("period", ["012026", "092026", "102026", "122026"])
def test_api_accepts_valid_periods(match_env, period):
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": period,
        "documents": [{"supplier_gstin": G1, "invoice_no": "INV-1001", "taxable_value": 1000000,
                       "cgst": 90000, "sgst": 90000, "return_period": period}]})
    assert response.status_code == 200, response.text
    statement = response.json()["gstr2b_documents"][0]
    # 122026 matches the December invoice month; other valid months become matched_period_difference.
    assert statement["status"] in ("matched", "matched_period_difference")


# ---------- FIX 3: API policy for incomplete/unsupported statement documents ----------
def test_api_lists_missing_gstin_document_without_rejecting(match_env):
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": "122026",
        "documents": [{"supplier_gstin": "", "invoice_no": "INV-1001", "taxable_value": 1000000,
                       "cgst": 90000, "sgst": 90000, "return_period": "122026"}]})
    assert response.status_code == 200, response.text
    result = response.json()
    statement = result["gstr2b_documents"][0]
    assert statement["status"] == "unsupported_missing_gstin"
    assert statement["flags"] == ["supplier_gstin_missing"]
    assert statement["matched_purchase_id"] is None
    # The purchase it could never match stays not_in_2b.
    purchase = next(row for row in result["purchase_documents"] if row["purchase_id"] == purchases["p1"])
    assert purchase["status"] == "not_in_2b"


def test_api_missing_gstin_field_is_listed(match_env):
    # The field may be absent entirely: same policy as an empty string.
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": "122026",
        "documents": [{"invoice_no": "INV-X", "taxable_value": 1, "return_period": "122026"}]})
    assert response.status_code == 200, response.text
    statement = response.json()["gstr2b_documents"][0]
    assert statement["status"] == "unsupported_missing_gstin"
    assert statement["flags"] == ["supplier_gstin_missing"]


def test_api_lists_unsupported_doctype_without_rejecting(match_env):
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": "122026",
        "documents": [{"supplier_gstin": G1, "invoice_no": "INV-1001", "taxable_value": 1000000,
                       "cgst": 90000, "sgst": 90000, "return_period": "122026", "doctype": "debit_note"}]})
    assert response.status_code == 200, response.text
    result = response.json()
    statement = result["gstr2b_documents"][0]
    assert statement["status"] == "unsupported_document_type"
    assert statement["doctype"] == "debit_note"
    assert result["summary"]["gstr2b_unsupported_documents"] == 1
    purchase = next(row for row in result["purchase_documents"] if row["purchase_id"] == purchases["p1"])
    assert purchase["status"] == "not_in_2b"


def test_api_credit_note_stays_deferred_alongside_unsupported(match_env):
    # Credit notes keep their separate deferral even when unsupported documents are present.
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": "122026",
        "documents": [
            {"supplier_gstin": G1, "invoice_no": "CDNR-1", "taxable_value": 50000, "cgst": 2500, "sgst": 2500,
             "return_period": "122026", "doctype": "credit_note"},
            {"supplier_gstin": G1, "invoice_no": "DN-1", "taxable_value": 10000, "return_period": "122026",
             "doctype": "debit_note"},
        ]})
    assert response.status_code == 200, response.text
    result = response.json()
    statuses = {row["invoice_no"]: row["status"] for row in result["gstr2b_documents"]}
    assert statuses == {"CDNR-1": "credit_note_deferred", "DN-1": "unsupported_document_type"}
    assert result["summary"]["gstr2b_credit_notes_deferred"] == 1
    assert result["summary"]["gstr2b_unsupported_documents"] == 1
    assert result["summary"]["reconciliation"]["gstr2b_side"]["all_documents_accounted"] is True


# ---------- second-audit FIX 1: invalid GSTINs never match, end to end ----------
def test_api_invalid_gstin_documents_never_match(match_env):
    client, db, purchases = match_env
    # A supplier master with an invalid-format GSTIN, and a posted purchase under it, facing a 2B document
    # that carries the identical malformed string and the same invoice number.
    run(db, "INSERT INTO suppliers(id, code, name, gstin, state_code) VALUES (14,'SUP-BADGSTIN','Bad GSTIN "
            "Supplier','18xx','18')")
    bad_purchase = add_purchase(client, 14, "INV-1001", "2026-12-05", "intra", 1000000, 1800)
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": "122026",
        "documents": [{"supplier_gstin": "18xx", "invoice_no": "INV-1001", "taxable_value": 1000000,
                       "cgst": 90000, "sgst": 90000, "return_period": "122026"}]})
    assert response.status_code == 200, response.text
    result = response.json()
    purchase = next(row for row in result["purchase_documents"] if row["purchase_id"] == bad_purchase)
    statement = result["gstr2b_documents"][0]
    assert purchase["status"] == "cannot_match_invalid_gstin"
    assert statement["status"] == "unsupported_invalid_gstin"
    assert "gstin_format_invalid" in purchase["flags"]
    assert "gstin_format_invalid" in statement["flags"]
    assert purchase["matched_gstr2b_index"] is None
    assert statement["matched_purchase_id"] is None
    # The valid-GSTIN INV-1001 purchase in the same run is simply not in 2B under its own key.
    other = next(row for row in result["purchase_documents"] if row["purchase_id"] == purchases["p1"])
    assert other["status"] == "not_in_2b"


# ---------- second-audit FIX 2: blank doctype at the API ----------
@pytest.mark.parametrize("doctype", ["", "   ", None])
def test_api_blank_doctype_never_becomes_invoice(match_env, doctype):
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": "122026",
        "documents": [{"supplier_gstin": G1, "invoice_no": "INV-1001", "taxable_value": 1000000,
                       "cgst": 90000, "sgst": 90000, "return_period": "122026", "doctype": doctype}]})
    assert response.status_code == 200, response.text
    result = response.json()
    statement = result["gstr2b_documents"][0]
    assert statement["status"] == "unsupported_document_type"
    purchase = next(row for row in result["purchase_documents"] if row["purchase_id"] == purchases["p1"])
    assert purchase["status"] == "not_in_2b"


def test_api_omitted_doctype_defaults_to_invoice(match_env):
    # Compatibility: existing callers that omit doctype entirely still get invoice behaviour.
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": "122026",
        "documents": [{"supplier_gstin": G1, "invoice_no": "INV-1001", "taxable_value": 1000000,
                       "cgst": 90000, "sgst": 90000, "return_period": "122026"}]})
    assert response.status_code == 200, response.text
    assert response.json()["gstr2b_documents"][0]["status"] == "matched"


# ---------- second-audit FIX 3: documented API whitespace normalisation ----------
def test_api_trims_whitespace_before_period_validation(match_env):
    # Documented behaviour: pydantic trims every string field BEFORE validation (" 122026\n" -> "122026");
    # the engine behind the endpoint trims nothing and would reject a padded period.
    client, db, purchases = match_env
    response = client.post("/api/gst/gstr2b-match", json={
        "statement_period": " 122026\n",
        "documents": [{"supplier_gstin": G1, "invoice_no": "INV-1001", "taxable_value": 1000000,
                       "cgst": 90000, "sgst": 90000, "return_period": " 122026 "}]})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["statement_period"] == "122026"
    assert result["gstr2b_documents"][0]["return_period"] == "122026"
    assert result["gstr2b_documents"][0]["status"] == "matched"
