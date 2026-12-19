"""Read-only GSTR-2B document matching against posted purchases (slice 04 sub-slice).

Scope and guarantees
--------------------
- This module is stateless and read-only: it never writes to the database and never talks
  to the portal. The GSTR-2B side is a normalized document list the caller supplies
  (portal downloads stay manual until the separately approved import/persistence slice).
- A GSTR-2B presence is NOT an ITC eligibility decision. Section 16(2) CGST Act allows
  credit only when every condition holds: a tax invoice (16(2)(a)), the supplier has
  furnished the invoice details and they were communicated to the recipient
  (16(2)(aa)), receipt of goods or services (16(2)(b)), the supplier's tax was actually
  paid (16(2)(c)), the 180-day payment rule, the section 38 restriction (16(2)(ba)) and
  the section 16(4) time limit. The owner-approved ITC policy does not exist yet, so
  every result carries ``itc_eligibility = "not_determined"`` and no figure here may be
  used as eligible ITC.
- Amounts are integer paise, compared head by head with no tolerance and no rounding.
- Normalization is deliberately conservative: a GSTIN is trimmed and upper-cased; an
  invoice number is trimmed, upper-cased and has internal whitespace collapsed. Punctuation
  and leading zeros stay significant, so a bookkeeping typo surfaces as two unmatched
  documents instead of a false match.
- A match key with more than one document on either side is never auto-matched: all
  affected documents are listed for review (duplicate_in_books / duplicate_in_2b and the
  matching "held" statuses on the opposite side).
- GSTR-2B credit note documents are listed with status ``credit_note_deferred``; matching
  them against purchase returns needs a separate approved design and is out of scope.
- Periods (first-audit FIX 1 + second-audit FIX 3): statement_period and every document
  return_period must be exactly six ASCII digits, MMYYYY with month 01-12, enforced with
  fullmatch. Anything else - 002026, 132026, 992026, padded values such as "122026\n" -
  is rejected with an actionable validation error. The engine trims nothing; the API layer
  trims whitespace on every string field before validation (documented on the endpoint and
  in docs/GST_SLICE_2B_MATCH_DESIGN.md).
- Incomplete/unsupported documents (first-audit FIX 3 + second-audit FIX 1/2, documented in
  docs/GST_SLICE_2B_MATCH_DESIGN.md section 3):
  * missing supplier GSTIN -> listed with status ``unsupported_missing_gstin`` (books side:
    ``cannot_match_no_supplier_gstin``); flagged, reviewable, never matched, never silently
    discarded;
  * invalid-format GSTIN -> NEVER auto-matched, even when both sides carry the identical
    string; books side ``cannot_match_invalid_gstin``, 2B side ``unsupported_invalid_gstin``;
    both keep the ``gstin_format_invalid`` flag and carry no matched cross-references;
  * doctype: a genuinely omitted doctype defaults to invoice (compatibility); an explicitly
    empty, whitespace-only or null doctype is blank - it never becomes invoice and is listed
    ``unsupported_document_type``, which takes precedence over a missing GSTIN;
  * structurally malformed input (missing invoice number, bad period, negative or
    non-integer amounts, bad dates) -> rejected with an actionable validation error.
- Reconciliation accounting: invoice documents with a missing or invalid GSTIN remain invoice
  documents - they are included in the invoice populations and monetary totals and counted
  exactly once; they simply never match. Credit notes and unsupported-doctype documents are
  listed separately and excluded from the invoice populations and totals. The summary
  reconciles every supplied document exactly once.
"""
import re
from collections import defaultdict
from datetime import date

from app.services.errors import ServiceError

NOTICE = ("Read-only reconciliation of posted purchases against a caller-supplied GSTR-2B document list. "
          "Nothing is written to the database, nothing is filed or uploaded, and nothing here is tax advice.")
ITC_NOTICE = ("A GSTR-2B match is a document-level reconciliation result only. Presence in GSTR-2B is one condition "
              "of section 16(2) CGST Act (read with section 16(2)(aa)); it never by itself establishes input tax "
              "credit eligibility. Eligibility also depends on possession of a tax invoice, receipt of goods or "
              "services, the supplier's actual payment of tax, the 180-day payment rule, the section 38 restriction "
              "and the section 16(4) time limit, and on the owner-approved ITC policy, which is not approved yet. "
              "This report therefore never infers eligibility from a match.")
