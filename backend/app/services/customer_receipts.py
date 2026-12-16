"""Customer receipts, allocations, and receivables readouts."""
from datetime import datetime

from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import MODE_ACCOUNT, atomic, next_document_no, now_ist, post_journal, require_active_user

RECEIPT_COLUMNS = "id, receipt_no, received_at, customer_id, amount, mode, notes, cashier_id"
CREATE_ENDPOINT = "POST /api/customer-receipts"


def _allocations(db, receipt_id: int) -> list[dict]:
    return db.all(
        "SELECT a.id, a.receipt_id, a.bill_id, a.amount, a.allocated_at, a.allocated_by, "
        "b.invoice_no AS bill_ref "
        "FROM receipt_allocations a LEFT JOIN bills b ON b.id = a.bill_id "
        "WHERE a.receipt_id = :id ORDER BY a.id",
        {"id": receipt_id},
    )


def get_receipt(db, receipt_id: int) -> dict:
    receipt = db.one(f"SELECT {RECEIPT_COLUMNS} FROM customer_receipts WHERE id = :id", {"id": receipt_id})
    if receipt is None:
        raise ServiceError(404, "Customer receipt not found")
    receipt["allocations"] = _allocations(db, receipt_id)
    receipt["unallocated"] = receipt["amount"] - sum(a["amount"] for a in receipt["allocations"])
    return receipt


def voucher(db, receipt_id: int) -> dict:
    """Read-only printable-voucher payload: the saved receipt, its party, who recorded it, and bill references."""
    receipt = get_receipt(db, receipt_id)
    receipt["party"] = db.one(
        "SELECT code, name, phone, address FROM customers WHERE id = :id", {"id": receipt["customer_id"]}
    ) or {}
    cashier = db.one("SELECT name FROM users WHERE id = :id", {"id": receipt["cashier_id"]})
    receipt["recorded_by"] = cashier["name"] if cashier else None
    receipt["allocated_total"] = sum(a["amount"] for a in receipt["allocations"])
    return receipt


def list_receipts(db, customer_id: int | None) -> list[dict]:
    sql = (
        f"SELECT {RECEIPT_COLUMNS}, amount - COALESCE((SELECT SUM(amount) FROM receipt_allocations a "
        "WHERE a.receipt_id = r.id), 0) AS unallocated FROM customer_receipts r"
    )
    params = {}
    if customer_id is not None:
        sql += " WHERE customer_id = :customer"
        params["customer"] = customer_id
    return db.all(sql + " ORDER BY id DESC", params)


def _check_cashier(db, user_id: int) -> None:
    require_active_user(db, user_id, "Cashier")
    if db.one("SELECT role FROM users WHERE id = :id", {"id": user_id})["role"] == "viewer":
        raise ServiceError(400, "A viewer cannot record customer receipts")


def _insert_allocation(db, receipt_id: int, bill_id: int, amount: int, user_id: int, at: str) -> None:
    # Frozen schema triggers enforce customer match, posted bill, receipt limit, and remaining bill due.
    db.execute(
        "INSERT INTO receipt_allocations(receipt_id, bill_id, amount, allocated_at, allocated_by) "
        "VALUES (:receipt, :bill, :amount, :at, :user)",
        {"receipt": receipt_id, "bill": bill_id, "amount": amount, "at": at, "user": user_id},
    )


def apply_on_account_to_bill(db, bill_id: int, customer_id: int, amount_due: int, user_id: int, at: str) -> int:
    """Apply oldest unallocated customer receipts to a newly posted credit bill, within its transaction."""
    receipts = db.all(
        "SELECT r.id, r.amount - COALESCE((SELECT SUM(a.amount) FROM receipt_allocations a "
        "WHERE a.receipt_id = r.id), 0) AS unallocated FROM customer_receipts r "
        "WHERE r.customer_id = :customer ORDER BY r.received_at, r.id",
        {"customer": customer_id},
    )
    remaining = int(amount_due)
    allocated = 0
    for receipt in receipts:
        available = int(receipt["unallocated"])
        if remaining <= 0:
            break
        if available <= 0:
            continue
        portion = min(remaining, available)
        _insert_allocation(db, receipt["id"], bill_id, portion, user_id, at)
        remaining -= portion
        allocated += portion
    return allocated


