"""Period lock (C6): the API can only move settings.period_locked_through forward.

There is no reopen: lowering or clearing the lock needs authenticated approval, which arrives with M3. The database trigger
je_period_lock refuses any journal dated on or before the lock; the services also check it where a posting has no journal.
The lock cannot pass the end of a financial year (31 March) whose income and expense accounts have not been closed, because
the year-end closing journal is dated that day and a locked day cannot be posted to.
"""
from datetime import date

from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import atomic

ADVANCERS = ("owner", "manager")


def current(db) -> dict:
    value = support.locked_through(db)
    return {"locked_through": value or None, "authentication_note": support.AUTH_NOTE}


def advance(db, body: dict) -> dict:
    target = body["locked_through"]
    support.real_date(target, "locked_through")
    with atomic(db, immediate=True):
        support.require_role(db, body["user_id"], ADVANCERS, "Locking user")
        if target >= support.today_ist():
            raise ServiceError(400, "The lock can only cover days before today")
        locked = support.locked_through(db)
        if locked and target == locked:
            return {**current(db), "changed": False}
        if locked and target < locked:
            raise ServiceError(409, f"The period is locked through {locked}. Moving the lock back (reopening) is not available "
                                    "until authenticated approval exists (M3)")
        drafts = support.draft_purchases_through(db, target)
        if drafts:
            names = ", ".join(f"{d['bill_no']} ({d['bill_date']})" for d in drafts)
            raise ServiceError(409, f"Draft purchases dated on or before {target} must be posted or discarded first: {names}")
        year_end = support.last_march_31_on_or_before(date.fromisoformat(target)).isoformat()
        if support.income_expense_balances(db, year_end):
            raise ServiceError(409, f"The financial year ending {year_end} has not been closed. Close it before locking through {target}")
        if db.one("SELECT 1 AS x FROM settings WHERE key = 'period_locked_through'"):
            db.execute("UPDATE settings SET value = :v WHERE key = 'period_locked_through'", {"v": target})
        else:
            db.execute("INSERT INTO settings(key, value) VALUES ('period_locked_through', :v)", {"v": target})
        support.audit(db, user_id=body["user_id"], action="period_lock_advance", reference=target,
                      details={"from": locked or None, "to": target, "approval_status": support.UNVERIFIED,
                               "authentication_note": support.AUTH_NOTE})
        return {**current(db), "changed": True}
