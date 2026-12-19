"""GSTR-1 draft JSON serialization from saved Rev-3 GST documents (exporter slice 1).

Shape evidence: backend/tests/data/gstr1-offline-tool-v3.2.4-synthetic-sections*.json
(synthetic GST Returns Offline Tool V3.2.4 samples), a user-supplied generated CDNUR
JSON, and the GSTN developer-portal
Save-GSTR1 schemas retrieved in Phase 0. The samples prove nesting only; they do
NOT prove portal acceptance or legal correctness, and neither do the developer
examples. This module therefore emits a clearly-labelled DRAFT: filing readiness
elsewhere (gst_workings) stays "not_ready_to_file", nothing is uploaded, and any
section whose mapping is unobserved fails closed instead of guessing.

Observed literal fields: both supplied samples carry "version":"GST3.2.4" and
"hash":"hash". The hash value is unexplained - it is reproduced literally here
for shape fidelity and is NEVER calculated. Do not treat it as a portal hash.
"""
import json
import os
from decimal import Decimal
from pathlib import Path
import re

from app.services import gst_reclass, gst_supply, gst_uqc
from app.services.errors import ServiceError
from app.services.gst_workings import _period
from app.services.ledger import atomic, now_ist

VERSION_LITERAL = "GST3.2.4"          # observed literally in the supplied samples
HASH_LITERAL = "hash"                 # observed literally; unexplained; never computed
# Documents-Issued entries observed in the supplied V3.2.4 samples:
# doc_num 1 = "Invoices for outward supply" (sections1/2/3); doc_num 4 = "Debit Note"
# (demo counts only - the candidate has no debit-note workflow, so 4 is never emitted here);
# doc_num 5 = "Credit Note" (sections3 only: one non-cancelled note, from==to==its nt_num,
# totnum 1, cancel 0, net_issue 1). Credit-note counts below rest on the candidate model
# (single sequential V4C/<FY>/ series; no cancelled-credit-note state exists), not on
# the invoice/debit demo rows; multiple series or unparseable serials fail closed.
DOC_NUM_INVOICES = 1
DOC_TYP_INVOICES = "Invoices for outward supply"
DOC_NUM_DEBIT_NOTE_OBSERVED = 4
DOC_NUM_CREDIT_NOTE = 5
DOC_TYP_CREDIT_NOTE = "Credit Note"
B2CL_THRESHOLD_PAISE = 10_000_000     # Rs 1,00,000 invoice value (from Aug-2024 periods)
HSN_PATTERN = re.compile(r"^[0-9]{2,8}$")

ATTESTATION_KEYS = (
    "no_reverse_charge_supplies",
    "no_sez_or_deemed_export_supplies",
    "no_ecommerce_supplies",
    "no_differential_percent_supplies",
    "no_export_supplies",
    "no_cess_supplies",
)
QUADRANT_ORDER = ("INTRB2B", "INTRAB2B", "INTRB2C", "INTRAB2C")

# GSTN HSN master for Table-12 code validation. NOT shipped in the candidate: supply the
# portal's "Download HSN Codes List" (Table 12) converted to a JSON list of
# {"code": "1702", "description": "..."} objects (plain code strings also accepted),
# at this path or $GST_HSN_MASTER_PATH. Until then HSN draft corrections stay blocked.
HSN_MASTER_PATH = str(Path(__file__).resolve().parents[1] / "data" / "gst_hsn_master.json")
_hsn_master_cache = {}


def _hsn_master():
    """(codes, descriptions) from the GSTN HSN master file, or (None, None) when unavailable/unreadable.

    Unavailability is never treated as "every HSN is valid": callers must fail closed.
    """
    path = os.environ.get("GST_HSN_MASTER_PATH") or HSN_MASTER_PATH
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None, None
    key = (path, mtime)
    if key in _hsn_master_cache:
        return _hsn_master_cache[key]
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        codes, descs = set(), {}
        for entry in raw:
            if isinstance(entry, dict):
                code = str(entry.get("code") or entry.get("hsn") or "").strip()
                desc = str(entry.get("description") or entry.get("desc") or "").strip()
            else:
                code, desc = str(entry).strip(), ""
            if code:
                codes.add(code)
                if desc:
                    descs[code] = desc
        result = (codes, descs) if codes else (None, None)
    except Exception:
        result = (None, None)
    _hsn_master_cache.clear()
    _hsn_master_cache[key] = result
    return result

# Blocker categories for the preview-and-correct workflow.
CAT_IN_APP = "correctable_in_app"                 # fixable without editing posted documents
CAT_SOURCE = "requires_source_correction"         # posted document/period must be handled at source
CAT_UNMAPPED = "not_yet_mapped"                   # no verified GSTN JSON mapping in the samples yet


def _block(code, category, message, *, invoice_no=None, line_id=None, current_value=None, correction=None):
    return {"code": code, "category": category, "message": message, "invoice_no": invoice_no,
            "line_id": line_id, "current_value": current_value,
            "correction": correction or {"type": "none"}}


def _reclass_correction(line_id):
    return {"type": "reclassify", "bill_line_id": line_id,
            "classes": ["nil_rated", "exempt", "non_gst"],
            "route": "Reclassify via POST /api/gst/reclassifications (owner/manager, reason required; "
                     "audited with actor, before/after class and timestamp). The posted bill line is never edited."}


def _num(paise_or_milli: int, per_unit: int):
    """Integer paise/milli-units -> JSON number (rupees / units), 2dp-exact via Decimal."""
    value = Decimal(int(paise_or_milli)) / Decimal(per_unit)
    return int(value) if value == value.to_integral_value() else float(value)


def _money(paise: int):
    return _num(paise, 100)


def _rate(bp: int):
    return _num(bp, 100)


def _qty(milli: int):
    return _num(milli, 1000)


def _date(iso_day: str) -> str:
    """yyyy-mm-dd -> dd-mm-yyyy (observed idt/nt_dt format)."""
    return f"{iso_day[8:10]}-{iso_day[5:7]}-{iso_day[0:4]}"


def _attestation_blockers(attestations):
    """(minimum HSN digits, structured blockers). Provisional 4 digits when the band is
    missing/invalid - the attestation blocker itself keeps the export blocked regardless."""
    blockers = []
    correction = {"type": "attestations",
                  "route": "Tick every confirmation and choose the AATO band in the preview panel, then preview again."}
    if not isinstance(attestations, dict):
        blockers.append(_block("missing_attestations", CAT_IN_APP,
                               "explicit attestations are required (got none)", correction=correction))
        return 4, blockers
    missing = [key for key in ATTESTATION_KEYS if attestations.get(key) is not True]
    if missing:
        blockers.append(_block("missing_attestations", CAT_IN_APP,
                               "missing/false attestations: " + ", ".join(missing),
                               current_value={"missing": missing}, correction=correction))
    band = attestations.get("aato_band")
    if band == "above_5cr":
        return 6, blockers
    if band != "up_to_5cr":
        blockers.append(_block("aato_band_missing", CAT_IN_APP,
                               "attestations.aato_band must be 'up_to_5cr' or 'above_5cr'",
                               current_value={"aato_band": band}, correction=correction))
    return 4, blockers


