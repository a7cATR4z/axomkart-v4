"""Shared helpers for the C6 services: clock, roles, ledger balances, idempotency and the audit log.

Since M3 the acting user is the logged-in user (the API fills it in; request bodies cannot name it) and a second person
approving (approved_by / override_by) is verified by their own PIN. The role checks below are unchanged.
"""
import hashlib
import json
from datetime import date, timedelta

from app.services.errors import ServiceError
from app.services.ledger import now_ist, require_active_user

VERIFIED = "verified_by_login_or_pin"
AUTH_NOTE = ("Recorded against the logged-in user (M3 PIN authentication). An approver other than the logged-in user "
             "was verified by their own PIN.")


def now() -> str:
    return now_ist()


def today_ist() -> str:
    return now()[:10]


def request_hash(body: dict) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def require_key(value: str | None) -> str:
    key = (value or "").strip()
    if not key or len(key) > 200:
        raise ServiceError(422, "An Idempotency-Key header of 1 to 200 characters is required")
    return key


def real_date(value: str, label: str) -> date:
    try:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except ValueError:
        raise ServiceError(422, f"{label} must be a real date written YYYY-MM-DD") from None


def require_role(db, user_id: int, allowed: tuple[str, ...], label: str) -> None:
    """The user must exist and be active (400 otherwise) and hold one of the roles (403 otherwise)."""
    require_active_user(db, user_id, label)
    role = db.one("SELECT role FROM users WHERE id = :id", {"id": user_id})["role"]
    if role not in allowed:
        raise ServiceError(403, f"{label} must be an active {' or '.join(allowed)}")


def locked_through(db) -> str:
    row = db.one("SELECT value FROM settings WHERE key = 'period_locked_through'")
    return (row["value"] if row else "") or ""


def require_open_period(db, entry_date: str) -> None:
    """The journal trigger refuses a locked date too, but a posting with no journal (zero variance) needs this check."""
    locked = locked_through(db)
    if locked and locked >= entry_date:
        raise ServiceError(400, f"The accounting period is locked through {locked}")


def require_opening_gst_resolved(db) -> None:
    """Do not settle GST against an opening journal whose pre-launch position was not verified."""
    opening = db.one("SELECT id FROM journal_entries WHERE source_type = 'opening' AND reverses_entry_id IS NULL")
    if opening is None:
        return  # owner decision: a fresh database may operate without a brought-forward opening position
    if opening_gst_status(db, opening["id"]) != "verified":
        raise ServiceError(409, "The opening GST position is unresolved; restore a pre-opening backup and post/import a verified GST position "
                                "before GST set-off or payment")


def opening_gst_status(db, entry_id: int) -> str:
    """Require the setting and immutable opening-journal memo to agree before trusting the attestation."""
    row = db.one("SELECT value FROM settings WHERE key = 'gst_opening_status'")
    entry = db.one("SELECT memo FROM journal_entries WHERE id = :id", {"id": entry_id})
    if row is None or entry is None or row["value"] not in ("verified", "unresolved"):
        return "unresolved"
    marker = f"GST position {row['value']}"
    return row["value"] if marker in (entry["memo"] or "") else "unresolved"


def ledger_net(db, code: str, *, upto: str | None = None, before: str | None = None) -> int:
    """Debit minus credit of posted journal lines for one account, optionally through a date or before a date."""
    sql = ("SELECT COALESCE(SUM(l.debit), 0) - COALESCE(SUM(l.credit), 0) AS n FROM journal_lines l "
           "JOIN journal_entries e ON e.id = l.entry_id JOIN accounts a ON a.id = l.account_id "
           "WHERE e.status = 'posted' AND a.code = :c")
    params = {"c": code}
    if upto is not None:
        sql += " AND e.entry_date <= :upto"
        params["upto"] = upto
    if before is not None:
        sql += " AND e.entry_date < :before"
        params["before"] = before
    return db.one(sql, params)["n"]


def income_expense_balances(db, upto: str) -> list[dict]:
    """Every Income or Expense account whose balance through `upto` is not zero: {code, type, net} with net = debit - credit."""
    return db.all(
        "SELECT a.code AS code, a.type AS type, SUM(l.debit) - SUM(l.credit) AS net FROM journal_lines l "
        "JOIN journal_entries e ON e.id = l.entry_id JOIN accounts a ON a.id = l.account_id "
        "WHERE e.status = 'posted' AND e.entry_date <= :upto AND a.type IN ('Income', 'Expense') "
        "GROUP BY a.id HAVING SUM(l.debit) - SUM(l.credit) <> 0 ORDER BY a.code", {"upto": upto})


def draft_purchases_through(db, last_date: str) -> list[dict]:
    return db.all("SELECT id, bill_no, bill_date FROM purchases WHERE status = 'draft' AND bill_date <= :d ORDER BY id LIMIT 10",
                  {"d": last_date})


def require_cash(db, amount: int, on: str) -> None:
    held = ledger_net(db, "1000", upto=on)
    if amount > held:
        raise ServiceError(400, f"Not enough cash in the ledger: {held} paise held, {amount} paise needed")


def audit(db, *, user_id: int, action: str, reference: str, details: dict, amount: int | None = None) -> int:
    return db.execute(
        "INSERT INTO audit_log(user_id, action, reference, details, amount) VALUES (:u, :a, :r, :d, :m)",
        {"u": user_id, "a": action, "r": reference, "d": json.dumps(details, sort_keys=True), "m": amount}).lastrowid


def replay(db, key: str, endpoint: str, digest: str) -> dict | None:
    """Inside the write lock: the stored response when this key was already used for the identical request."""
    prior = db.one("SELECT endpoint, request_hash, ref_id FROM idempotency_keys WHERE idempotency_key = :k", {"k": key})
    if prior is None:
        return None
    if prior["endpoint"] != endpoint or prior["request_hash"] != digest:
        raise ServiceError(409, "This Idempotency-Key was already used for a different request")
    return json.loads(db.one("SELECT details FROM audit_log WHERE id = :i", {"i": prior["ref_id"]})["details"])


def finish(db, *, key: str, endpoint: str, digest: str, user_id: int, action: str, reference: str, document: dict,
           amount: int | None = None) -> dict:
    """Write the audit row (it holds the exact response, so a replay returns it unchanged) and the idempotency key."""
    audit_id = audit(db, user_id=user_id, action=action, reference=reference, details=document, amount=amount)
    db.execute(
        "INSERT INTO idempotency_keys(idempotency_key, endpoint, request_hash, ref_table, ref_id, created_at) "
        "VALUES (:k, :e, :h, 'audit_log', :r, :at)",
        {"k": key, "e": endpoint, "h": digest, "r": audit_id, "at": now()})
    return document


def last_march_31_on_or_before(day: date) -> date:
    candidate = date(day.year, 3, 31)
    return candidate if candidate <= day else date(day.year - 1, 3, 31)


def next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()