ITC_ELIGIBILITY = "not_determined"
FILING_READINESS = "not_ready_to_file"

GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
# MMYYYY with a real month: 01-12 only, exactly six ASCII digits. Always use .fullmatch() on this pattern,
# never .match(): Python's $ also matches before a trailing newline, which would accept "122026\n".
PERIOD_PATTERN = re.compile(r"(0[1-9]|1[0-2])[0-9]{4}")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

HEADS = ("taxable", "cgst", "sgst", "igst")
BOOK_AMOUNT_FIELDS = {"taxable": "taxable", "cgst": "cgst", "sgst": "sgst", "igst": "igst"}
GSTR2B_AMOUNT_FIELDS = {"taxable": "taxable_value", "cgst": "cgst", "sgst": "sgst", "igst": "igst"}

MATCHED = "matched"
MATCHED_PERIOD_DIFFERENCE = "matched_period_difference"
DISCREPANT = "discrepant"
NOT_IN_2B = "not_in_2b"
NOT_IN_BOOKS = "not_in_books"
DUPLICATE_IN_BOOKS = "duplicate_in_books"
DUPLICATE_IN_2B = "duplicate_in_2b"
HELD_DUPLICATE_IN_BOOKS = "held_duplicate_in_books"
HELD_DUPLICATE_IN_2B = "held_duplicate_in_2b"
CREDIT_NOTE_DEFERRED = "credit_note_deferred"
NO_SUPPLIER_GSTIN = "cannot_match_no_supplier_gstin"
# Second-audit FIX 1: an invalid-format GSTIN never matches, even when both sides carry the identical string.
# Such documents get an explicit review/held status on their own side and keep the gstin_format_invalid flag.
CANNOT_MATCH_INVALID_GSTIN = "cannot_match_invalid_gstin"
UNSUPPORTED_INVALID_GSTIN = "unsupported_invalid_gstin"
# Incomplete/unsupported statement documents: listed for review, never matched, never silently discarded.
# unsupported_missing_gstin and unsupported_invalid_gstin are still invoice documents: they stay in the
# invoice populations and monetary totals. unsupported_document_type and credit notes are listed separately
# and excluded from the invoice populations and totals.
UNSUPPORTED_MISSING_GSTIN = "unsupported_missing_gstin"
UNSUPPORTED_DOCUMENT_TYPE = "unsupported_document_type"

PURCHASE_STATUS_ORDER = (MATCHED, MATCHED_PERIOD_DIFFERENCE, DISCREPANT, NOT_IN_2B,
                         DUPLICATE_IN_BOOKS, HELD_DUPLICATE_IN_2B, NO_SUPPLIER_GSTIN,
                         CANNOT_MATCH_INVALID_GSTIN)
GSTR2B_STATUS_ORDER = (MATCHED, MATCHED_PERIOD_DIFFERENCE, DISCREPANT, NOT_IN_BOOKS,
                       DUPLICATE_IN_2B, HELD_DUPLICATE_IN_BOOKS,
                       UNSUPPORTED_MISSING_GSTIN, UNSUPPORTED_INVALID_GSTIN, UNSUPPORTED_DOCUMENT_TYPE)

BOOK_TOTAL_FIELDS = ("taxable_paise", "cgst_paise", "sgst_paise", "igst_paise")
GSTR2B_TOTAL_FIELDS = ("taxable_value_paise", "cgst_paise", "sgst_paise", "igst_paise", "cess_paise")

FLAG_GSTIN_MISSING = "supplier_gstin_missing"
FLAG_GSTIN_FORMAT = "gstin_format_invalid"
FLAG_DUPLICATE_IN_2B = "duplicate_in_2b"