def apply_return_credit_to_bill(db, bill_id: int, customer_id: int, amount_due: int, user_id: int, at: str,
                                bill_ref: str) -> int:
    """Use the oldest unused credit-adjust return credit on a newly posted credit bill, in the bill's transaction.

    Receipt money already on account is applied first (unchanged behaviour); this only covers what is still due.
    `sales_return_credit` decides how much of each return its own bill already absorbed, so the same credit can
    never be counted against both its original bill and this one. One immutable row (source return, target bill,
    amount, date/time, actor) is written per application, and nothing is posted to the journal.
    """
    remaining = int(amount_due)
    if remaining <= 0:
        return 0
    credits = db.all(
        "SELECT sc.return_id, sc.return_no, sc.available_credit FROM sales_return_credit sc "
        "JOIN sales_returns r ON r.id = sc.return_id "
        "WHERE sc.customer_id = :customer AND sc.available_credit > 0 AND sc.bill_id <> :bill "
        "ORDER BY sc.return_at, sc.return_id",
        {"customer": customer_id, "bill": bill_id},
    )
    applied = 0
    for credit in credits:
        if remaining <= 0:
            break
        portion = min(remaining, int(credit["available_credit"]))
        if portion <= 0:
            continue
        db.execute(
            "INSERT INTO sales_return_allocations(return_id, bill_id, amount, applied_at, applied_by) "
            "VALUES (:return, :bill, :amount, :at, :user)",
            {"return": credit["return_id"], "bill": bill_id, "amount": portion, "at": at, "user": user_id},
        )
        support.audit(db, user_id=user_id, action="sales_return_credit_applied", reference=bill_ref,
                      details={"return_id": credit["return_id"], "return_no": credit["return_no"],
                               "bill_id": bill_id, "amount": portion}, amount=portion)
        remaining -= portion
        applied += portion
    return applied