def _load(db, start: str, end: str):
    """Posted snapshot bills/returns in the period, plus fail-closed legacy detection."""
    legacy_bills = db.one(
        "SELECT COUNT(*) AS n FROM bills b WHERE b.status='posted' AND substr(b.bill_at,1,10) BETWEEN :s AND :e "
        "AND NOT EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id=b.id)", {"s": start, "e": end})["n"]
    legacy_returns = db.one(
        "SELECT COUNT(*) AS n FROM sales_returns r JOIN bills b ON b.id=r.bill_id "
        "WHERE r.status='posted' AND substr(r.return_at,1,10) BETWEEN :s AND :e "
        "AND NOT EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id=b.id)", {"s": start, "e": end})["n"]
    blockers = []
    legacy_route = ("Pre-cutover documents have no GST snapshot and cannot be serialized here; "
                    "handle that period outside this draft. No posted bill is edited to fit.")
    if legacy_bills:
        examples = [r["invoice_no"] for r in db.all(
            "SELECT invoice_no FROM bills WHERE status='posted' AND substr(bill_at,1,10) BETWEEN :s AND :e "
            "AND NOT EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id=bills.id) ORDER BY id LIMIT 3",
            {"s": start, "e": end})]
        blockers.append(_block("legacy_bills", CAT_SOURCE,
                               f"{legacy_bills} posted bill(s) without a GST snapshot in the period (legacy scope unobserved)",
                               invoice_no=examples[0] if examples else None,
                               current_value={"count": int(legacy_bills), "examples": examples},
                               correction={"type": "none", "route": legacy_route}))
    if legacy_returns:
        examples = [r["return_no"] for r in db.all(
            "SELECT r.return_no FROM sales_returns r JOIN bills b ON b.id=r.bill_id "
            "WHERE r.status='posted' AND substr(r.return_at,1,10) BETWEEN :s AND :e "
            "AND NOT EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id=b.id) ORDER BY r.id LIMIT 3",
            {"s": start, "e": end})]
        blockers.append(_block("legacy_returns", CAT_SOURCE,
                               f"{legacy_returns} posted return(s) on a non-snapshot bill in the period",
                               current_value={"count": int(legacy_returns), "examples": examples},
                               correction={"type": "none", "route": legacy_route}))

    incomplete_seller_bills = db.one(
        "SELECT COUNT(*) AS n FROM bills b JOIN bill_gst g ON g.bill_id=b.id "
        "WHERE b.status='posted' AND substr(b.bill_at,1,10) BETWEEN :s AND :e "
        "AND (trim(COALESCE(g.shop_name,''))='' OR trim(COALESCE(g.shop_address,''))='')",
        {"s": start, "e": end})["n"]
    if incomplete_seller_bills:
        examples = [r["invoice_no"] for r in db.all(
            "SELECT b.invoice_no FROM bills b JOIN bill_gst g ON g.bill_id=b.id "
            "WHERE b.status='posted' AND substr(b.bill_at,1,10) BETWEEN :s AND :e "
            "AND (trim(COALESCE(g.shop_name,''))='' OR trim(COALESCE(g.shop_address,''))='') ORDER BY b.id LIMIT 3",
            {"s": start, "e": end})]
        blockers.append(_block("incomplete_seller_snapshot", CAT_SOURCE,
                               f"{incomplete_seller_bills} posted bill(s) have an incomplete seller snapshot "
                               f"(missing shop name or address) in the period",
                               invoice_no=examples[0] if examples else None,
                               current_value={"count": int(incomplete_seller_bills), "examples": examples},
                               correction={"type": "none", "route": "The saved seller snapshot is incomplete and is never "
                                                                       "edited or backfilled; handle this period outside the draft."}))
    incomplete_seller_returns = db.one(
        "SELECT COUNT(*) AS n FROM sales_returns r JOIN bills b ON b.id=r.bill_id JOIN bill_gst g ON g.bill_id=b.id "
        "WHERE r.status='posted' AND substr(r.return_at,1,10) BETWEEN :s AND :e "
        "AND (trim(COALESCE(g.shop_name,''))='' OR trim(COALESCE(g.shop_address,''))='')",
        {"s": start, "e": end})["n"]
    if incomplete_seller_returns:
        examples = [r["return_no"] for r in db.all(
            "SELECT r.return_no FROM sales_returns r JOIN bills b ON b.id=r.bill_id JOIN bill_gst g ON g.bill_id=b.id "
            "WHERE r.status='posted' AND substr(r.return_at,1,10) BETWEEN :s AND :e "
            "AND (trim(COALESCE(g.shop_name,''))='' OR trim(COALESCE(g.shop_address,''))='') ORDER BY r.id LIMIT 3",
            {"s": start, "e": end})]
        blockers.append(_block("incomplete_seller_snapshot_return", CAT_SOURCE,
                               f"{incomplete_seller_returns} posted return(s) are on a bill with an incomplete seller snapshot "
                               f"in the period",
                               current_value={"count": int(incomplete_seller_returns), "examples": examples},
                               correction={"type": "none", "route": "The saved seller snapshot is incomplete and is never "
                                                                       "edited or backfilled; handle this period outside the draft."}))
    missing_category_bills = db.one(
        "SELECT COUNT(*) AS n FROM bills b JOIN bill_gst g ON g.bill_id=b.id "
        "WHERE b.status='posted' AND substr(b.bill_at,1,10) BETWEEN :s AND :e "
        "AND (g.supply_category IS NULL OR g.supply_category <> 'regular_domestic')",
        {"s": start, "e": end})["n"]
    if missing_category_bills:
        examples = [r["invoice_no"] for r in db.all(
            "SELECT b.invoice_no FROM bills b JOIN bill_gst g ON g.bill_id=b.id "
            "WHERE b.status='posted' AND substr(b.bill_at,1,10) BETWEEN :s AND :e "
            "AND (g.supply_category IS NULL OR g.supply_category <> 'regular_domestic') ORDER BY b.id LIMIT 3",
            {"s": start, "e": end})]
        blockers.append(_block("missing_supply_category", CAT_SOURCE,
                               f"{missing_category_bills} posted bill(s) have no verified supply_category "
                               f"(legacy snapshot; not backfilled) in the period",
                               invoice_no=examples[0] if examples else None,
                               current_value={"count": int(missing_category_bills), "examples": examples},
                               correction={"type": "none", "route": "The saved supply category is missing and is never "
                                                                       "backfilled; handle this period outside the draft."}))
    missing_category_returns = db.one(
        "SELECT COUNT(*) AS n FROM sales_returns r JOIN bills b ON b.id=r.bill_id JOIN bill_gst g ON g.bill_id=b.id "
        "WHERE r.status='posted' AND substr(r.return_at,1,10) BETWEEN :s AND :e "
        "AND (g.supply_category IS NULL OR g.supply_category <> 'regular_domestic')",
        {"s": start, "e": end})["n"]
    if missing_category_returns:
        examples = [r["return_no"] for r in db.all(
            "SELECT r.return_no FROM sales_returns r JOIN bills b ON b.id=r.bill_id JOIN bill_gst g ON g.bill_id=b.id "
            "WHERE r.status='posted' AND substr(r.return_at,1,10) BETWEEN :s AND :e "
            "AND (g.supply_category IS NULL OR g.supply_category <> 'regular_domestic') ORDER BY r.id LIMIT 3",
            {"s": start, "e": end})]
        blockers.append(_block("missing_supply_category_return", CAT_SOURCE,
                               f"{missing_category_returns} posted return(s) are on a bill with no verified supply_category "
                               f"in the period",
                               current_value={"count": int(missing_category_returns), "examples": examples},
                               correction={"type": "none", "route": "The saved supply category is missing and is never "
                                                                       "backfilled; handle this period outside the draft."}))

    bills = []
    for bill in db.all(
            "SELECT b.id, b.invoice_no, substr(b.bill_at,1,10) AS bill_date, b.taxable, b.cgst, b.sgst, b.igst, "
            "b.round_off, b.net_total, g.supply_type, g.pos_state_code, g.shop_gstin, g.recipient_type, "
            "dvb.recipient_gstin AS recipient_gstin, g.recipient_gstin AS saved_recipient_gstin "
            "FROM bills b JOIN bill_gst g ON g.bill_id=b.id JOIN gst_draft_bill_values dvb ON dvb.bill_id=b.id WHERE b.status='posted' "
            "AND substr(b.bill_at,1,10) BETWEEN :s AND :e ORDER BY b.bill_at, b.id", {"s": start, "e": end}):
        bill = dict(bill)
        bill["recipient_type"] = "registered" if bill["recipient_gstin"] else "unregistered"
        bill["lines"] = [dict(line) for line in db.all(
            "SELECT bl.id AS line_id, bl.line_no, bl.item_id, bl.product, dv.hsn, bl.qty_milli, bl.taxable, "
            "bl.gst_rate_bp, bl.cgst, bl.sgst, bl.igst, dv.uqc_code, ec.tax_class FROM bill_lines bl "
            "JOIN gst_effective_line_class ec ON ec.bill_line_id=bl.id "
            "JOIN gst_draft_line_values dv ON dv.bill_line_id=bl.id WHERE bl.bill_id=:id ORDER BY bl.line_no",
            {"id": bill["id"]})]
        bills.append(bill)

    returns = []
    for ret in db.all(
            "SELECT r.id, r.return_no, substr(r.return_at,1,10) AS ret_date, r.refund_amount, "
            "b.invoice_no AS orig_inum, substr(b.bill_at,1,10) AS orig_idt, b.net_total AS orig_val, "
            "g.supply_type, g.pos_state_code, g.recipient_type, dvb.recipient_gstin AS recipient_gstin, g.shop_gstin "
            "FROM sales_returns r JOIN bills b ON b.id=r.bill_id JOIN bill_gst g ON g.bill_id=b.id "
            "JOIN gst_draft_bill_values dvb ON dvb.bill_id=b.id "
            "WHERE r.status='posted' AND substr(r.return_at,1,10) BETWEEN :s AND :e ORDER BY r.return_at, r.id",
            {"s": start, "e": end}):
        ret = dict(ret)
        ret["recipient_type"] = "registered" if ret["recipient_gstin"] else "unregistered"
        ret["lines"] = [dict(line) for line in db.all(
            "SELECT rl.id AS ret_line_id, rl.bill_line_id, rl.qty_milli, rl.taxable, rl.cgst, rl.sgst, rl.igst, "
            "dv.hsn, bl.product, bl.gst_rate_bp, dv.uqc_code, ec.tax_class FROM sales_return_lines rl "
            "JOIN bill_lines bl ON bl.id=rl.bill_line_id "
            "JOIN gst_effective_line_class ec ON ec.bill_line_id=bl.id "
            "JOIN gst_draft_line_values dv ON dv.bill_line_id=bl.id WHERE rl.return_id=:id ORDER BY rl.id",
            {"id": ret["id"]})]
        returns.append(ret)
    return bills, returns, blockers