NORMALIZATION_NOTES = {
    "gstin": "trimmed and upper-cased, nothing else changed; the format is flagged, never rejected",
    "invoice_no": "trimmed, upper-cased, internal whitespace collapsed; punctuation and leading zeros are significant",
    "amounts": "integer paise compared head by head (taxable, cgst, sgst, igst, plus 2B cess); no tolerance, no rounding",
    "period": "books expected return period = MMYYYY of the purchase bill_date, compared with the 2B return period "
              "the supplier reported the invoice in",
    "duplicate_policy": "a match key with more than one document on either side is never auto-matched; all affected "
                        "documents are listed for review",
}
DEFERRED = {
    "credit_note_matching": "GSTR-2B credit note documents are listed with status credit_note_deferred; matching them "
                            "against purchase returns needs a separate approved design",
    "unsupported_documents": "statement documents with a missing supplier GSTIN (unsupported_missing_gstin) or an "
                             "invalid-format GSTIN (unsupported_invalid_gstin) remain in the invoice populations and "
                             "totals but are never matched; documents with an unsupported or blank doctype "
                             "(unsupported_document_type) are listed separately and excluded from the invoice "
                             "populations and totals",
    "itc_policy": "blocked pending an owner-approved tax policy; no figure in this slice may be used as eligible ITC",
    "gstr2b_import_persistence": "blocked pending an owner-approved migration for a GSTR-2B import table; this slice "
                                 "matches a supplied list and stores nothing",
    "gstr3b_itc_figures": "GSTR-3B Table 4 ITC figures must come from a reconciled source only; they are out of scope "
                          "for this slice",
}


def normalize_gstin(value):
    """Trim and upper-case a GSTIN. None/blank becomes None; nothing else is changed."""
    if value is None:
        return None
    text = str(value).strip().upper()
    return text or None


def normalize_invoice_no(value):
    """Trim, upper-case and collapse internal whitespace of an invoice number. Punctuation and leading zeros stay."""
    return " ".join(str(value).split()).upper()


def gstin_format_valid(normalized_gstin):
    """True when the normalized GSTIN has the standard 15-character shape. The check digit is not validated.
    Second-audit FIX 1: an invalid format now blocks matching entirely - such documents are held for review
    instead of matched. fullmatch is used so no trailing-newline loophole exists."""
    return bool(GSTIN_PATTERN.fullmatch(normalized_gstin or ""))


def _doctype_of(raw):
    """Second-audit FIX 2: a genuinely omitted doctype defaults to invoice (compatibility with existing
    callers). An explicitly empty, whitespace-only or null doctype is blank: it never becomes invoice and is
    listed unsupported_document_type. The trimmed value is what the row shows for review."""
    if "doctype" not in raw:
        return "invoice"
    value = raw["doctype"]
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value.strip()


def period_of_bill_date(bill_date):
    """The return period (MMYYYY) a document dated on bill_date would be expected to be reported in."""
    return bill_date[5:7] + bill_date[:4]


def _valid_date(value):
    if not isinstance(value, str) or not DATE_PATTERN.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _paise(value, field, where):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ServiceError(400, f"{where}: {field} must be an integer number of paise")
    if value < 0:
        raise ServiceError(400, f"{where}: {field} cannot be negative")
    return value


def _validated_book(raw, position):
    where = f"purchase document {position}"
    bill_no = str(raw.get("bill_no") or "").strip()
    if not bill_no:
        raise ServiceError(400, f"{where}: bill_no is required")
    bill_date = str(raw.get("bill_date") or "")
    if not _valid_date(bill_date):
        raise ServiceError(400, f"{where}: bill_date must be a real YYYY-MM-DD date")
    purchase_id = raw.get("purchase_id")
    if isinstance(purchase_id, bool) or not isinstance(purchase_id, int) or purchase_id < 1:
        raise ServiceError(400, f"{where}: purchase_id must be a positive integer")
    amounts = {head: _paise(raw.get(field), field, where) for head, field in BOOK_AMOUNT_FIELDS.items()}
    return {
        "purchase_id": purchase_id,
        "supplier_id": raw.get("supplier_id"),
        "supplier_code": str(raw.get("supplier_code") or ""),
        "supplier_name": str(raw.get("supplier_name") or ""),
        "supplier_gstin": raw.get("supplier_gstin"),
        "supplier_gstin_normalized": normalize_gstin(raw.get("supplier_gstin")),
        "bill_no": bill_no,
        "bill_no_normalized": normalize_invoice_no(bill_no),
        "bill_date": bill_date,
        "total": _paise(raw.get("total"), "total", where),
        **amounts,
    }


