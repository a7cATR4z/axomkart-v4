"""Classifying posted 0% lines that were sold unresolved (Rev 3 section 9.1). The sale line is never edited: an append-only
correction is added and reports read it through gst_effective_line_class. Lines in a filed period are refused."""
import uuid

from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import atomic, now_ist

CLASSES = ("nil_rated", "exempt", "non_gst")
ROLES = ("owner", "manager")

_PENDING = (
    "SELECT l.id AS bill_line_id, b.id AS bill_id, b.invoice_no, substr(b.bill_at,1,10) AS bill_date, i.sku, l.product, "
    "l.qty_milli, l.taxable AS taxable_paise, "
    "COALESCE((SELECT SUM(rl.taxable) FROM sales_return_lines rl JOIN sales_returns r ON r.id=rl.return_id AND r.status='posted' "
    "WHERE rl.bill_line_id=l.id), 0) AS returned_taxable_paise "
    "FROM bill_lines l JOIN bills b ON b.id=l.bill_id AND b.status='posted' JOIN bill_gst g ON g.bill_id=b.id "
    "JOIN items i ON i.id=l.item_id JOIN gst_effective_line_class ec ON ec.bill_line_id=l.id "
    "WHERE l.gst_rate_bp=0 AND ec.tax_class IS NULL")


def pending(db, start: str | None = None, end: str | None = None) -> list[dict]:
    """Unresolved lines, optionally only those sold or returned between two dates."""
    sql, params = _PENDING, {}
    if start and end:
        sql += (" AND (substr(b.bill_at,1,10) BETWEEN :s AND :e OR EXISTS (SELECT 1 FROM sales_return_lines rl "
                "JOIN sales_returns r ON r.id=rl.return_id AND r.status='posted' WHERE rl.bill_line_id=l.id "
                "AND substr(r.return_at,1,10) BETWEEN :s AND :e))")
        params = {"s": start, "e": end}
    return db.all(sql + " ORDER BY b.id, l.id", params)


def classify(db, *, user_id: int, role: str, bill_line_ids: list[int], new_class: str, reason: str, confirm: bool) -> dict:
    """Without confirm: shows the affected lines and writes nothing. With confirm: all of them or none."""
    if role not in ROLES:
        raise ServiceError(403, "Only an owner or manager can classify sold lines")
    if new_class not in CLASSES:
        raise ServiceError(400, "Choose nil-rated, exempt or non-GST. A line that was really taxable cannot be repaired here.")
    reason = reason.strip()
    ids = sorted(set(bill_line_ids))
    if not reason or not ids:
        raise ServiceError(400, "Give the lines and a reason")
    with atomic(db, immediate=True):
        affected = []
        for line_id in ids:
            row = db.one(
                "SELECT l.id AS bill_line_id, b.invoice_no, substr(b.bill_at,1,10) AS bill_date, l.product, l.gst_rate_bp, "
                "l.taxable AS taxable_paise, ec.tax_class AS old_class, l.tax_class AS saved_class, g.bill_id AS snapshot "
                "FROM bill_lines l JOIN bills b ON b.id=l.bill_id AND b.status='posted' "
                "JOIN gst_effective_line_class ec ON ec.bill_line_id=l.id LEFT JOIN bill_gst g ON g.bill_id=b.id "
                "WHERE l.id=:id", {"id": line_id})
            if row is None or row["snapshot"] is None or row["gst_rate_bp"] != 0 or row["saved_class"] == "taxable":
                raise ServiceError(400, f"Line {line_id} is not a 0% line of a GST bill")
            if row["old_class"] == new_class:
                raise ServiceError(409, f"{row['invoice_no']}: the line already has that class")
            filed = db.one(
                "SELECT f.return_type, f.period_start, f.period_end FROM gst_filed_periods f "
                "WHERE NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id=f.id) AND ("
                ":day BETWEEN f.period_start AND f.period_end OR EXISTS (SELECT 1 FROM sales_return_lines rl "
                "JOIN sales_returns r ON r.id=rl.return_id AND r.status='posted' WHERE rl.bill_line_id=:id "
                "AND substr(r.return_at,1,10) BETWEEN f.period_start AND f.period_end)) LIMIT 1",
                {"day": row["bill_date"], "id": line_id})
            if filed is not None:
                raise ServiceError(409, f"{row['invoice_no']} falls in {filed['return_type']} {filed['period_start']} to "
                                        f"{filed['period_end']}, already filed. Amend it by hand with your accountant.")
            affected.append({k: row[k] for k in ("bill_line_id", "invoice_no", "bill_date", "product", "taxable_paise", "old_class")})
        result = {"new_class": new_class, "lines": affected, "total_taxable_paise": sum(a["taxable_paise"] for a in affected),
                  "saved": False}
        if not confirm:
            return result
        batch, at = uuid.uuid4().hex, now_ist()
        for row in affected:
            db.execute(
                "INSERT INTO gst_line_reclass(bill_line_id, old_class, new_class, reason, user_id, at, batch_ref) "
                "VALUES (:l, :o, :n, :r, :u, :at, :b)",
                {"l": row["bill_line_id"], "o": row["old_class"], "n": new_class, "r": reason, "u": user_id, "at": at, "b": batch})
        support.audit(db, user_id=user_id, action="gst_lines_classified", reference=batch,
                      details={"new_class": new_class, "bill_line_ids": ids, "reason": reason})
        result.update(saved=True, batch_ref=batch)
        return result
