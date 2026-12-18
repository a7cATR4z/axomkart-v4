"""Read-only Regular GST workings assembled from saved V4 documents and journals."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import re

from app.services import gst_reclass, gst_uqc, uqc_map
from app.services.errors import ServiceError

IST = timezone(timedelta(hours=5, minutes=30))   # fixed offset, same as ledger.py; no tzdata dependency on Windows
BRIDGE_CODES = ("1000", "1010", "1201", "1202", "1203", "2100", "2101", "2102", "2200")
GST_CODES = ("1201", "1202", "1203", "2100", "2101", "2102", "2200")
TAX_HEADS = {"1201": "cgst", "1202": "sgst", "1203": "igst",
             "2100": "cgst", "2101": "sgst", "2102": "igst"}
SETTLEMENT_TYPES = ("gst_setoff", "gst_setoff_reversal", "gst_payment")
DOCUMENT_TYPES = ("sale", "sales_return", "purchase", "purchase_return")
EXCEPTION_KEYS = ("type", "document_ref", "document_line_id", "source_type", "source_ref",
                  "journal_entry_id", "account_code", "head", "difference_paise",
                  "document_date", "journal_entry_date")
GAP_KEYS = ("gstin_exception_documents", "missing_hsn_lines", "unresolved_zero_rate_lines",
            "unresolved_zero_rate_documents", "document_journal_differences", "orphan_documents",
            "orphan_journals", "draft_purchases", "undated_drafts", "unclassified_ledger_movement")
READINESS_ORDER = ("gstin_exception_documents", "missing_hsn", "unresolved_zero_rate_lines",
                   "document_journal_differences", "orphan_documents_or_journals", "draft_purchases",
                   "unclassified_ledger_movement", "unresolved_gst_opening")

# P1G2 S2: HSN summary by (HSN, applied UQC, rate). Operational only: nothing here ever means "ready to file".
UQC_FLAG_ORDER = ("uqc_unmapped", "uqc_oth_chosen", "fractional_qty_count_uqc", "net_qty_zero", "net_qty_negative",
                  "mixed_uqc_same_hsn", "mapping_changed_in_period")
UQC_INFORMATIONAL_FLAGS = frozenset({"mixed_uqc_same_hsn"})
UQC_NOTICE = ("Operational only - NOT READY TO FILE. UQC codes are not verified against the live GSTR-1 UQC dropdown and the "
              "portal's quantity precision is not verified; quantities are shown to three decimals for operational review only.")


def format_milli_3dp(milli):
    """Operational three-decimal display of an integer milli quantity, using integer arithmetic only."""
    whole, fraction = divmod(abs(int(milli)), 1000)
    return f"{'-' if int(milli) < 0 else ''}{whole}.{fraction:03d}"


def _hsn_summary(db, lines, start, end):
    """Group B2C outward lines by (HSN, applied UQC, rate). The UQC is resolved from the effective-dated S1 mapping using the
    DOCUMENT date. Amounts are summed exactly as before; quantities are exact integer milli-units."""
    by_unit, _ignored, _total = uqc_map.load_rows(db)
    items = {row["id"]: (row["unit"], uqc_map.normalize_unit_key(row["unit"])) for row in db.all("SELECT id, unit FROM items")}
    fractional_units = {uqc_map.normalize_unit_key(row["unit"]) for row in db.all("SELECT unit FROM items WHERE allow_fraction = 1")}
    kinds = {entry["code"]: entry["proposed_kind"] for entry in gst_uqc.UQC_CODES}
    groups = {}
    for line in lines:
        hsn = line["hsn"] if line["hsn"] and str(line["hsn"]).strip() else None
        label, unit_key = items.get(line["item_id"], ("", ""))
        uqc = uqc_map.resolve(by_unit.get(unit_key, []), line["doc_date"])
        group = groups.setdefault((hsn, uqc, int(line["gst_rate_bp"])), {
            "taxable_paise": 0, "cgst_paise": 0, "sgst_paise": 0, "igst_paise": 0, "sale": 0, "ret": 0,
            "labels": set(), "unit_keys": set(), "fractional_line": False})
        for field in ("taxable", "cgst", "sgst", "igst"):
            group[field + "_paise"] += line[field]
        quantity = int(line["qty_milli"])
        group["sale" if line["sign"] > 0 else "ret"] += quantity
        if label:
            group["labels"].add(label)
        group["unit_keys"].add(unit_key)
        if quantity % 1000:
            group["fractional_line"] = True
    uqcs_by_hsn = defaultdict(set)
    for (hsn, uqc, _rate) in groups:
        if hsn is not None and uqc is not None:
            uqcs_by_hsn[hsn].add(uqc)
    rows = []
    for (hsn, uqc, rate), group in sorted(groups.items(), key=lambda item: (item[0][0] or "", item[0][1] or "", item[0][2])):
        net = group["sale"] - group["ret"]
        raised = set()
        if uqc is None:
            raised.add("uqc_unmapped")
        elif uqc == "OTH":
            raised.add("uqc_oth_chosen")
        if kinds.get(uqc) == "count" and (group["fractional_line"] or group["unit_keys"] & fractional_units):
            raised.add("fractional_qty_count_uqc")
        if net == 0:
            raised.add("net_qty_zero")
        elif net < 0:
            raised.add("net_qty_negative")
        if hsn is not None and len(uqcs_by_hsn[hsn]) > 1:
            raised.add("mixed_uqc_same_hsn")
        if any(start <= effective_from <= end for key in group["unit_keys"] for effective_from, _code in by_unit.get(key, [])):
            raised.add("mapping_changed_in_period")
        rows.append({
            "hsn": hsn, "gst_rate_bp": rate, "taxable_paise": group["taxable_paise"], "cgst_paise": group["cgst_paise"],
            "sgst_paise": group["sgst_paise"], "igst_paise": group["igst_paise"], "uqc": uqc,
            "mapping_status": "unmapped" if uqc is None else "mapped_oth" if uqc == "OTH" else "mapped",
            "unit_labels": sorted(group["labels"]), "sale_qty_milli": group["sale"], "return_qty_milli": group["ret"],
            "total_qty_milli": net, "total_qty_display_3dp_operational": format_milli_3dp(net),
            "review_flags": [flag for flag in UQC_FLAG_ORDER if flag in raised]})
    return rows


def _uqc_summary(rows):
    """Report-level UQC fields. There is deliberately no value that means ready."""
    unmapped = any("uqc_unmapped" in row["review_flags"] for row in rows)
    needs_review = [row for row in rows if set(row["review_flags"]) - UQC_INFORMATIONAL_FLAGS]
    other_review = any(set(row["review_flags"]) - UQC_INFORMATIONAL_FLAGS - {"uqc_unmapped"} for row in rows)
    return {"uqc_status": "unmapped_units" if unmapped else "operational_not_verified_for_filing",
            "review_required": len(needs_review),
            "uqc_readiness_reasons": (["unmapped_unit"] if unmapped else []) + (["uqc_quantity_review"] if other_review else []),
            "uqc_notice": UQC_NOTICE,
            "hsn_quantity_label": "unmapped_units" if unmapped else "operational_unverified"}


def _period(period_type, period_key):
    if period_type not in ("month", "quarter") or not period_key:
        raise ServiceError(422, "A supported period_type and period_key are required")
    if period_type == "month":
        match = re.fullmatch(r"(\d{4})-(\d{2})", period_key)
        if not match:
            raise ServiceError(422, "Invalid month period key")
        year, month = map(int, match.groups())
        if not 1 <= year <= 9999 or not 1 <= month <= 12:
            raise ServiceError(422, "Invalid month period key")
        start = date(year, month, 1)
        end = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)) if not (year == 9999 and month == 12) else date.max
    else:
        match = re.fullmatch(r"(\d{4})-(\d{2})-Q([1-4])", period_key)
        if not match:
            raise ServiceError(422, "Invalid financial quarter key")
        year, next_suffix, quarter = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if year < 1 or year >= 9999 or next_suffix != (year + 1) % 100:
            raise ServiceError(422, "Invalid financial quarter key")
        start_year = year if quarter < 4 else year + 1
        start_month = 4 + (quarter - 1) * 3 if quarter < 4 else 1
        start = date(start_year, start_month, 1)
        end_month = start_month + 3      # first month after the quarter
        end_year = start_year + (1 if end_month > 12 else 0)
        end_month = (end_month - 1) % 12 + 1
        end = date(end_year, end_month, 1) - timedelta(days=1)
    today = datetime.now(IST).date()
    if start > today:
        raise ServiceError(422, "Future periods are not available")
    return start.isoformat(), end.isoformat()


def _rows_by_rate(lines):
    result = defaultdict(lambda: {"taxable_paise": 0, "cgst_paise": 0, "sgst_paise": 0,
                                  "igst_paise": 0, "document_ids": set()})
    for line in lines:
        row = result[int(line["gst_rate_bp"])]
        row["taxable_paise"] += int(line["taxable"])
        row["cgst_paise"] += int(line["cgst"])
        row["sgst_paise"] += int(line["sgst"])
        row["igst_paise"] += int(line["igst"])
        row["document_ids"].add(line["doc_key"])
    return [dict(gst_rate_bp=rate, taxable_paise=row["taxable_paise"],
                 cgst_paise=row["cgst_paise"], sgst_paise=row["sgst_paise"],
                 igst_paise=row["igst_paise"], document_count=len(row["document_ids"]))
            for rate, row in sorted(result.items())]


def _opening(db):
    entry = db.one("SELECT id, entry_date FROM journal_entries WHERE source_type='opening' "
                   "AND status='posted' ORDER BY id LIMIT 1")
    if entry is None:
        return {"status": "not_posted", "unresolved": True, "balances_by_account": {}}
    status_row = db.one("SELECT value FROM settings WHERE key='gst_opening_status'")
    status = status_row["value"] if status_row else "unresolved"
    if status != "verified":
        return {"status": "unresolved", "unresolved": True,
                "balances_by_account": {code: None for code in GST_CODES}}
    rows = db.all("SELECT a.code AS account_code, COALESCE(SUM(l.debit-l.credit),0) AS signed "
                  "FROM journal_lines l JOIN accounts a ON a.id=l.account_id "
                  "WHERE l.entry_id=:entry GROUP BY a.code", {"entry": entry["id"]})
    signed = {row["account_code"]: int(row["signed"]) for row in rows}
    return {"status": "verified", "unresolved": False,
            "balances_by_account": {code: signed.get(code, 0) for code in GST_CODES}}


def _load_documents(db):
    docs = []
    lines = []
    for row in db.all("SELECT b.id, b.invoice_no, substr(b.bill_at,1,10) AS doc_date, b.customer_id, "
                      "trim(COALESCE(CASE WHEN g.bill_id IS NULL THEN c.gstin ELSE g.recipient_gstin END,'')) AS gstin, g.bill_id IS NOT NULL AS snapshot, g.supply_type, ec.tax_class, bl.id AS line_id, bl.hsn, bl.gst_rate_bp, "
                      "bl.taxable, bl.cgst, bl.sgst, bl.igst, bl.item_id AS item_id, bl.qty_milli AS qty_milli FROM bills b "
                      "JOIN bill_lines bl ON bl.bill_id=b.id LEFT JOIN customers c ON c.id=b.customer_id "
                      "LEFT JOIN bill_gst g ON g.bill_id=b.id JOIN gst_effective_line_class ec ON ec.bill_line_id=bl.id "
                      "WHERE b.status='posted' ORDER BY b.id,bl.id"):
        key = ("sale", str(row["id"]))
        if not docs or docs[-1]["key"] != key:
            docs.append({"key": key, "source_type": "sale", "source_ref": key[1],
                         "document_ref": row["invoice_no"], "date": row["doc_date"],
                         "gstin": row["gstin"], "lines": [], "void": False})
        doc = docs[-1]
        line = {"line_id": row["line_id"], "hsn": row["hsn"], "gst_rate_bp": row["gst_rate_bp"],
                "taxable": int(row["taxable"]), "cgst": int(row["cgst"]), "sgst": int(row["sgst"]),
                "igst": int(row["igst"]), "doc_key": key, "item_id": row["item_id"], "qty_milli": int(row["qty_milli"]),
                "doc_date": row["doc_date"]}
        doc["lines"].append(line)
        lines.append(dict(line, gstin=row["gstin"], sign=1, snapshot=bool(row["snapshot"]),
                          supply_type=row["supply_type"], tax_class=row["tax_class"]))

    for row in db.all("SELECT r.id, r.bill_id, substr(r.return_at,1,10) AS doc_date, b.invoice_no, "
                      "trim(COALESCE(CASE WHEN g.bill_id IS NULL THEN c.gstin ELSE g.recipient_gstin END,'')) AS gstin, g.bill_id IS NOT NULL AS snapshot, g.supply_type, ec.tax_class, bl.hsn, bl.gst_rate_bp, "
                      "rl.id AS line_id, rl.taxable, rl.cgst, rl.sgst, rl.igst, rl.item_id AS item_id, rl.qty_milli AS qty_milli "
                      "FROM sales_returns r JOIN bills b ON b.id=r.bill_id "
                      "JOIN sales_return_lines rl ON rl.return_id=r.id "
                      "JOIN bill_lines bl ON bl.id=rl.bill_line_id LEFT JOIN customers c ON c.id=b.customer_id "
                      "LEFT JOIN bill_gst g ON g.bill_id=b.id JOIN gst_effective_line_class ec ON ec.bill_line_id=bl.id "
                      "WHERE r.status='posted' ORDER BY r.id,rl.id"):
        key = ("sales_return", str(row["id"]))
        if not docs or docs[-1]["key"] != key:
            docs.append({"key": key, "source_type": "sales_return", "source_ref": key[1],
                         "document_ref": f"RETURN-{row['id']}", "date": row["doc_date"],
                         "gstin": row["gstin"], "lines": [], "void": False})
        doc = docs[-1]
        line = {"line_id": row["line_id"], "hsn": row["hsn"], "gst_rate_bp": row["gst_rate_bp"],
                "taxable": -int(row["taxable"]), "cgst": -int(row["cgst"]), "sgst": -int(row["sgst"]),
                "igst": -int(row["igst"]), "doc_key": key, "item_id": row["item_id"], "qty_milli": int(row["qty_milli"]),
                "doc_date": row["doc_date"]}
        doc["lines"].append(line)
        lines.append(dict(line, gstin=row["gstin"], sign=-1, snapshot=bool(row["snapshot"]),
                          supply_type=row["supply_type"], tax_class=row["tax_class"]))

    for row in db.all("SELECT p.id, p.bill_no, p.bill_date AS doc_date, pl.id AS line_id, pl.hsn, "
                      "pl.gst_rate_bp, pl.taxable, pl.cgst, pl.sgst, pl.igst FROM purchases p "
                      "JOIN purchase_lines pl ON pl.purchase_id=p.id WHERE p.status='posted' ORDER BY p.id,pl.id"):
        key = ("purchase", str(row["id"]))
        if not docs or docs[-1]["key"] != key:
            docs.append({"key": key, "source_type": "purchase", "source_ref": key[1],
                         "document_ref": row["bill_no"], "date": row["doc_date"], "gstin": "",
                         "lines": [], "void": False})
        doc = docs[-1]
        line = {"line_id": row["line_id"], "hsn": row["hsn"], "gst_rate_bp": row["gst_rate_bp"],
                "taxable": int(row["taxable"]), "cgst": int(row["cgst"]), "sgst": int(row["sgst"]),
                "igst": int(row["igst"]), "doc_key": key}
        doc["lines"].append(line)

    for row in db.all("SELECT r.id, substr(r.return_at,1,10) AS doc_date, rl.id AS line_id, pl.hsn, "
                      "pl.gst_rate_bp, rl.taxable, rl.cgst, rl.sgst, rl.igst FROM purchase_returns r "
                      "JOIN purchase_return_lines rl ON rl.return_id=r.id "
                      "JOIN purchase_lines pl ON pl.id=rl.purchase_line_id "
                      "WHERE r.status='posted' ORDER BY r.id,rl.id"):
        key = ("purchase_return", str(row["id"]))
        if not docs or docs[-1]["key"] != key:
            docs.append({"key": key, "source_type": "purchase_return", "source_ref": key[1],
                         "document_ref": f"PURCHASE-RETURN-{row['id']}", "date": row["doc_date"],
                         "gstin": "", "lines": [], "void": False})
        doc = docs[-1]
        line = {"line_id": row["line_id"], "hsn": row["hsn"], "gst_rate_bp": row["gst_rate_bp"],
                "taxable": -int(row["taxable"]), "cgst": -int(row["cgst"]),
                "sgst": -int(row["sgst"]), "igst": -int(row["igst"]), "doc_key": key}
        doc["lines"].append(line)

    void_rows = db.all("SELECT r.id FROM sales_returns r JOIN bill_voids v ON v.bill_id=r.bill_id "
                       "WHERE r.status='posted'")
    void_ids = {str(row["id"]) for row in void_rows}
    for doc in docs:
        if doc["source_type"] == "sales_return" and doc["source_ref"] in void_ids:
            doc["void"] = True
    return docs, lines


def _expected_tax(doc):
    result = defaultdict(int)
    for line in doc["lines"]:
        if doc["source_type"] in ("sale", "sales_return"):
            for code, value in (("2100", line["cgst"]), ("2101", line["sgst"]), ("2102", line["igst"])):
                result[code] -= value
        else:
            for code, value in (("1201", line["cgst"]), ("1202", line["sgst"]), ("1203", line["igst"])):
                result[code] += value
    return result


def _journal_map(db):
    rows = db.all("SELECT e.id AS journal_entry_id,e.source_type,e.source_ref,e.entry_date, "
                  "tax.account_code,COALESCE(tax.debit,0) AS debit,COALESCE(tax.credit,0) AS credit "
                  "FROM journal_entries e LEFT JOIN (SELECT l.entry_id,a.code AS account_code, "
                  "SUM(l.debit) AS debit,SUM(l.credit) AS credit FROM journal_lines l "
                  "JOIN accounts a ON a.id=l.account_id WHERE a.code IN "
                  "('1201','1202','1203','2100','2101','2102','2200') GROUP BY l.entry_id,a.code) tax "
                  "ON tax.entry_id=e.id WHERE e.status='posted' AND e.source_type IN "
                  "('sale','sales_return','purchase','purchase_return') ORDER BY e.id,tax.account_code")
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["source_type"], str(row["source_ref"]))].append(row)
    return grouped, rows


def _exception(kind, doc=None, journal=None, *, account=None, difference=0, line_id=None, head=None):
    return {"type": kind, "document_ref": doc["document_ref"] if doc else None,
            "document_line_id": line_id, "source_type": (doc["source_type"] if doc else journal["source_type"]),
            "source_ref": (doc["source_ref"] if doc else str(journal["source_ref"])),
            "journal_entry_id": journal["journal_entry_id"] if journal else None,
            "account_code": account, "head": head, "difference_paise": int(difference),
            "document_date": doc["date"] if doc else None,
            "journal_entry_date": journal["entry_date"] if journal else None}


def _in_period(value, start, end):
    return bool(value) and start <= str(value)[:10] <= end


def _draft_counts(db, start, end):
    dated = db.one("SELECT COUNT(*) AS n FROM purchases WHERE status='draft' AND bill_date IS NOT NULL "
                   "AND trim(bill_date)<>'' AND bill_date BETWEEN :start AND :end",
                   {"start": start, "end": end})["n"]
    undated = db.one("SELECT COUNT(*) AS n FROM purchases WHERE status='draft' "
                     "AND (bill_date IS NULL OR trim(bill_date)='')")["n"]
    return int(dated), int(undated)


def _readiness(report):
    reasons = set()
    gaps = report["data_gaps"]
    if gaps["gstin_exception_documents"]:
        reasons.add("gstin_exception_documents")
    if gaps["missing_hsn_lines"]:
        reasons.add("missing_hsn")
    if gaps["unresolved_zero_rate_lines"]:
        reasons.add("unresolved_zero_rate_lines")
    if gaps["document_journal_differences"]:
        reasons.add("document_journal_differences")
    if gaps["orphan_documents"] or gaps["orphan_journals"]:
        reasons.add("orphan_documents_or_journals")
    if gaps["draft_purchases"]:
        reasons.add("draft_purchases")
    if gaps["unclassified_ledger_movement"]:
        reasons.add("unclassified_ledger_movement")
    if report["opening"]["status"] != "verified":
        reasons.add("unresolved_gst_opening")
    return [reason for reason in READINESS_ORDER if reason in reasons]


def _class_summary(lines):
    """Snapshot bills only: taxable, nil-rated, exempt, non-GST and unresolved kept apart, net of returns."""
    groups = {}
    for line in lines:
        key = (line["tax_class"] or "unresolved", line["supply_type"], "registered" if line["gstin"] else "unregistered")
        groups[key] = groups.get(key, 0) + line["taxable"]
    return [{"tax_class": k[0], "supply_type": k[1], "recipient_type": k[2], "taxable_paise": v}
            for k, v in sorted(groups.items())]


def get_workings(db, period_type, period_key):
    start, end = _period(period_type, period_key)
    opening = _opening(db)
    docs, outward_lines = _load_documents(db)
    journals, journal_rows = _journal_map(db)
    period_docs = [doc for doc in docs if _in_period(doc["date"], start, end)]
    period_sales = [doc for doc in period_docs if doc["source_type"] == "sale"]
    period_returns = [doc for doc in period_docs if doc["source_type"] == "sales_return"]
    period_purchases = [doc for doc in period_docs if doc["source_type"] == "purchase"]
    period_purchase_returns = [doc for doc in period_docs if doc["source_type"] == "purchase_return"]
    draft_count, undated_drafts = _draft_counts(db, start, end)

    b2c_lines = [line for line in outward_lines if line["gstin"] == "" and
                 any(doc["key"] == line["doc_key"] and _in_period(doc["date"], start, end) for doc in docs)]
    exception_lines = [line for line in outward_lines if line["gstin"] != "" and not line["snapshot"] and
                       any(doc["key"] == line["doc_key"] and _in_period(doc["date"], start, end) for doc in docs)]
    period_keys = {doc["key"] for doc in period_docs}
    snapshot_lines = [line for line in outward_lines if line["snapshot"] and line["doc_key"] in period_keys]
    b2b_lines = [line for line in snapshot_lines if line["gstin"] != ""]      # billed as B2B: not an exception
    outward = {"b2c": _rows_by_rate(b2c_lines), "gstin_exception": _rows_by_rate(exception_lines)}
    outward["all_documents"] = _rows_by_rate(b2c_lines + exception_lines + b2b_lines)
    if b2b_lines:
        outward["b2b"] = _rows_by_rate(b2b_lines)

    zero_groups = defaultdict(lambda: {"line_count": 0, "taxable_paise": 0, "cgst_paise": 0,
                                       "sgst_paise": 0, "igst_paise": 0, "docs": set()})
    missing_hsn = zero_lines = 0
    unresolved_docs = set()
    for line in b2c_lines + b2b_lines:
        hsn = line["hsn"] if line["hsn"] and str(line["hsn"]).strip() else None
        rate = int(line["gst_rate_bp"])
        if hsn is None:
            missing_hsn += 1
        if rate == 0 and not (line["snapshot"] and line["tax_class"]):      # a saved class resolves it
            zero_lines += 1
            unresolved_docs.add(line["doc_key"])
            group = zero_groups[(hsn, rate)]
            group["line_count"] += 1
            group["docs"].add(line["doc_key"])
            for field in ("taxable", "cgst", "sgst", "igst"):
                group[field + "_paise"] += line[field]
    zero_rows = [{"hsn": hsn, "gst_rate_bp": rate, "line_count": group["line_count"],
                  "taxable_paise": group["taxable_paise"], "cgst_paise": group["cgst_paise"],
                  "sgst_paise": group["sgst_paise"], "igst_paise": group["igst_paise"]}
                 for (hsn, rate), group in sorted(zero_groups.items(), key=lambda x: (x[0][0] or "", x[0][1]))]
    hsn_summary = _hsn_summary(db, b2c_lines, start, end)
    uqc_summary = _uqc_summary(hsn_summary)

    exceptions = []
    orphan_docs = orphan_journals = 0
    difference_sources = set()
    seen_doc_keys = {doc["key"] for doc in docs}
    documents_by_key = {doc["key"]: doc for doc in docs}
    for line in b2c_lines + b2b_lines:
        if not line["hsn"] or not str(line["hsn"]).strip():
            matching = journals.get(line["doc_key"], [])
            journal = next((row for row in matching), None)
            exceptions.append(_exception("missing_hsn", documents_by_key[line["doc_key"]], journal,
                                         line_id=line["line_id"]))
    for doc in docs:
        matching = journals.get(doc["key"], [])
        journal_dates = {row["entry_date"] for row in matching}
        relevant = _in_period(doc["date"], start, end) or any(_in_period(d, start, end) for d in journal_dates)
        if not relevant:
            continue
        unique_journals = {row["journal_entry_id"]: row for row in matching}
        if len(unique_journals) > 1:
            exceptions.append(_exception("duplicate_journal", doc, next(iter(unique_journals.values()))))
            difference_sources.add(doc["key"])
            continue
        journal = next(iter(unique_journals.values())) if unique_journals else None
        if journal is None:
            if _in_period(doc["date"], start, end):
                orphan_docs += 1
                expected = _expected_tax(doc)
                for code, movement in expected.items():
                    if movement:
                        exceptions.append(_exception("orphan_document", doc, account=code,
                                                     head=TAX_HEADS[code], difference=-movement))
            continue
        if doc["date"] != str(journal["entry_date"]):
            exceptions.append(_exception("date_mismatch", doc, journal))
            difference_sources.add(doc["key"])
        actual = defaultdict(int)
        for row in matching:
            if row["account_code"] is not None:
                actual[row["account_code"]] += int(row["debit"] or 0) - int(row["credit"] or 0)
        expected = _expected_tax(doc)
        for code in sorted(set(expected) | set(actual)):
            difference = actual[code] - expected[code]
            if difference:
                exceptions.append(_exception("tax_difference", doc, journal, account=code,
                                             head=TAX_HEADS.get(code), difference=difference))
                difference_sources.add(doc["key"])

    for key, entries in journals.items():
        if key[0] not in DOCUMENT_TYPES or key in seen_doc_keys:
            continue
        unique_journals = {row["journal_entry_id"]: row for row in entries}
        for journal in unique_journals.values():
            if not _in_period(journal["entry_date"], start, end):
                continue
            orphan_journals += 1
            for row in entries:
                if row["journal_entry_id"] != journal["journal_entry_id"]:
                    continue
                movement = int(row["debit"] or 0) - int(row["credit"] or 0)
                if movement:
                    exceptions.append(_exception("orphan_journal", journal=journal,
                                                 account=row["account_code"],
                                                 head=TAX_HEADS.get(row["account_code"]),
                                                 difference=movement))

    # A date mismatch is included in both the document period and the journal period above.
    gst_account_rows = db.all("SELECT e.id AS journal_entry_id,e.source_type,e.source_ref,e.entry_date, "
                              "a.code AS account_code,SUM(l.debit) AS debit,SUM(l.credit) AS credit "
                              "FROM journal_entries e JOIN journal_lines l ON l.entry_id=e.id "
                              "JOIN accounts a ON a.id=l.account_id WHERE e.status='posted' "
                              "AND a.code IN ('1201','1202','1203','2100','2101','2102','2200') "
                              "AND e.entry_date BETWEEN :start AND :end "
                              "GROUP BY e.id,e.source_type,e.source_ref,e.entry_date,a.code",
                              {"start": start, "end": end})
    period_movements = defaultdict(lambda: {"debit": 0, "credit": 0, "document": 0,
                                            "settlement": 0, "unknown": 0})
    unclassified = []
    for row in gst_account_rows:
        code = row["account_code"]
        debit, credit = int(row["debit"] or 0), int(row["credit"] or 0)
        movement = debit - credit
        acc = period_movements[code]
        acc["debit"] += debit
        acc["credit"] += credit
        if row["source_type"] in DOCUMENT_TYPES:
            acc["document"] += movement
        elif row["source_type"] in SETTLEMENT_TYPES:
            acc["settlement"] += movement
        elif row["source_type"] != "opening":
            acc["unknown"] += movement
            if movement:
                unclassified.append({"source_type": row["source_type"], "source_ref": str(row["source_ref"]),
                    "journal_entry_id": row["journal_entry_id"], "journal_entry_date": row["entry_date"],
                    "account_code": code, "head": TAX_HEADS.get(code), "debit_paise": debit,
                    "credit_paise": credit, "net_paise": movement})

    ledger_bridge = []
    for code in BRIDGE_CODES:
        before = db.one("SELECT COALESCE(SUM(l.debit-l.credit),0) AS signed FROM journal_entries e "
                        "JOIN journal_lines l ON l.entry_id=e.id JOIN accounts a ON a.id=l.account_id "
                        "WHERE e.status='posted' AND a.code=:code AND e.entry_date<:start",
                        {"code": code, "start": start})["signed"]
        movement = period_movements[code]
        total_period = db.one("SELECT COALESCE(SUM(l.debit),0) AS debit,COALESCE(SUM(l.credit),0) AS credit "
                              "FROM journal_entries e JOIN journal_lines l ON l.entry_id=e.id "
                              "JOIN accounts a ON a.id=l.account_id WHERE e.status='posted' AND a.code=:code "
                              "AND e.entry_date BETWEEN :start AND :end",
                              {"code": code, "start": start, "end": end})
        debit, credit = int(total_period["debit"]), int(total_period["credit"])
        ledger_bridge.append({"account_code": code, "opening_signed_paise": int(before),
            "debit_paise": debit, "credit_paise": credit,
            "document_movement_paise": movement["document"] if code in GST_CODES else 0,
            "settlement_correction_movement_paise": movement["settlement"] if code in GST_CODES else 0,
            "unclassified_movement_paise": movement["unknown"] if code in GST_CODES else 0,
            "closing_signed_paise": int(before) + debit - credit})

    unclassified.sort(key=lambda row: (row["journal_entry_date"], row["journal_entry_id"], row["account_code"]))
    exceptions.sort(key=lambda row: (row["document_date"] or row["journal_entry_date"] or "",
                                     row["source_type"], row["source_ref"], row["type"],
                                     row["account_code"] or ""))
    gstin_docs = {line["doc_key"] for line in exception_lines}
    orphan_doc_count = len({(row["source_type"], row["source_ref"]) for row in exceptions
                            if row["type"] == "orphan_document"})
    orphan_journal_count = len({(row["source_type"], row["source_ref"], row["journal_entry_id"])
                                for row in exceptions if row["type"] == "orphan_journal"})
    dated_drafts = draft_count
    counts = {"posted_sales": len(period_sales), "return_postings": len(period_returns),
              "voids": sum(1 for doc in period_returns if doc["void"]),
              "posted_purchases": len(period_purchases), "purchase_returns": len(period_purchase_returns),
              "draft_purchases": dated_drafts}
    data_gaps = {key: 0 for key in GAP_KEYS}
    data_gaps.update({"gstin_exception_documents": len(gstin_docs), "missing_hsn_lines": missing_hsn,
        "unresolved_zero_rate_lines": zero_lines,
        "unresolved_zero_rate_documents": len(unresolved_docs),
        "document_journal_differences": len(difference_sources),
        "orphan_documents": orphan_doc_count, "orphan_journals": orphan_journal_count,
        "draft_purchases": dated_drafts, "undated_drafts": undated_drafts,
        "unclassified_ledger_movement": len(unclassified)})
    report = {"period_type": period_type, "period_key": period_key, "start_date": start, "end_date": end,
        "generated_at_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "report_status": "operational_not_filing", "opening": opening, "counts": counts,
        "data_gaps": data_gaps, "outward": {**outward, "unclassified_zero_rate": zero_rows},
        "hsn_summary": hsn_summary, "uqc_status": uqc_summary["uqc_status"],
        "review_required": uqc_summary["review_required"], "uqc_readiness_reasons": uqc_summary["uqc_readiness_reasons"],
        "uqc_notice": uqc_summary["uqc_notice"], "filing_readiness": "not_ready_to_file",
        "warnings": [
            {"code": "not_ready_to_file", "message": "NOT READY TO FILE — operational workings only."},
            {"code": "cess_unsupported", "message": "Cess is unsupported and excluded; compensation cess is reported as nil from 2026-02-01 pending owner confirmation."},
        ],
        "readiness_reasons": [],
        "labels": {"input_tax": "per_books_eligibility_not_assessed",
                   "hsn_quantity": uqc_summary["hsn_quantity_label"],
                   "returns": "operational_workings_not_statutory_gst_credit_notes",
                   "gstin_history": "uses_saved_bill_gst_snapshot_current_customer_master_only_for_legacy",
                   "cess": "unsupported_excluded_compensation_cess_nil_from_2026_02_01_pending_owner_confirmation"},
        "ledger_bridge": ledger_bridge, "exceptions": exceptions,
        "unclassified_movements": unclassified}
    waiting = gst_reclass.pending(db, str(start), str(end))
    if waiting:          # Rev 3 section 4: the pending list; unresolved lines block readiness
        report["classification_pending"] = waiting
    if snapshot_lines:
        report["tax_class_summary"] = _class_summary(snapshot_lines)
    if b2b_lines:
        report["hsn_summary_b2b"] = _hsn_summary(db, b2b_lines, start, end)
    report["readiness_reasons"] = _readiness(report)
    return report
