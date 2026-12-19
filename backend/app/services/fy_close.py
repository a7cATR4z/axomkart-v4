"""Financial-year close (C6): 1 April to 31 March.

One journal dated the last day of the year moves every Income and Expense account balance (through that date) to zero and puts
the net result in Retained Earnings 3100: profit is a credit to 3100, a loss a debit. Balance-sheet accounts, including Owner
Drawings 3200, are not touched, so their balances carry forward. fy_close.close_date is that last day. Net sales = 4000 + 4100;
cogs = 5000; expenses = every other Expense account; net_profit = all income less all expense (so it also includes Bill
Round-Off 4900 income).

Rules: owner only; the year must have ended; years close in order (an earlier year must leave no Income or Expense balance);
no draft purchase dated inside the year; the period must not already be locked through the last day. On success the lock moves
to the last day in the same transaction, because the books for that year must not change afterwards. Reopening needs M3.
The trial_balance view is cumulative, so a profit-and-loss report for a closed year must leave out source_type 'fy_close' entries.
"""
from datetime import date, timedelta

from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import atomic, post_journal

ENDPOINT = "POST /api/fy-close"
COLUMNS = "id, fy_label, close_date, net_sales, cogs, expenses, net_profit, journal_entry_id, closed_by, notes"


def bounds(label: str) -> tuple[str, str]:
    """('2026-27') -> ('2026-04-01', '2027-03-31'). The label must be a real financial year."""
    try:
        year = int(label[:4])
        if len(label) != 7 or label[4] != "-" or int(label[5:]) != (year + 1) % 100 or not (2000 <= year <= 2998):
            raise ValueError
    except (ValueError, TypeError):
        raise ServiceError(422, "fy_label must look like 2026-27 (1 April 2026 to 31 March 2027)") from None
    return date(year, 4, 1).isoformat(), date(year + 1, 3, 31).isoformat()


def _day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def _label(year: int) -> str:
    return f"{year}-{(year + 1) % 100:02d}"


def _document(db, row: dict) -> dict:
    start, _ = bounds(row["fy_label"])
    entry = db.one("SELECT journal_no FROM journal_entries WHERE id = :id", {"id": row["journal_entry_id"]})
    return {**row, "fy_start": start, "journal_no": entry["journal_no"] if entry else None, "authentication_note": support.AUTH_NOTE}


def get_close(db, label: str) -> dict:
    row = db.one(f"SELECT {COLUMNS} FROM fy_close WHERE fy_label = :l", {"l": label})
    if row is None:
        raise ServiceError(404, "Financial year close not found")
    return _document(db, row)


def list_closes(db) -> list[dict]:
    return [_document(db, r) for r in db.all(f"SELECT {COLUMNS} FROM fy_close ORDER BY close_date DESC")]


def close_year(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    digest = support.request_hash(body)
    label = body["fy_label"]
    start, end = bounds(label)
    with atomic(db, immediate=True):
        prior = support.replay(db, key, ENDPOINT, digest)
        if prior is not None:
            return prior, True
        support.require_role(db, body["user_id"], ("owner",), "Closing user")
        if end >= support.today_ist():
            raise ServiceError(409, f"The financial year {label} has not ended yet (it ends {end})")
        if db.one("SELECT 1 AS x FROM fy_close WHERE fy_label = :l", {"l": label}):
            raise ServiceError(409, f"The financial year {label} is already closed")
        locked = support.locked_through(db)
        if locked and locked >= end:
            raise ServiceError(409, f"The period is already locked through {locked}, so the closing entry dated {end} cannot be posted")
        drafts = support.draft_purchases_through(db, end)
        if drafts:
            names = ", ".join(f"{d['bill_no']} ({d['bill_date']})" for d in drafts)
            raise ServiceError(409, f"Draft purchases dated in {label} must be posted or discarded first: {names}")
        year = int(label[:4])
        if support.income_expense_balances(db, _day_before(start)):
            raise ServiceError(409, f"Close the previous financial year {_label(year - 1)} first")
        balances = support.income_expense_balances(db, end)
        if not balances:
            raise ServiceError(409, f"Nothing to close: no Income or Expense balance through {end}")

        nets = {b["code"]: b["net"] for b in balances}
        profit = -sum(nets.values())
        net_sales = -(nets.get("4000", 0) + nets.get("4100", 0))
        cogs = nets.get("5000", 0)
        expenses = sum(b["net"] for b in balances if b["type"] == "Expense" and b["code"] != "5000")
        lines = [(b["code"], max(-b["net"], 0), max(b["net"], 0), None, None) for b in balances]
        lines.append(("3100", max(-profit, 0), max(profit, 0), None, None))
        entry_id = post_journal(db, journal_no=f"JE-FYC-{label}", entry_date=end, source_type="fy_close", source_ref=label,
                                memo=f"Financial year {label} close: net {'profit' if profit >= 0 else 'loss'} {abs(profit)} to Retained Earnings",
                                posted_by=body["user_id"], lines=lines)
        db.execute(
            "INSERT INTO fy_close(fy_label, close_date, net_sales, cogs, expenses, net_profit, journal_entry_id, closed_by, notes) "
            "VALUES (:l, :d, :s, :c, :e, :p, :j, :by, :n)",
            {"l": label, "d": end, "s": net_sales, "c": cogs, "e": expenses, "p": profit, "j": entry_id, "by": body["user_id"],
             "n": body.get("notes")})
        db.execute("UPDATE settings SET value = :v WHERE key = 'period_locked_through'", {"v": end})
        document = {**get_close(db, label), "locked_through": end}
        support.finish(db, key=key, endpoint=ENDPOINT, digest=digest, user_id=body["user_id"], action="fy_close",
                       reference=label, document=document, amount=profit)
        return document, False
