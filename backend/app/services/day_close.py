"""Daily cash close (C6).

Expected cash is the Cash account 1000 balance of posted journal entries through the business date; opening cash is the
balance before that date. The counted cash is entered; the difference (counted - expected) is posted to Cash Over/Short 5800:
over  = Dr 1000, Cr 5800;  short = Dr 5800, Cr 1000. A zero difference posts no journal. After a close the ledger cash equals
the count, so the next close starts from what was counted. The whole close is one transaction.

Approval: a variance whose size is strictly greater than settings.cash_variance_pin_threshold, and every repeat close of a
date, needs an active owner or manager in approved_by: the logged-in user approving as themselves, or another person whose
own PIN was verified (M3). A date cannot be closed once a later date has been closed, so recorded opening cash stays true.
"""
from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import atomic, post_journal

ENDPOINT = "POST /api/day-close"
CLOSERS = ("owner", "manager", "cashier")
APPROVERS = ("owner", "manager")


def _threshold(db) -> int:
    row = db.one("SELECT value FROM settings WHERE key = 'cash_variance_pin_threshold'")
    value = (row["value"] if row else None) or ""
    if not value.isdigit():
        raise ServiceError(409, "Setting cash_variance_pin_threshold is missing or not a whole number of paise; fix it before closing")
    return int(value)


def _document(db, row: dict) -> dict:
    journal = db.one("SELECT journal_no FROM journal_entries WHERE source_type = 'day_close' AND source_ref = :r",
                     {"r": f"{row['business_date']}#{row['close_no']}"})
    return {**row, "journal_no": journal["journal_no"] if journal else None,
            "approval_status": support.VERIFIED if row["approved_by"] is not None else "not_required",
            "authentication_note": support.AUTH_NOTE}


COLUMNS = ("id, business_date, close_no, opening_cash, expected_cash, counted_cash, variance, approved_by, closed_by, closed_at")


def get_close(db, close_id: int) -> dict:
    row = db.one(f"SELECT {COLUMNS} FROM day_close WHERE id = :id", {"id": close_id})
    if row is None:
        raise ServiceError(404, "Day close not found")
    return _document(db, row)


def list_closes(db, business_date: str | None, limit: int) -> list[dict]:
    sql, params = f"SELECT {COLUMNS} FROM day_close", {"limit": limit}
    if business_date:
        sql += " WHERE business_date = :d"
        params["d"] = business_date
    return [_document(db, r) for r in db.all(sql + " ORDER BY id DESC LIMIT :limit", params)]


def preview_close(db, business_date: str, counted_cash: int | None) -> dict:
    """Read-only values used by the close screen; the POST recalculates everything under its write lock."""
    support.real_date(business_date, "business_date")
    if business_date > support.today_ist():
        raise ServiceError(400, "A day cannot be closed before it has started")
    support.require_open_period(db, business_date)
    if db.one("SELECT 1 AS x FROM day_close WHERE business_date > :d LIMIT 1", {"d": business_date}):
        raise ServiceError(409, "A later date is already closed; an earlier date cannot be closed after it")
    opening = support.ledger_net(db, "1000", before=business_date)
    expected = support.ledger_net(db, "1000", upto=business_date)
    close_no = db.one("SELECT COALESCE(MAX(close_no), 0) + 1 AS n FROM day_close WHERE business_date = :d",
                      {"d": business_date})["n"]
    threshold = _threshold(db)
    variance = counted_cash - expected if counted_cash is not None else None
    return {"business_date": business_date, "close_no": close_no, "opening_cash": opening, "expected_cash": expected,
            "counted_cash": counted_cash, "variance": variance, "approval_threshold": threshold,
            "approval_required": close_no > 1 or (variance is not None and abs(variance) > threshold)}


def close_day(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    """Returns (document, replayed)."""
    key = support.require_key(idempotency_key)
    digest = support.request_hash(body)
    business_date = body["business_date"]
    support.real_date(business_date, "business_date")
    with atomic(db, immediate=True):
        prior = support.replay(db, key, ENDPOINT, digest)
        if prior is not None:
            return prior, True
        support.require_role(db, body["closed_by"], CLOSERS, "Closing user")
        if business_date > support.today_ist():
            raise ServiceError(400, "A day cannot be closed before it has started")
        support.require_open_period(db, business_date)
        threshold = _threshold(db)
        if db.one("SELECT 1 AS x FROM day_close WHERE business_date > :d LIMIT 1", {"d": business_date}):
            raise ServiceError(409, "A later date is already closed; an earlier date cannot be closed after it")

        close_no = db.one("SELECT COALESCE(MAX(close_no), 0) + 1 AS n FROM day_close WHERE business_date = :d", {"d": business_date})["n"]
        opening = support.ledger_net(db, "1000", before=business_date)
        expected = support.ledger_net(db, "1000", upto=business_date)
        counted = body["counted_cash"]
        variance = counted - expected

        approver = body.get("approved_by")
        needed = close_no > 1 or abs(variance) > threshold
        if approver is not None:
            support.require_role(db, approver, APPROVERS, "Approver")
        elif needed:
            why = "closing a date again" if close_no > 1 else f"a variance of {variance} paise above the {threshold} paise threshold"
            raise ServiceError(403, f"{why.capitalize()} needs an active owner or manager in approved_by "
                                    "(yourself, or another person who gives approver_pin)")

        closed_at = support.now()
        close_id = db.execute(
            "INSERT INTO day_close(business_date, close_no, opening_cash, expected_cash, counted_cash, variance, approved_by, closed_by, closed_at) "
            "VALUES (:d, :n, :o, :e, :c, :v, :a, :by, :at)",
            {"d": business_date, "n": close_no, "o": opening, "e": expected, "c": counted, "v": variance, "a": approver,
             "by": body["closed_by"], "at": closed_at}).lastrowid
        if variance != 0:
            post_journal(
                db, journal_no=f"JE-DC-{business_date}-{close_no}", entry_date=business_date, source_type="day_close",
                source_ref=f"{business_date}#{close_no}", posted_by=body["closed_by"],
                memo=f"Cash over/short, day close {business_date} #{close_no}: expected {expected}, counted {counted}",
                lines=[("1000", max(variance, 0), max(-variance, 0), None, None),
                       ("5800", max(-variance, 0), max(variance, 0), None, None)])
        document = get_close(db, close_id)
        support.finish(db, key=key, endpoint=ENDPOINT, digest=digest, user_id=body["closed_by"], action="day_close",
                       reference=f"{business_date}#{close_no}", document=document, amount=variance)
        return document, False