def _itm_det(lines_by_rate, supply_type):
    items = []
    for number, rate in enumerate(sorted(lines_by_rate), start=1):
        group = lines_by_rate[rate]
        det = {"txval": _money(group["taxable"]), "rt": _rate(rate)}
        if supply_type == "inter":
            det["iamt"] = _money(group["igst"])
        else:
            det["camt"] = _money(group["cgst"])
            det["samt"] = _money(group["sgst"])
        det["csamt"] = 0
        items.append({"num": number, "itm_det": det})
    return items


def _group_lines(lines, amount_key="taxable"):
    groups = {}
    for line in lines:
        group = groups.setdefault(int(line["gst_rate_bp"]), {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0})
        for head in ("taxable", "cgst", "sgst", "igst"):
            group[head] += int(line[head])
    return groups


def _meta(start, end, gstin, blockers, schema_issues):
    return {
        "status": "draft_not_upload_ready",
        "filing_readiness": "not_ready_to_file",
        "ready_to_file": False,
        "ready_to_download": not blockers,
        "schema_check": {"passed": not schema_issues, "issues": schema_issues},
        "hsn_master_available": _hsn_master()[0] is not None,
        "schema_verified": False,
        "offline_tool_open_verified": False,
        "hash_field": {"value": HASH_LITERAL, "origin": "literal observed in supplied samples; unexplained; not calculated"},
        "version_field": VERSION_LITERAL,
        "doc_issue_credit_notes": "sections3-sample: doc_num 5 Credit Note for posted returns in the single "
                                  "V4C series (cancel=0: candidate has no credit-note cancellation state)",
        "period_start": start, "period_end": end, "gstin": gstin,
        "unresolved_at_filing": sum(1 for b in blockers if b["code"] == "unresolved_zero_line"),
    }


DRAFT_FIELDS = ("hsn", "uqc_code")


def _draft_corrections(db, start: str, end: str) -> list:
    rows = [dict(row) for row in db.all(
        "SELECT c.id AS correction_id, c.bill_line_id, l.line_no, b.invoice_no, c.field_name, c.old_value, "
        "c.new_value, c.reason, c.user_id, u.name AS actor_name, c.at FROM gst_draft_corrections c "
        "JOIN bill_lines l ON l.id=c.bill_line_id JOIN bills b ON b.id=l.bill_id JOIN users u ON u.id=c.user_id "
        "WHERE substr(b.bill_at,1,10) BETWEEN :s AND :e ORDER BY c.id", {"s": start, "e": end})]
    for row in db.all(
            "SELECT c.id AS correction_id, NULL AS bill_line_id, NULL AS line_no, b.invoice_no, c.field_name, "
            "c.old_value, c.new_value, c.reason, c.user_id, u.name AS actor_name, c.at "
            "FROM gst_draft_bill_corrections c JOIN bills b ON b.id=c.bill_id JOIN users u ON u.id=c.user_id "
            "WHERE substr(b.bill_at,1,10) BETWEEN :s AND :e ORDER BY c.id", {"s": start, "e": end}):
        rows.append(dict(row))
    rows.sort(key=lambda r: (str(r["at"]), r["field_name"], str(r["invoice_no"])))
    return rows


def draft_correction_history(db, period_type: str, period_key: str) -> list:
    start, end = _period(period_type, period_key)
    return _draft_corrections(db, start, end)