def _validated_gstr2b(raw, position):
    # Policy (first-audit FIX 3 + second-audit FIX 1/2): a missing supplier GSTIN, an invalid-format GSTIN or a
    # blank/unsupported doctype is NOT rejected here. Those documents are listed as flagged, reviewable records
    # (unsupported_missing_gstin / unsupported_invalid_gstin / unsupported_document_type), never matched and
    # never silently discarded. Only structurally malformed input is rejected, with an actionable error.
    # Second-audit FIX 3: periods are validated exactly as supplied - six ASCII digits, MMYYYY, month 01-12,
    # via fullmatch. The engine trims nothing; a padded value such as "122026\n" is rejected. The API layer
    # trims whitespace before it reaches the engine (documented on the endpoint and in the design doc).
    where = f"GSTR-2B document {position}"
    gstin_raw = str(raw.get("supplier_gstin") or "").strip()
    invoice_no = str(raw.get("invoice_no") or "").strip()
    if not invoice_no:
        raise ServiceError(400, f"{where}: invoice_no is required; a document without an invoice number cannot be "
                                f"reviewed or matched, so the statement must be corrected before import")
    return_period = raw.get("return_period")
    if not isinstance(return_period, str) or not PERIOD_PATTERN.fullmatch(return_period):
        raise ServiceError(400, f"{where}: return_period must be exactly six ASCII digits, MMYYYY with month "
                                f"01-12, with no surrounding whitespace (got {return_period!r})")
    doctype = _doctype_of(raw)
    invoice_date = raw.get("invoice_date")
    if invoice_date is not None:
        invoice_date = str(invoice_date)
        if not _valid_date(invoice_date):
            raise ServiceError(400, f"{where}: invoice_date must be a real YYYY-MM-DD date or null")
    amounts = {head: _paise(raw.get(GSTR2B_AMOUNT_FIELDS[head]), GSTR2B_AMOUNT_FIELDS[head], where) for head in HEADS}
    note = raw.get("note")
    return {
        "index": position,
        "supplier_gstin": gstin_raw,
        "supplier_gstin_normalized": normalize_gstin(gstin_raw),
        "invoice_no": invoice_no,
        "invoice_no_normalized": normalize_invoice_no(invoice_no),
        "invoice_date": invoice_date,
        "return_period": return_period,
        "doctype": doctype,
        "note": str(note) if note is not None else None,
        "cess": _paise(raw.get("cess", 0), "cess", where),
        **amounts,
    }


def load_posted_purchases(db):
    """Read-only book side: every posted purchase with its supplier's current master GSTIN. Drafts are excluded."""
    return db.all(
        "SELECT p.id AS purchase_id, p.supplier_id, s.code AS supplier_code, s.name AS supplier_name, "
        "s.gstin AS supplier_gstin, p.bill_no, p.bill_date, p.taxable, p.cgst, p.sgst, p.igst, p.total "
        "FROM purchases p JOIN suppliers s ON s.id = p.supplier_id "
        "WHERE p.status = 'posted' ORDER BY p.id"
    )


def _book_row(b):
    gstin_normalized = b["supplier_gstin_normalized"]
    flags = []
    if gstin_normalized is None:
        flags.append(FLAG_GSTIN_MISSING)
    elif not gstin_format_valid(gstin_normalized):
        flags.append(FLAG_GSTIN_FORMAT)
    return {
        "purchase_id": b["purchase_id"], "supplier_id": b["supplier_id"],
        "supplier_code": b["supplier_code"], "supplier_name": b["supplier_name"],
        "supplier_gstin": b["supplier_gstin"], "supplier_gstin_normalized": gstin_normalized,
        "supplier_gstin_valid": None if gstin_normalized is None else gstin_format_valid(gstin_normalized),
        "bill_no": b["bill_no"], "bill_date": b["bill_date"],
        "expected_return_period": period_of_bill_date(b["bill_date"]),
        "taxable_paise": b["taxable"], "cgst_paise": b["cgst"], "sgst_paise": b["sgst"],
        "igst_paise": b["igst"], "total_paise": b["total"],
        "status": None, "matched_gstr2b_index": None, "matched_gstr2b_invoice_no": None,
        "period_match": None, "differences": [], "invoice_date_mismatch": False, "flags": flags,
    }


def _statement_row(d):
    flags = []
    gstin_normalized = d["supplier_gstin_normalized"]
    if gstin_normalized is None:
        flags.append(FLAG_GSTIN_MISSING)
    elif not gstin_format_valid(gstin_normalized):
        flags.append(FLAG_GSTIN_FORMAT)
    return {
        "index": d["index"], "supplier_gstin": d["supplier_gstin"],
        "supplier_gstin_normalized": gstin_normalized,
        "supplier_gstin_valid": None if gstin_normalized is None else gstin_format_valid(gstin_normalized),
        "invoice_no": d["invoice_no"], "invoice_date": d["invoice_date"],
        "return_period": d["return_period"], "doctype": d["doctype"], "note": d["note"],
        "taxable_value_paise": d["taxable"], "cgst_paise": d["cgst"], "sgst_paise": d["sgst"],
        "igst_paise": d["igst"], "cess_paise": d["cess"],
        "status": None, "matched_purchase_id": None, "matched_purchase_bill_no": None,
        "period_match": None, "differences": [], "invoice_date_mismatch": False, "flags": flags,
    }


