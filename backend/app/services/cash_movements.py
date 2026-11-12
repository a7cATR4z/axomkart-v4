"""Owner drawings and cash-to-bank deposits (C6), so neither is ever counted as a cash variance.

Each is one balanced journal entry; there is no header table, so the document is the journal entry itself
(source_type 'owner_drawing' or 'bank_deposit', source_ref = the number in OD-n / BD-n).
  owner drawing: Dr 3200 Owner Drawings, Cr 1000 Cash      (owner only)
  bank deposit:  Dr 1010 Bank/UPI,      Cr 1000 Cash      (owner or manager)
A movement is dated today (never back-dated), cannot take more cash than the ledger holds, and is blocked by the period lock.
Bank-to-cash withdrawals and owner capital contributions are not built.
"""
from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import atomic, next_document_no, post_journal

ENDPOINT = "POST /api/cash-movements"
KINDS = {
    "owner_drawing": {"prefix": "OD-", "debit": "3200", "roles": ("owner",), "label": "Owner drawing"},
    "bank_deposit": {"prefix": "BD-", "debit": "1010", "roles": ("owner", "manager"), "label": "Bank deposit"},
}
BY_PREFIX = {v["prefix"]: k for k, v in KINDS.items()}


def _document(db, entry: dict) -> dict:
    amount = db.one("SELECT COALESCE(SUM(debit), 0) AS a FROM journal_lines WHERE entry_id = :e", {"e": entry["id"]})["a"]
    spec = KINDS[entry["source_type"]]
    return {"document_no": f"{spec['prefix']}{entry['source_ref']}", "kind": entry["source_type"], "entry_date": entry["entry_date"],
            "amount": amount, "memo": entry["memo"], "user_id": entry["posted_by"], "journal_no": entry["journal_no"],
            "journal_entry_id": entry["id"], "authentication_note": support.AUTH_NOTE}


ENTRY = "SELECT id, journal_no, entry_date, source_type, source_ref, memo, posted_by FROM journal_entries"


def get_movement(db, document_no: str) -> dict:
    for prefix, kind in BY_PREFIX.items():
        if document_no.startswith(prefix) and document_no[len(prefix):].isdigit():
            entry = db.one(f"{ENTRY} WHERE source_type = :t AND source_ref = :r AND reverses_entry_id IS NULL",
                           {"t": kind, "r": document_no[len(prefix):]})
            if entry:
                return _document(db, entry)
    raise ServiceError(404, "Cash movement not found")


def list_movements(db, limit: int) -> list[dict]:
    rows = db.all(f"{ENTRY} WHERE source_type IN ('owner_drawing', 'bank_deposit') ORDER BY id DESC LIMIT :limit", {"limit": limit})
    return [_document(db, r) for r in rows]


def create_movement(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    digest = support.request_hash(body)
    spec = KINDS[body["kind"]]
    with atomic(db, immediate=True):
        prior = support.replay(db, key, ENDPOINT, digest)
        if prior is not None:
            return prior, True
        support.require_role(db, body["user_id"], spec["roles"], "Posting user")
        today = support.today_ist()
        support.require_open_period(db, today)
        support.require_cash(db, body["amount"], today)
        number = int(next_document_no(db, body["kind"], spec["prefix"])[len(spec["prefix"]):])
        note = (body.get("memo") or "").strip()
        entry_id = post_journal(
            db, journal_no=f"JE-{spec['prefix']}{number}", entry_date=today, source_type=body["kind"], source_ref=str(number),
            memo=f"{spec['label']} {spec['prefix']}{number}" + (f": {note}" if note else ""), posted_by=body["user_id"],
            lines=[(spec["debit"], body["amount"], 0, None, None), ("1000", 0, body["amount"], None, None)])
        document = _document(db, db.one(f"{ENTRY} WHERE id = :id", {"id": entry_id}))
        support.finish(db, key=key, endpoint=ENDPOINT, digest=digest, user_id=body["user_id"], action="cash_movement",
                       reference=document["document_no"], document=document, amount=body["amount"])
        return document, False