def correct_draft_field(db, *, user_id: int, role: str, bill_line_id: int, field: str, new_value: str, reason: str) -> dict:
    """Store one draft-only HSN/UQC correction. Posted bills/lines/journals are never touched.

    The correction is auditable (actor, timestamp, reason, before/after) and append-only:
    a later correction of the same field supersedes it in gst_draft_line_values.
    """
    if role not in ("owner", "manager"):
        raise ServiceError(403, "Only an owner or manager can correct draft fields")
    if field not in DRAFT_FIELDS:
        raise ServiceError(400, f"Draft correction field must be one of {', '.join(DRAFT_FIELDS)}")
    reason = str(reason or "").strip()
    if not reason:
        raise ServiceError(400, "Give a reason for the draft correction")
    new_value = str(new_value or "").strip()
    if field == "hsn":
        if not HSN_PATTERN.fullmatch(new_value):
            raise ServiceError(400, "HSN must be 2-8 digits")
        codes, _descs = _hsn_master()
        if codes is None:
            raise ServiceError(409, "HSN correction blocked: GSTN HSN master is not available in this candidate - "
                                    "supply backend/app/data/gst_hsn_master.json from the portal Table-12 HSN list first")
        if new_value not in codes:
            raise ServiceError(400, "HSN is not in the GSTN HSN master")
    if field == "uqc_code" and (new_value not in gst_uqc.UQC_CODE_SET or new_value == "OTH"):
        raise ServiceError(400, "UQC must be a specific code from the pinned list (OTH is unverified for the portal dropdown)")
    with atomic(db, immediate=True):
        row = db.one(
            "SELECT dv.hsn, dv.uqc_code, b.invoice_no FROM bill_lines l JOIN bills b ON b.id=l.bill_id "
            "AND b.status='posted' JOIN bill_gst g ON g.bill_id=b.id "
            "JOIN gst_draft_line_values dv ON dv.bill_line_id=l.id WHERE l.id=:id", {"id": bill_line_id})
        if row is None:
            raise ServiceError(400, "Only a line of a posted GST bill can be draft-corrected")
        filed = db.one(
            "SELECT 1 AS f FROM gst_filed_periods f WHERE f.return_type='GSTR-1' "
            "AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id=f.id) AND ("
            "EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id=l.bill_id WHERE l.id=:id "
            "AND substr(b.bill_at,1,10) BETWEEN f.period_start AND f.period_end) "
            "OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id=rl.return_id "
            "AND r.status='posted' WHERE rl.bill_line_id=:id AND substr(r.return_at,1,10) BETWEEN f.period_start AND f.period_end))",
            {"id": bill_line_id})
        if filed is not None:
            raise ServiceError(409, "The line belongs to a period already recorded as filed")
        before = row["hsn"] if field == "hsn" else row["uqc_code"]
        if before == new_value:
            raise ServiceError(409, f"{row['invoice_no']}: the line already has that {field} value in the draft")
        at = now_ist()
        correction_id = db.execute(
            "INSERT INTO gst_draft_corrections(bill_line_id, field_name, old_value, new_value, reason, user_id, at) "
            "VALUES (:l, :f, :o, :n, :r, :u, :at)",
            {"l": bill_line_id, "f": field, "o": before, "n": new_value, "r": reason, "u": user_id, "at": at}).lastrowid
    return {"correction_id": correction_id, "bill_line_id": bill_line_id, "invoice_no": row["invoice_no"],
            "field": field, "before": before, "after": new_value, "reason": reason, "user_id": user_id, "at": at}


BILL_DRAFT_FIELDS = ("recipient_gstin",)


def correct_bill_draft_field(db, *, user_id: int, role: str, bill_id: int, field: str, new_value: str, reason: str) -> dict:
    """Store one audited draft-only bill correction (currently recipient_gstin).

    The posted bill and its GST snapshot are never edited; the exporter overlays this
    value at serialization time via gst_draft_bill_values.
    """
    if role not in ("owner", "manager"):
        raise ServiceError(403, "Only an owner or manager can correct draft fields")
    if field not in BILL_DRAFT_FIELDS:
        raise ServiceError(400, f"Draft bill correction field must be one of {', '.join(BILL_DRAFT_FIELDS)}")
    reason = str(reason or "").strip()
    if not reason:
        raise ServiceError(400, "Give a reason for the draft correction")
    new_value = gst_supply.normalise_gstin(new_value)
    if field == "recipient_gstin" and not gst_supply.valid_gstin(new_value):
        raise ServiceError(400, "Corrected recipient GSTIN is not valid (format/check digit/state)")
    with atomic(db, immediate=True):
        row = db.one(
            "SELECT dv.recipient_gstin, b.invoice_no FROM bills b JOIN bill_gst g ON g.bill_id=b.id "
            "AND b.status='posted' JOIN gst_draft_bill_values dv ON dv.bill_id=b.id WHERE b.id=:id", {"id": bill_id})
        if row is None:
            raise ServiceError(400, "Only a posted GST bill can be draft-corrected")
        filed = db.one(
            "SELECT 1 AS f FROM gst_filed_periods f WHERE f.return_type='GSTR-1' "
            "AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id=f.id) AND ("
            "EXISTS (SELECT 1 FROM bills b WHERE b.id=:id AND substr(b.bill_at,1,10) BETWEEN f.period_start AND f.period_end) "
            "OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id=rl.return_id AND r.status='posted' "
            "JOIN bill_lines bl ON bl.id=rl.bill_line_id WHERE bl.bill_id=:id "
            "AND substr(r.return_at,1,10) BETWEEN f.period_start AND f.period_end))", {"id": bill_id})
        if filed is not None:
            raise ServiceError(409, "The bill belongs to a period already recorded as filed")
        before = row["recipient_gstin"]
        if before == new_value:
            raise ServiceError(409, f"{row['invoice_no']}: the bill already has that {field} value in the draft")
        at = now_ist()
        correction_id = db.execute(
            "INSERT INTO gst_draft_bill_corrections(bill_id, field_name, old_value, new_value, reason, user_id, at) "
            "VALUES (:b, :f, :o, :n, :r, :u, :at)",
            {"b": bill_id, "f": field, "o": before, "n": new_value, "r": reason, "u": user_id, "at": at}).lastrowid
    return {"correction_id": correction_id, "bill_id": bill_id, "invoice_no": row["invoice_no"],
            "field": field, "before": before, "after": new_value, "reason": reason, "user_id": user_id, "at": at}


_ALLOWED_TOP_KEYS = {
    "gstin", "fp", "version", "hash", "b2b", "b2ba", "b2cl", "b2cla", "b2cs", "b2csa", "nil", "exp", "expa",
    "hsnSac", "cdnra", "at", "ata", "cdnr", "cdnur", "cdnura", "atadj", "atadja", "doc_issue", "hsn",
    "supeco", "supecoa", "ecom", "ecoma",
}
_DATE_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")