def _compare_pair(b, d, purchase_rows, statement_rows):
    """One booked purchase against one 2B invoice document with the same (GSTIN, invoice number) key."""
    differences = []
    for head in HEADS:
        book_value = b[head]
        doc_value = d[head]
        if book_value != doc_value:
            differences.append({"head": head, "books_paise": book_value, "gstr2b_paise": doc_value,
                                "delta_paise": doc_value - book_value})
    if d["cess"] > 0:
        # The books have no cess head at all, so any 2B cess is a difference to review.
        differences.append({"head": "cess", "books_paise": 0, "gstr2b_paise": d["cess"], "delta_paise": d["cess"],
                            "note": "books have no cess head"})
    expected_period = period_of_bill_date(b["bill_date"])
    period_match = expected_period == d["return_period"]
    date_mismatch = d["invoice_date"] is not None and d["invoice_date"] != b["bill_date"]
    if differences:
        status = DISCREPANT
    elif not period_match:
        # Amounts agree; the supplier reported the invoice in a different return period than the books' invoice month.
        status = MATCHED_PERIOD_DIFFERENCE
    else:
        status = MATCHED
    book_row, doc_row = _book_row(b), _statement_row(d)
    for row in (book_row, doc_row):
        row["status"] = status
        row["differences"] = differences
        row["period_match"] = period_match
        row["invoice_date_mismatch"] = date_mismatch
    book_row["matched_gstr2b_index"] = d["index"]
    book_row["matched_gstr2b_invoice_no"] = d["invoice_no"]
    doc_row["matched_purchase_id"] = b["purchase_id"]
    doc_row["matched_purchase_bill_no"] = b["bill_no"]
    purchase_rows.append(book_row)
    statement_rows.append(doc_row)


def _status_counts(rows, order):
    counts = {}
    for status in order:
        present = sum(1 for row in rows if row["status"] == status)
        if present:
            counts[status] = present
    return counts


def _populations(rows, status_order, total_fields):
    """Per-status populations with integer-paise totals, for the monetary reconciliation (audit FIX 2)."""
    populations = {}
    for status in status_order:
        group = [row for row in rows if row["status"] == status]
        if not group:
            continue
        entry = {"count": len(group)}
        for field in total_fields:
            entry[field] = sum(row[field] for row in group)
        populations[status] = entry
    return populations


def _totals(rows, total_fields):
    return {field: sum(row[field] for row in rows) for field in total_fields}