def create_receipt(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    received_at = body.get("received_at") or now_ist()
    try:
        receipt_datetime = datetime.fromisoformat(received_at)
        current_datetime = datetime.strptime(now_ist(), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        raise ServiceError(422, "Receipt date must be a valid local date and time") from None
    if receipt_datetime.tzinfo is not None:
        raise ServiceError(422, "Receipt date must use the shop's local time")
    if receipt_datetime > current_datetime:
        raise ServiceError(400, "A customer receipt cannot be dated in the future")
    allocations = body.get("allocations") or []
    bill_ids = [a["bill_id"] for a in allocations]
    if len(set(bill_ids)) != len(bill_ids):
        raise ServiceError(422, "List each bill once per receipt")
    request_body = {
        "customer_id": body["customer_id"], "amount": body["amount"], "mode": body["mode"],
        "received_at": body.get("received_at"), "notes": body.get("notes"),
        "allocations": allocations, "user_id": body["cashier_id"],
    }
    digest = support.request_hash(request_body)

    with atomic(db, immediate=True):
        _check_cashier(db, body["cashier_id"])
        prior = support.replay(db, key, CREATE_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        if db.one("SELECT id FROM customers WHERE id = :id", {"id": body["customer_id"]}) is None:
            raise ServiceError(400, "Customer not found")
        support.require_open_period(db, received_at[:10])
        # No till-sufficiency check: a cash receipt is an inflow (debit Cash), unlike cash payments/outflows.
        receipt_no = next_document_no(db, "customer_receipt", "CR-")
        receipt_id = db.execute(
            "INSERT INTO customer_receipts(receipt_no, received_at, customer_id, amount, mode, notes, cashier_id) "
            "VALUES (:no, :at, :customer, :amount, :mode, :notes, :cashier)",
            {"no": receipt_no, "at": received_at, "customer": body["customer_id"], "amount": body["amount"],
             "mode": body["mode"], "notes": body.get("notes"), "cashier": body["cashier_id"]},
        ).lastrowid
        post_journal(
            db,
            journal_no=f"JE-CREC-{receipt_id}",
            entry_date=received_at[:10],
            source_type="customer_receipt",
            source_ref=receipt_no,
            memo=f"Customer receipt {receipt_no}",
            posted_by=body["cashier_id"],
            lines=[
                (MODE_ACCOUNT[body["mode"]], body["amount"], 0, None, None),
                ("1200", 0, body["amount"], "customer", body["customer_id"]),
            ],
        )
        for allocation in allocations:
            _insert_allocation(db, receipt_id, allocation["bill_id"], allocation["amount"],
                               body["cashier_id"], received_at)
        document = get_receipt(db, receipt_id)
        support.finish(db, key=key, endpoint=CREATE_ENDPOINT, digest=digest, user_id=body["cashier_id"],
                       action="customer_receipt", reference=document["receipt_no"], document=document,
                       amount=document["amount"])
        return document, False


def allocate(db, receipt_id: int, bill_id: int, amount: int, user_id: int) -> dict:
    with atomic(db, immediate=True):
        if db.one("SELECT id FROM customer_receipts WHERE id = :id", {"id": receipt_id}) is None:
            raise ServiceError(404, "Customer receipt not found")
        _check_cashier(db, user_id)
        _insert_allocation(db, receipt_id, bill_id, amount, user_id, now_ist())
    return get_receipt(db, receipt_id)


def outstanding(db, customer_id: int | None) -> list[dict]:
    sql, params = "SELECT * FROM bill_outstanding", {}
    if customer_id is not None:
        sql += " WHERE customer_id = :customer"
        params["customer"] = customer_id
    return db.all(sql + " ORDER BY bill_at, bill_id", params)


def unallocated(db, customer_id: int | None) -> list[dict]:
    sql, params = "SELECT customer_id, receipts_total, allocated_total, on_account FROM customer_unallocated", {}
    if customer_id is not None:
        sql += " WHERE customer_id = :customer"
        params["customer"] = customer_id
    return db.all(sql + " ORDER BY customer_id", params)


def receivables(db) -> list[dict]:
    return db.all(
        "SELECT cb.customer_id, cb.code, cb.name, cb.balance, "
        "COALESCE((SELECT SUM(l.debit-l.credit) FROM journal_lines l "
        "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
        "WHERE a.code='1200' AND l.party_type='customer' AND l.party_id=cb.customer_id AND e.status='posted'),0) AS ledger_balance, "
        "COALESCE(cu.on_account,0) AS on_account, "
        "COALESCE(crc.available_credit,0) AS return_credit, "
        "COALESCE(crc.applied_to_bills,0) AS return_credit_applied "
        "FROM customer_balance cb LEFT JOIN customer_unallocated cu ON cu.customer_id=cb.customer_id "
        "LEFT JOIN customer_return_credit crc ON crc.customer_id=cb.customer_id "
        "ORDER BY cb.customer_id"
    )


def receivable(db, customer_id: int) -> dict:
    row = db.one(
        "SELECT cb.customer_id, cb.code, cb.name, cb.balance, "
        "COALESCE((SELECT SUM(l.debit-l.credit) FROM journal_lines l "
        "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
        "WHERE a.code='1200' AND l.party_type='customer' AND l.party_id=cb.customer_id AND e.status='posted'),0) AS ledger_balance, "
        "COALESCE((SELECT cu.on_account FROM customer_unallocated cu WHERE cu.customer_id=cb.customer_id),0) AS on_account, "
        "COALESCE((SELECT crc.available_credit FROM customer_return_credit crc WHERE crc.customer_id=cb.customer_id),0) AS return_credit, "
        "COALESCE((SELECT crc.applied_to_bills FROM customer_return_credit crc WHERE crc.customer_id=cb.customer_id),0) AS return_credit_applied "
        "FROM customer_balance cb WHERE cb.customer_id = :id",
        {"id": customer_id},
    )
    if row is None:
        raise ServiceError(404, "Customer not found")
    row["difference"] = row["ledger_balance"] - row["balance"]
    row["ok"] = row["difference"] == 0
    return row