def _schema_issues(payload) -> list:
    """Structural check against the required keys/types observed in the GSTN samples.

    This is a shape check only - it does not prove portal acceptance, and the literal
    hash/version fields remain unverified (see meta). Returns a list of issue strings.
    """
    issues = []

    def req(obj, keys, where):
        if not isinstance(obj, dict):
            issues.append(f"{where}: not an object")
            return
        for key in keys:
            if key not in obj:
                issues.append(f"{where}: missing {key}")

    def money(value, where):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            issues.append(f"{where}: not a number")

    def date(value, where):
        if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
            issues.append(f"{where}: date not dd-mm-yyyy")

    if not isinstance(payload, dict):
        return ["payload: not an object"]
    for key in payload:
        if key not in _ALLOWED_TOP_KEYS:
            issues.append(f"top level: unobserved key {key}")
    gstin = payload.get("gstin")
    if not isinstance(gstin, str) or not re.fullmatch(r"[0-9]{2}[A-Za-z0-9]{13}", gstin or ""):
        issues.append("gstin: missing/invalid")
    if not re.fullmatch(r"(0[1-9]|1[0-2])\d{4}", str(payload.get("fp") or "")):
        issues.append("fp: not MMYYYY")
    for group in payload.get("b2b") or []:
        req(group, ["ctin", "inv"], "b2b[]")
        for inv in group.get("inv") or []:
            req(inv, ["inum", "idt", "val", "pos", "rchrg", "inv_typ", "itms"], "b2b.inv")
            date(inv.get("idt"), "b2b.inv.idt")
            money(inv.get("val"), "b2b.inv.val")
            for item in inv.get("itms") or []:
                req(item, ["num", "itm_det"], "b2b.itms")
                req(item.get("itm_det") or {}, ["txval", "rt"], "b2b.itm_det")
    for group in payload.get("b2cl") or []:
        req(group, ["pos", "inv"], "b2cl[]")
        for inv in group.get("inv") or []:
            req(inv, ["inum", "idt", "val", "itms"], "b2cl.inv")
            date(inv.get("idt"), "b2cl.inv.idt")
    for row in payload.get("b2cs") or []:
        req(row, ["sply_ty", "pos", "typ", "txval", "rt"], "b2cs[]")
    for row in (payload.get("nil") or {}).get("inv") or []:
        req(row, ["sply_ty", "expt_amt", "nil_amt", "ngsup_amt"], "nil.inv")
    for group in payload.get("cdnr") or []:
        req(group, ["ctin", "nt"], "cdnr[]")
        for note in group.get("nt") or []:
            req(note, ["nt_num", "nt_dt", "ntty", "val", "itms"], "cdnr.nt")
            date(note.get("nt_dt"), "cdnr.nt.nt_dt")
    for note in payload.get("cdnur") or []:
        req(note, ["nt_num", "nt_dt", "ntty", "val", "typ", "itms", "pos"], "cdnur[]")
        date(note.get("nt_dt"), "cdnur.nt_dt")
    for entry in (payload.get("doc_issue") or {}).get("doc_det") or []:
        req(entry, ["doc_num", "doc_typ", "docs"], "doc_issue.doc_det")
        for doc in entry.get("docs") or []:
            req(doc, ["num", "from", "to", "totnum", "cancel", "net_issue"], "doc_issue.docs")
    hsn = payload.get("hsn") or {}
    for side in ("hsn_b2b", "hsn_b2c"):
        for row in hsn.get(side) or []:
            req(row, ["num", "hsn_sc", "desc", "uqc", "qty", "rt", "txval"], f"hsn.{side}[]")

    def _paise(value):
        try:
            return int(Decimal(str(value)) * 100)
        except Exception:
            return None

    def crossfoot(doc, where, strict):
        total = 0
        for item in doc.get("itms") or []:
            det = item.get("itm_det") or {}
            for field in ("txval", "iamt", "camt", "samt", "csamt"):
                if field in det:
                    part = _paise(det[field])
                    if part is None:
                        return
                    total += part
        val = _paise(doc.get("val")) if "val" in doc else None
        if val is None:
            return
        diff = val - total
        if (strict and diff != 0) or (not strict and abs(diff) > 100):
            issues.append(f"{where}: money arithmetic mismatch (val vs items diff {diff} paise)")

    for group in payload.get("b2b") or []:
        for inv in group.get("inv") or []:
            crossfoot(inv, "b2b.inv", strict=False)      # invoice val may carry bill round-off (<= Rs 1)
    for group in payload.get("b2cl") or []:
        for inv in group.get("inv") or []:
            crossfoot(inv, "b2cl.inv", strict=False)
    for group in payload.get("cdnr") or []:
        for note in group.get("nt") or []:
            crossfoot(note, "cdnr.nt", strict=True)      # note val is exactly taxable + tax
    for note in payload.get("cdnur") or []:
        crossfoot(note, "cdnur", strict=True)            # generated CDNUR sample: val equals taxable + tax
    return issues