def match(book_documents, gstr2b_documents, statement_period):
    """Match posted purchase documents against a normalized GSTR-2B document list. Pure and deterministic:
    no database, no clock, no randomness. ``statement_period`` is the MMYYYY GSTR-2B statement period (month
    01-12), echoed back for traceability. Returns the reconciliation report described in the module docstring."""
    if not isinstance(statement_period, str) or not PERIOD_PATTERN.fullmatch(statement_period):
        raise ServiceError(400, "statement_period must be exactly six ASCII digits, MMYYYY with month 01-12, "
                                "with no surrounding whitespace")
    books = [_validated_book(raw, position) for position, raw in enumerate(book_documents)]
    statements = [_validated_gstr2b(raw, position) for position, raw in enumerate(gstr2b_documents)]
    invoice_docs = [d for d in statements if d["doctype"] == "invoice"]
    credit_docs = [d for d in statements if d["doctype"] == "credit_note"]
    unsupported_docs = [d for d in statements if d["doctype"] not in ("invoice", "credit_note")]

    book_by_key, statement_by_key = defaultdict(list), defaultdict(list)
    for b in books:
        # Second-audit FIX 1: only a VALID-format GSTIN can form a match key. A missing or invalid GSTIN means
        # no key: the document is listed below with its own review/held status and is never auto-matched.
        if b["supplier_gstin_normalized"] is not None and gstin_format_valid(b["supplier_gstin_normalized"]):
            book_by_key[(b["supplier_gstin_normalized"], b["bill_no_normalized"])].append(b)
    for d in invoice_docs:
        if d["supplier_gstin_normalized"] is not None and gstin_format_valid(d["supplier_gstin_normalized"]):
            statement_by_key[(d["supplier_gstin_normalized"], d["invoice_no_normalized"])].append(d)

    purchase_rows, statement_rows = [], []
    for key in sorted(set(book_by_key) | set(statement_by_key)):
        group_books = book_by_key.get(key, [])
        group_docs = statement_by_key.get(key, [])
        if len(group_books) > 1:
            # The books hold the same supplier invoice more than once (e.g. two supplier masters sharing one GSTIN).
            for b in group_books:
                row = _book_row(b)
                row["status"] = DUPLICATE_IN_BOOKS
                row["duplicate_purchase_ids"] = [other["purchase_id"] for other in group_books if other is not b]
                purchase_rows.append(row)
            for d in group_docs:
                row = _statement_row(d)
                row["status"] = HELD_DUPLICATE_IN_BOOKS
                row["duplicate_purchase_ids"] = [b["purchase_id"] for b in group_books]
                if len(group_docs) > 1:
                    row["flags"].append(FLAG_DUPLICATE_IN_2B)
                statement_rows.append(row)
        elif len(group_docs) > 1:
            # The supplier reported the same invoice more than once; nothing on either side is auto-matched.
            if group_books:
                row = _book_row(group_books[0])
                row["status"] = HELD_DUPLICATE_IN_2B
                row["duplicate_gstr2b_indexes"] = [d["index"] for d in group_docs]
                purchase_rows.append(row)
            for d in group_docs:
                row = _statement_row(d)
                row["status"] = DUPLICATE_IN_2B
                row["duplicate_gstr2b_indexes"] = [other["index"] for other in group_docs if other is not d]
                statement_rows.append(row)
        elif len(group_books) == 1:
            if group_docs:
                _compare_pair(group_books[0], group_docs[0], purchase_rows, statement_rows)
            else:
                row = _book_row(group_books[0])
                row["status"] = NOT_IN_2B
                purchase_rows.append(row)
        elif group_docs:
            for d in group_docs:
                row = _statement_row(d)
                row["status"] = NOT_IN_BOOKS
                statement_rows.append(row)
    for b in books:
        if b["supplier_gstin_normalized"] is None:
            row = _book_row(b)
            row["status"] = NO_SUPPLIER_GSTIN
            purchase_rows.append(row)
        elif not gstin_format_valid(b["supplier_gstin_normalized"]):
            # Second-audit FIX 1: invalid-format GSTIN -> explicit review/held status, no cross-reference,
            # even when the 2B side carries the identical string.
            row = _book_row(b)
            row["status"] = CANNOT_MATCH_INVALID_GSTIN
            purchase_rows.append(row)
    for d in credit_docs:
        row = _statement_row(d)
        row["status"] = CREDIT_NOTE_DEFERRED
        statement_rows.append(row)
    # Incomplete statement documents are listed as flagged, reviewable records: never matched, never silently
    # discarded. A missing or invalid GSTIN does NOT remove a document from the invoice populations (it is
    # still an invoice document, counted exactly once); only unsupported doctypes and credit notes are set
    # aside separately below.
    for d in invoice_docs:
        if d["supplier_gstin_normalized"] is None:
            row = _statement_row(d)
            row["status"] = UNSUPPORTED_MISSING_GSTIN
            statement_rows.append(row)
        elif not gstin_format_valid(d["supplier_gstin_normalized"]):
            row = _statement_row(d)
            row["status"] = UNSUPPORTED_INVALID_GSTIN
            statement_rows.append(row)
    for d in unsupported_docs:
        row = _statement_row(d)
        row["status"] = UNSUPPORTED_DOCUMENT_TYPE
        statement_rows.append(row)

    purchase_rows.sort(key=lambda row: row["purchase_id"])
    statement_rows.sort(key=lambda row: row["index"])

    # FIX 2 (first audit): population and monetary reconciliation. Every booked purchase is counted exactly
    # once on the books side; every doctype="invoice" statement document exactly once on the 2B side - including
    # invoice documents with a missing or invalid GSTIN, which remain in the invoice populations and totals
    # (they simply never match). Credit notes and unsupported-doctype documents are listed separately and
    # excluded from the invoice populations and totals, so matched and duplicate documents are never
    # double-counted.
    purchase_status_counts = _status_counts(purchase_rows, PURCHASE_STATUS_ORDER)
    gstr2b_status_counts = _status_counts(statement_rows, GSTR2B_STATUS_ORDER)
    invoice_statement_rows = [row for row in statement_rows if row["doctype"] == "invoice"]
    purchase_populations = _populations(purchase_rows, PURCHASE_STATUS_ORDER, BOOK_TOTAL_FIELDS)
    gstr2b_populations = _populations(invoice_statement_rows, GSTR2B_STATUS_ORDER, GSTR2B_TOTAL_FIELDS)
    books_totals = _totals(purchase_rows, BOOK_TOTAL_FIELDS)
    gstr2b_invoice_totals = _totals(invoice_statement_rows, GSTR2B_TOTAL_FIELDS)
    credit_note_rows = [row for row in statement_rows if row["status"] == CREDIT_NOTE_DEFERRED]
    unsupported_rows = [row for row in statement_rows if row["status"] == UNSUPPORTED_DOCUMENT_TYPE]
    credit_note_totals = _totals(credit_note_rows, GSTR2B_TOTAL_FIELDS)
    unsupported_totals = _totals(unsupported_rows, GSTR2B_TOTAL_FIELDS)
    books_population_sums = {field: sum(pop[field] for pop in purchase_populations.values())
                             for field in BOOK_TOTAL_FIELDS}
    gstr2b_population_sums = {field: sum(pop[field] for pop in gstr2b_populations.values())
                              for field in GSTR2B_TOTAL_FIELDS}
    purchase_counted = sum(pop["count"] for pop in purchase_populations.values())
    gstr2b_counted = sum(pop["count"] for pop in gstr2b_populations.values())
    pairing = {}
    for status in (MATCHED, MATCHED_PERIOD_DIFFERENCE, DISCREPANT):
        books_count = purchase_status_counts.get(status, 0)
        gstr2b_count = gstr2b_status_counts.get(status, 0)
        pairing[status] = {"books": books_count, "gstr2b": gstr2b_count, "balanced": books_count == gstr2b_count}
    return {
        "report": "gstr2b_document_matching",
        "statement_period": statement_period,
        "itc_eligibility": ITC_ELIGIBILITY,
        "itc_notice": ITC_NOTICE,
        "filing_readiness": FILING_READINESS,
        "notice": NOTICE,
        "normalization": NORMALIZATION_NOTES,
        "purchase_documents": purchase_rows,
        "gstr2b_documents": statement_rows,
        "summary": {
            "purchase_documents": len(books),
            "gstr2b_invoice_documents": len(invoice_docs),
            "gstr2b_credit_notes_deferred": len(credit_docs),
            "gstr2b_unsupported_documents": len(unsupported_docs),
            "purchase_status_counts": purchase_status_counts,
            "gstr2b_status_counts": gstr2b_status_counts,
            "purchase_populations": purchase_populations,
            "gstr2b_populations": gstr2b_populations,
            "credit_note_totals_paise": credit_note_totals,
            "reconciliation": {
                "books_side": {
                    "documents": len(books),
                    "accounted_in_populations": purchase_counted,
                    "balanced": purchase_counted == len(books),
                    "totals_paise": books_totals,
                    "population_totals_sum_paise": books_population_sums,
                    "monetary_balanced": books_population_sums == books_totals,
                },
                "gstr2b_side": {
                    "documents_supplied": len(statements),
                    "invoice_documents": len(invoice_docs),
                    "accounted_in_populations": gstr2b_counted,
                    "balanced": gstr2b_counted == len(invoice_docs),
                    "totals_paise": gstr2b_invoice_totals,
                    "population_totals_sum_paise": gstr2b_population_sums,
                    "monetary_balanced": gstr2b_population_sums == gstr2b_invoice_totals,
                    "credit_notes_listed_separately": len(credit_docs),
                    "credit_notes_excluded_from_invoice_totals": True,
                    "unsupported_documents_listed_separately": len(unsupported_docs),
                    "unsupported_documents_excluded_from_invoice_totals": True,
                    "unsupported_documents_totals_paise": unsupported_totals,
                    "all_documents_accounted": len(invoice_docs) + len(credit_docs) + len(unsupported_docs)
                                               == len(statements),
                },
                "pairing": pairing,
            },
        },
        "deferred": DEFERRED,
    }
