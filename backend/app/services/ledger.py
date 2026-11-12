"""Shared helpers: transactions, the clock, document numbers, user checks and journal posting."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from app.services.errors import ServiceError

IST = timezone(timedelta(hours=5, minutes=30))

# Cash goes to 1000; every other way of paying goes to Bank/UPI 1010 (placeholder chart of accounts).
MODE_ACCOUNT = {"cash": "1000", "upi": "1010", "card": "1010", "bank": "1010"}


def now_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def atomic(db, *, immediate: bool = False):
    """Commit when the block finishes; roll everything back if anything fails."""
    try:
        if immediate:
            db.begin_immediate()
        yield
        db.commit()
    except db.integrity_errors as exc:
        db.rollback()
        message = db.error_text(exc)
        raise ServiceError(409 if "UNIQUE constraint failed" in message else 400, message) from exc
    except db.operational_errors as exc:
        db.rollback()
        message = db.error_text(exc).lower()
        if "locked" in message or "busy" in message:
            raise ServiceError(503, "The store is busy with another write. Wait a moment and retry.") from exc
        raise
    except BaseException:
        db.rollback()
        raise


def require_active_user(db, user_id: int, role_label: str = "User") -> None:
    user = db.one("SELECT active FROM users WHERE id = :id", {"id": user_id})
    if user is None:
        raise ServiceError(400, f"{role_label} not found")
    if not user["active"]:
        raise ServiceError(400, f"{role_label} is not active")


def next_document_no(db, document_type: str, prefix: str) -> str:
    """Next number of a sequence. The UPDATE takes the write lock first, so two requests cannot get the same number."""
    db.execute(
        "INSERT OR IGNORE INTO document_sequences(document_type, prefix, next_number) VALUES (:t, :p, 1)",
        {"t": document_type, "p": prefix},
    )
    db.execute(
        "UPDATE document_sequences SET next_number = next_number + 1 WHERE document_type = :t",
        {"t": document_type},
    )
    row = db.one(
        "SELECT prefix, next_number - 1 AS n FROM document_sequences WHERE document_type = :t",
        {"t": document_type},
    )
    return f"{row['prefix']}{row['n']}"


def post_journal(db, *, journal_no, entry_date, source_type, source_ref, memo, posted_by, lines, reverses_entry_id=None) -> int:
    """Write a balanced journal entry and post it. lines = (account_code, debit, credit, party_type, party_id).

    Zero-amount lines are skipped. The database refuses an unbalanced, locked-period or duplicate-source entry.
    """
    entry_id = db.execute(
        "INSERT INTO journal_entries(journal_no, entry_date, source_type, source_ref, memo, posted_by, reverses_entry_id) "
        "VALUES (:no, :d, :st, :sr, :memo, :by, :rev)",
        {"no": journal_no, "d": entry_date, "st": source_type, "sr": source_ref, "memo": memo, "by": posted_by,
         "rev": reverses_entry_id},
    ).lastrowid
    for code, debit, credit, party_type, party_id in lines:
        if debit == 0 and credit == 0:
            continue
        db.execute(
            "INSERT INTO journal_lines(entry_id, account_id, debit, credit, party_type, party_id) "
            "VALUES (:e, (SELECT id FROM accounts WHERE code = :c), :dr, :cr, :pt, :pi)",
            {"e": entry_id, "c": code, "dr": debit, "cr": credit, "pt": party_type, "pi": party_id},
        )
    db.execute("UPDATE journal_entries SET status = 'posted' WHERE id = :e", {"e": entry_id})
    return entry_id