def _collect(db, period_type: str, period_key: str, attestations=None):
    """Build payload/meta/blockers without raising for data blockers (preview path)."""
    blockers = []
    min_hsn_digits, att_blockers = _attestation_blockers(attestations)
    blockers.extend(att_blockers)
    try:
        start, end = _period(period_type, period_key)
    except ServiceError as exc:
        blockers.append(_block("invalid_period", CAT_IN_APP, exc.detail,
                               correction={"type": "none", "route": "Choose a finished month or quarter period and preview again."}))
        return None, _meta(None, None, None, blockers, []), blockers, []
    if end < "2024-08-01":
        blockers.append(_block("pre_aug2024_threshold", CAT_UNMAPPED,
                               "pre-Aug-2024 periods use the Rs 2.5 lakh B2CL threshold, whose JSON routing "
                               "is not implemented in this slice"))
    cutover = db.one("SELECT value FROM settings WHERE key=:k", {"k": gst_supply.CUTOVER_KEY})
    if cutover is None:
        blockers.append(_block("cutover_not_set", CAT_IN_APP,
                               "GST cutover is not set (no snapshot bills can exist)",
                               correction={"type": "none", "route": "An owner runs tools/gst_cutover.py set --by <owner id> "
                                                                     "from the shop computer. There is deliberately no web button for this one-way switch."}))
    elif end < str(cutover["value"])[:10]:
        blockers.append(_block("period_before_cutover", CAT_SOURCE,
                               "period ends before the GST cutover",
                               correction={"type": "none", "route": "That period predates GST snapshots; handle it outside this draft. No posted bill is edited."}))

    filed = db.one(
        "SELECT COUNT(*) AS n FROM gst_filed_periods f WHERE f.return_type='GSTR-1' "
        "AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n2 WHERE n2.supersedes_id=f.id) "
        "AND f.period_start<=:e AND f.period_end>=:s", {"s": start, "e": end})["n"]
    if filed:
        blockers.append(_block("filed_period", CAT_SOURCE,
                               "period overlaps an already-filed GSTR-1 record (amend through the portal, not a fresh draft)",
                               correction={"type": "none", "route": "Amend the filed period through the GST Portal amendment route; "
                                                                     "this draft cannot re-export a filed period."}))

    pending = gst_reclass.pending(db, start, end)
    pending_ids = set()
    for line in pending:
        pending_ids.add(line["bill_line_id"])
        blockers.append(_block("unresolved_zero_line", CAT_IN_APP,
                               f"invoice {line['invoice_no']}: unresolved 0% line {line['bill_line_id']} "
                               f"({line['product']}) - classify before export",
                               invoice_no=line["invoice_no"], line_id=line["bill_line_id"],
                               current_value={"tax_class": None, "product": line["product"],
                                              "taxable_paise": line["taxable_paise"]},
                               correction=_reclass_correction(line["bill_line_id"])))

    bills, returns, legacy_blockers = _load(db, start, end)
    blockers.extend(legacy_blockers)
    if not bills and not returns:
        blockers.append(_block("no_documents", CAT_UNMAPPED,
                               "no snapshot outward documents in the period (nil-return JSON shape is unobserved)"))

    try:
        shop_gstin, _shop_state = gst_supply.shop_identity(db)
    except ServiceError as exc:
        shop_gstin = None
        blockers.append(_block("shop_gstin_invalid", CAT_IN_APP, exc.detail,
                               correction={"type": "none", "route": "Set a valid shop GSTIN matching the shop state under "
                                                                     "Company profile, then preview again."}))
    gstins = {bill["shop_gstin"] for bill in bills} | {ret["shop_gstin"] for ret in returns}
    if shop_gstin is not None and gstins - {shop_gstin}:
        blockers.append(_block("shop_gstin_mismatch", CAT_SOURCE,
                               f"snapshot shop GSTIN(s) {sorted(gstins)} do not match the current shop GSTIN",
                               current_value={"snapshot_gstins": sorted(gstins), "current_shop_gstin": shop_gstin},
                               correction={"type": "none", "route": "Check Company profile: the current shop GSTIN must match the "
                                                                     "period's snapshots. Issued invoices are never edited to fit."}))

    def classify(bill):
        zero = [line for line in bill["lines"] if int(line["gst_rate_bp"]) == 0]
        taxed = [line for line in bill["lines"] if int(line["gst_rate_bp"]) > 0]
        if zero and taxed:
            blockers.append(_block("mixed_zero_lines", CAT_UNMAPPED,
                                   f"invoice {bill['invoice_no']}: mixed taxable + 0% lines - routing of the 0% part "
                                   "between invoice tables and nil is unobserved (needs an offline-tool sample)",
                                   invoice_no=bill["invoice_no"],
                                   current_value={"zero_line_ids": [l["line_id"] for l in zero],
                                                  "taxed_line_ids": [l["line_id"] for l in taxed]},
                                   correction={"type": "none", "route": "The invoice is already issued and cannot be edited; "
                                                                         "its 0% part needs a verified portal mapping (offline-tool sample) before export."}))
            return "mixed"
        if zero:
            for line in zero:
                if line["tax_class"] not in ("nil_rated", "exempt", "non_gst") and line["line_id"] not in pending_ids:
                    blockers.append(_block("unresolved_zero_line", CAT_IN_APP,
                                           f"invoice {bill['invoice_no']}: unresolved 0% line {line['line_id']}",
                                           invoice_no=bill["invoice_no"], line_id=line["line_id"],
                                           current_value={"tax_class": line["tax_class"]},
                                           correction=_reclass_correction(line["line_id"])))
            return "pure_zero"
        return "taxed"

    kinds = {bill["id"]: classify(bill) for bill in bills}
    for bill in bills:
        if bill["recipient_type"] == "registered" and not gst_supply.valid_gstin(bill["recipient_gstin"] or ""):
            blockers.append(_block("invalid_recipient_gstin", CAT_IN_APP,
                                   f"invoice {bill['invoice_no']}: recipient GSTIN {bill['recipient_gstin']!r} is not valid",
                                   invoice_no=bill["invoice_no"],
                                   current_value={"recipient_gstin": bill["recipient_gstin"]},
                                   correction={"type": "draft_bill_field", "bill_id": bill["id"], "field": "recipient_gstin",
                                               "route": "Correct the buyer GSTIN in the return DRAFT below (posted bill/snapshot unchanged; audited)."}))
    for ret in returns:
        for line in ret["lines"]:
            if int(line["gst_rate_bp"]) == 0:
                blockers.append(_block("zero_line_return", CAT_UNMAPPED,
                                       f"credit note {ret['return_no']}: return of a 0% line - nil-section netting "
                                       "shape is unobserved",
                                       invoice_no=ret["orig_inum"], line_id=line["bill_line_id"],
                                       current_value={"tax_class": line["tax_class"], "return_no": ret["return_no"]},
                                       correction={"type": "none", "route": "The credit note is already issued and cannot be edited; "
                                                                             "nil-section netting needs a verified sample before export."}))
    for bill in bills:
        if kinds[bill["id"]] == "pure_zero" and bill["recipient_type"] == "unregistered" \
                and bill["supply_type"] == "inter" and int(bill["net_total"]) > B2CL_THRESHOLD_PAISE:
            blockers.append(_block("pure_zero_above_b2cl_threshold", CAT_UNMAPPED,
                                   f"invoice {bill['invoice_no']}: pure-zero inter-state unregistered invoice above "
                                   "Rs 1 lakh - B2CL-vs-nil routing is unobserved",
                                   invoice_no=bill["invoice_no"],
                                   current_value={"net_total_paise": int(bill["net_total"])},
                                   correction={"type": "none", "route": "Issued invoice cannot be edited; routing needs a verified sample."}))

    # --- HSN gates (saved/draft-corrected line values only; never re-resolved from live masters) ---
    master_codes, master_descs = _hsn_master()
    if master_codes is None and (bills or returns):
        blockers.append(_block("hsn_master_unavailable", CAT_UNMAPPED,
                               "GSTN HSN master is missing or malformed - saved HSN values cannot be validated "
                               "against the Table 12 master",
                               correction={"type": "none", "route": "Supply backend/app/data/gst_hsn_master.json from the GST "
                                                                     "Portal Table-12 'Download HSN Codes List' "
                                                                     "(JSON list of {code, description}); until then HSN "
                                                                     "validation and HSN corrections stay blocked."}))
    hsn_groups = {}

    def hsn_add(line, signed_qty, recipient_type, sign=1, *, invoice_no=None, line_id=None):
        hsn = str(line.get("hsn") or "").strip()
        uqc = str(line.get("uqc_code") or "").strip()
        where = f"invoice {invoice_no} line {line_id}" if invoice_no else "line"
        def draft_corr(field, current):
            return {"type": "draft_field", "bill_line_id": line_id, "field": field,
                    "route": "Correct this field in the return DRAFT below (posted bill line is never edited; "
                             "the correction is stored with actor, timestamp, reason and before/after values)."}
        if not HSN_PATTERN.fullmatch(hsn) or len(hsn) < min_hsn_digits:
            if master_codes is None:
                blockers.append(_block("hsn_missing_or_short", CAT_UNMAPPED,
                                       f"{where}: HSN {hsn!r} missing/invalid or shorter than {min_hsn_digits} digits",
                                       invoice_no=invoice_no, line_id=line_id, current_value={"hsn": hsn},
                                       correction={"type": "none", "route": "HSN correction is blocked: no GSTN HSN master is available "
                                                                             "in this candidate. Supply backend/app/data/gst_hsn_master.json "
                                                                             "(portal Table-12 HSN list as [{code, description}, ...]) first."}))
            else:
                blockers.append(_block("hsn_missing_or_short", CAT_IN_APP,
                                       f"{where}: HSN {hsn!r} missing/invalid or shorter than {min_hsn_digits} digits",
                                       invoice_no=invoice_no, line_id=line_id, current_value={"hsn": hsn},
                                       correction=draft_corr("hsn", hsn)))
            return
        if master_codes is not None and hsn not in master_codes:
            blockers.append(_block("hsn_not_in_master", CAT_IN_APP,
                                   f"{where}: HSN {hsn!r} is not in the GSTN HSN master",
                                   invoice_no=invoice_no, line_id=line_id, current_value={"hsn": hsn},
                                   correction=draft_corr("hsn", hsn)))
            return
        if not uqc:
            blockers.append(_block("uqc_missing", CAT_IN_APP,
                                   f"{where}: saved UQC code is missing on the sale line",
                                   invoice_no=invoice_no, line_id=line_id, current_value={"uqc_code": uqc},
                                   correction=draft_corr("uqc_code", uqc)))
            return
        if uqc == "OTH":
            blockers.append(_block("uqc_oth_unverified", CAT_IN_APP,
                                   f"{where}: saved UQC is OTH - portal dropdown acceptance is unverified",
                                   invoice_no=invoice_no, line_id=line_id, current_value={"uqc_code": uqc},
                                   correction=draft_corr("uqc_code", uqc)))
            return
        key = (recipient_type, hsn, uqc, int(line["gst_rate_bp"]))
        group = hsn_groups.setdefault(key, {"qty_milli": 0, "taxable": 0, "cgst": 0, "sgst": 0, "igst": 0,
                                            "desc": (master_descs or {}).get(hsn) or str(line.get("product") or ""), "where": where})
        group["qty_milli"] += signed_qty
        for head in ("taxable", "cgst", "sgst", "igst"):
            group[head] += sign * int(line[head])

    for bill in bills:
        if kinds[bill["id"]] == "mixed":
            continue
        for line in bill["lines"]:
            hsn_add(line, int(line["qty_milli"]), bill["recipient_type"],
                    invoice_no=bill["invoice_no"], line_id=line["line_id"])
    for ret in returns:
        for line in ret["lines"]:
            if int(line["gst_rate_bp"]) == 0:
                continue    # already blocked above; one blocker is enough
            hsn_add(line, -int(line["qty_milli"]), ret["recipient_type"], sign=-1,
                    invoice_no=ret["orig_inum"], line_id=line["bill_line_id"])

    # --- section builders ---
    def inv_entry(bill, with_pos_rchrg):
        entry = {"inum": bill["invoice_no"], "idt": _date(bill["bill_date"]), "val": _money(bill["net_total"])}
        if with_pos_rchrg:
            entry["pos"] = bill["pos_state_code"]
            entry["rchrg"] = "N"
        entry["itms"] = _itm_det(_group_lines(bill["lines"]), bill["supply_type"])
        if with_pos_rchrg:
            entry["inv_typ"] = "R"
        return entry

    b2b_groups, b2cl_groups = {}, {}
    b2cs_groups = {}
    for bill in bills:
        if kinds[bill["id"]] != "taxed":
            continue
        if bill["recipient_type"] == "registered":
            b2b_groups.setdefault(bill["recipient_gstin"], []).append(inv_entry(bill, True))
        elif bill["supply_type"] == "inter" and int(bill["net_total"]) > B2CL_THRESHOLD_PAISE:
            b2cl_groups.setdefault(bill["pos_state_code"], []).append(inv_entry(bill, False))
        else:
            for line in bill["lines"]:
                key = (bill["supply_type"], bill["pos_state_code"], int(line["gst_rate_bp"]))
                group = b2cs_groups.setdefault(key, {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0})
                for head in ("taxable", "cgst", "sgst", "igst"):
                    group[head] += int(line[head])

    cdnr_groups, cdnur = {}, []
    for ret in returns:
        if ret["recipient_type"] == "registered":
            if any(int(line["gst_rate_bp"]) == 0 for line in ret["lines"]):
                continue    # blocked above
            note = {"nt_num": ret["return_no"], "nt_dt": _date(ret["ret_date"]), "ntty": "C",
                    "val": _money(ret["refund_amount"]), "pos": ret["pos_state_code"], "rchrg": "N",
                    "itms": _itm_det(_group_lines(ret["lines"]), ret["supply_type"]), "inv_typ": "R"}
            cdnr_groups.setdefault(ret["recipient_gstin"], []).append(note)
        elif ret["supply_type"] == "inter" and int(ret["orig_val"]) > B2CL_THRESHOLD_PAISE:
            # Observed in the user-generated Offline Tool JSON: CDNUR B2CL credit
            # note has no original invoice reference, rchrg, or inv_typ fields.
            cdnur.append({"nt_num": ret["return_no"], "nt_dt": _date(ret["ret_date"]), "ntty": "C",
                          "val": _money(ret["refund_amount"]), "typ": "B2CL",
                          "itms": _itm_det(_group_lines(ret["lines"]), ret["supply_type"]),
                          "pos": ret["pos_state_code"]})
        else:
            for line in ret["lines"]:
                if int(line["gst_rate_bp"]) == 0:
                    continue
                key = (ret["supply_type"], ret["pos_state_code"], int(line["gst_rate_bp"]))
                group = b2cs_groups.setdefault(key, {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0})
                for head in ("taxable", "cgst", "sgst", "igst"):
                    group[head] -= int(line[head])

    b2cs = []
    for (supply_type, pos, rate), group in sorted(b2cs_groups.items()):
        if group["taxable"] == 0 and group["cgst"] == 0 and group["sgst"] == 0 and group["igst"] == 0:
            continue
        if group["taxable"] < 0 or group["cgst"] < 0 or group["sgst"] < 0 or group["igst"] < 0:
            blockers.append(_block("b2cs_negative_net", CAT_UNMAPPED,
                                   f"B2CS group POS {pos} rate {rate} nets negative in this period - shape unobserved",
                                   current_value={"pos": pos, "rate_bp": rate, "net_taxable_paise": group["taxable"]},
                                   correction={"type": "none", "route": "Returns in this period exceed sales for the group; "
                                                                         "negative-row handling needs a verified sample."}))
            continue
        b2cs.append({"sply_ty": "INTER" if supply_type == "inter" else "INTRA", "pos": pos, "typ": "OE",
                     "txval": _money(group["taxable"]), "rt": _rate(rate), "iamt": _money(group["igst"]),
                     "camt": _money(group["cgst"]), "samt": _money(group["sgst"]), "csamt": 0})

    nil_groups = {}
    for bill in bills:
        if kinds[bill["id"]] != "pure_zero":
            continue
        sply_ty = ("INTRB2B" if bill["recipient_type"] == "registered" else "INTRB2C") if bill["supply_type"] == "inter" \
            else ("INTRAB2B" if bill["recipient_type"] == "registered" else "INTRAB2C")
        group = nil_groups.setdefault(sply_ty, {"expt_amt": 0, "nil_amt": 0, "ngsup_amt": 0})
        for line in bill["lines"]:
            amount_key = {"exempt": "expt_amt", "nil_rated": "nil_amt", "non_gst": "ngsup_amt"}.get(line["tax_class"])
            if amount_key:
                group[amount_key] += int(line["taxable"])

    hsn_b2b, hsn_b2c = [], []
    for (recipient_type, hsn, uqc, rate), group in sorted(hsn_groups.items()):
        if group["qty_milli"] < 0:
            blockers.append(_block("hsn_negative_net", CAT_UNMAPPED,
                                   f"HSN {hsn} UQC {uqc} rate {rate}: net quantity is negative in this period - shape unobserved",
                                   current_value={"hsn": hsn, "uqc": uqc, "rate_bp": rate, "net_qty_milli": group["qty_milli"]},
                                   correction={"type": "none", "route": "Returns in this period exceed sales for the group; "
                                                                         "negative HSN rows need a verified sample."}))
            continue
        if group["qty_milli"] == 0:
            continue
        entry = {"num": 0, "hsn_sc": hsn, "desc": group["desc"], "uqc": uqc, "qty": _qty(group["qty_milli"]),
                 "rt": _rate(rate), "txval": _money(group["taxable"]), "iamt": _money(group["igst"]),
                 "camt": _money(group["cgst"]), "samt": _money(group["sgst"]), "csamt": 0}
        (hsn_b2b if recipient_type == "registered" else hsn_b2c).append(entry)
    for entries in (hsn_b2b, hsn_b2c):
        for number, entry in enumerate(entries, start=1):
            entry["num"] = number

    doc_det = []
    if bills:
        series = {}
        for bill in bills:
            head, sep, tail = bill["invoice_no"].rpartition("/")
            if not sep or not tail.isdigit():
                blockers.append(_block("doc_issue_invoice_serial", CAT_SOURCE,
                                       f"invoice {bill['invoice_no']}: serial number not parseable for Documents Issued",
                                       invoice_no=bill["invoice_no"],
                                       current_value={"invoice_no": bill["invoice_no"]},
                                       correction={"type": "none", "route": "Invoice numbers come from the posting sequence and "
                                                                           "issued invoices are never renumbered; handle this period outside the draft."}))
                continue
            series.setdefault(head, []).append((int(tail), bill))
        docs = []
        for number, head in enumerate(sorted(series), start=1):
            ordered = sorted(series[head], key=lambda pair: pair[0])
            total = len(ordered)
            # A void is a posted full return with a credit note, not a cancellation of an
            # issued invoice serial. V4 has no invoice-cancellation record, so cancel is 0
            # until a controlled cancellation record exists. Issued bills stay counted in
            # their issue period; the void credit note is counted in its own return period.
            cancelled = 0
            docs.append({"num": number, "from": ordered[0][1]["invoice_no"], "to": ordered[-1][1]["invoice_no"],
                         "totnum": total, "cancel": cancelled, "net_issue": total - cancelled})
        if docs:
            doc_det.append({"doc_num": DOC_NUM_INVOICES, "doc_typ": DOC_TYP_INVOICES, "docs": docs})

    if returns:
        parsed, prefixes = [], set()
        for ret in returns:
            head, sep, tail = ret["return_no"].rpartition("/")
            if not sep or not tail.isdigit():
                blockers.append(_block("doc_issue_credit_serial", CAT_SOURCE,
                                       f"credit note {ret['return_no']}: serial not parseable for Documents Issued",
                                       invoice_no=ret["orig_inum"],
                                       current_value={"return_no": ret["return_no"]},
                                       correction={"type": "none", "route": "Credit-note numbers come from the posting sequence and "
                                                                           "issued notes are never renumbered."}))
                continue
            prefixes.add(head)
            parsed.append((int(tail), ret["return_no"]))
        if len(prefixes) > 1:
            blockers.append(_block("doc_issue_credit_multiple_series", CAT_UNMAPPED,
                                   "credit notes span multiple number series in one period - Documents Issued shape unobserved",
                                   current_value={"series": sorted(prefixes)},
                                   correction={"type": "none", "route": "Only the single-series case is sampled (sections3); "
                                                                         "multi-series counting needs a verified sample."}))
        elif parsed and len(parsed) == len(returns):
            ordered = sorted(parsed)
            doc_det.append({"doc_num": DOC_NUM_CREDIT_NOTE, "doc_typ": DOC_TYP_CREDIT_NOTE,
                            "docs": [{"num": 1, "from": ordered[0][1], "to": ordered[-1][1],
                                      "totnum": len(ordered), "cancel": 0, "net_issue": len(ordered)}]})

    payload = {"gstin": shop_gstin, "fp": f"{start[5:7]}{start[0:4]}",
               "version": VERSION_LITERAL, "hash": HASH_LITERAL}
    if b2b_groups:
        payload["b2b"] = [{"ctin": ctin, "inv": b2b_groups[ctin]} for ctin in sorted(b2b_groups)]
    if b2cl_groups:
        payload["b2cl"] = [{"pos": pos, "inv": b2cl_groups[pos]} for pos in sorted(b2cl_groups)]
    if b2cs:
        payload["b2cs"] = b2cs
    nil_inv = [{"sply_ty": sply_ty, "expt_amt": _money(nil_groups[sply_ty]["expt_amt"]),
                "nil_amt": _money(nil_groups[sply_ty]["nil_amt"]),
                "ngsup_amt": _money(nil_groups[sply_ty]["ngsup_amt"])}
               for sply_ty in QUADRANT_ORDER if sply_ty in nil_groups
               and any(nil_groups[sply_ty].values())]
    if nil_inv:
        payload["nil"] = {"inv": nil_inv}
    if cdnr_groups:
        payload["cdnr"] = [{"ctin": ctin, "nt": cdnr_groups[ctin]} for ctin in sorted(cdnr_groups)]
    if cdnur:
        payload["cdnur"] = cdnur
    if doc_det:
        payload["doc_issue"] = {"doc_det": doc_det}
    hsn = {}
    if hsn_b2b:
        hsn["hsn_b2b"] = hsn_b2b
    if hsn_b2c:
        hsn["hsn_b2c"] = hsn_b2c
    if hsn:
        payload["hsn"] = hsn

    schema_issues = _schema_issues(payload)
    if schema_issues:
        blockers.append(_block("schema_check_failed", CAT_UNMAPPED,
                               "generated payload fails the observed GSTN shape check: " + "; ".join(schema_issues[:6]),
                               current_value={"issues": schema_issues},
                               correction={"type": "none", "route": "Serializer output does not match the verified sample shapes; "
                                                                     "do not download until the mapping is corrected in code."}))
    meta = _meta(start, end, shop_gstin, blockers, schema_issues)
    ready = not blockers
    return (payload if ready else None), meta, blockers, _draft_corrections(db, start, end)


def preview_gstr1(db, period_type: str, period_key: str, attestations=None) -> dict:
    """Preview-and-correct view: structured blockers, payload only when nothing blocks."""
    payload, meta, blockers, corrections = _collect(db, period_type, period_key, attestations)
    return {"payload": payload, "meta": meta, "blockers": blockers,
            "draft_corrections": corrections, "ready_to_download": not blockers}


def build_gstr1(db, period_type: str, period_key: str, attestations=None) -> dict:
    """Serialize one period's draft GSTR-1 payload. Returns {"payload": ..., "meta": ...}.

    Raises ServiceError(409) with every blocker found; never guesses missing data.
    The error carries .blockers (structured) for the preview API. Filing readiness
    stays not_ready_to_file regardless of a successful draft.
    """
    payload, meta, blockers, _corrections = _collect(db, period_type, period_key, attestations)
    if blockers:
        messages = [b["message"] for b in blockers]
        error = ServiceError(409, "GSTR-1 draft blocked: " + "; ".join(messages[:12])
                             + (f" (+{len(messages) - 12} more)" if len(messages) > 12 else ""))
        error.blockers = blockers
        raise error
    return {"payload": payload, "meta": meta}
