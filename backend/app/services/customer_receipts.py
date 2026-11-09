"""Customer receipts, allocations, and receivables readouts."""
from app.services.errors import ServiceError
from app.services.ledger import MODE_ACCOUNT, atomic, next_document_no, now_ist, post_journal, require_active_user

RECEIPT_COLUMNS = "id, receipt_no, received_at, customer_id, amount, mode, notes, cashier_id"


def _allocations(db, receipt_id: int) -> list[dict]:
    return db.all(
        "SELECT id, receipt_id, bill_id, amount, allocated_at, allocated_by "
        "FROM receipt_allocations WHERE receipt_id = :id ORDER BY id",
        {"id": receipt_id},
    )


def get_receipt(db, receipt_id: int) -> dict:
    receipt = db.one(f"SELECT {RECEIPT_COLUMNS} FROM customer_receipts WHERE id = :id", {"id": receipt_id})
    if receipt is None:
        raise ServiceError(404, "Customer receipt not found")
    receipt["allocations"] = _allocations(db, receipt_id)
    receipt["unallocated"] = receipt["amount"] - sum(a["amount"] for a in receipt["allocations"])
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


def create_receipt(db, body: dict) -> dict:
    received_at = body.get("received_at") or now_ist()
    allocations = body.get("allocations") or []
    bill_ids = [a["bill_id"] for a in allocations]
    if len(set(bill_ids)) != len(bill_ids):
        raise ServiceError(422, "List each bill once per receipt")

    with atomic(db, immediate=True):
        if db.one("SELECT id FROM customers WHERE id = :id", {"id": body["customer_id"]}) is None:
            raise ServiceError(400, "Customer not found")
        _check_cashier(db, body["cashier_id"])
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
    return get_receipt(db, receipt_id)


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
        "COALESCE(cu.on_account,0) AS on_account "
        "FROM customer_balance cb LEFT JOIN customer_unallocated cu ON cu.customer_id=cb.customer_id "
        "ORDER BY cb.customer_id"
    )


def receivable(db, customer_id: int) -> dict:
    row = db.one(
        "SELECT cb.customer_id, cb.code, cb.name, cb.balance, "
        "COALESCE((SELECT SUM(l.debit-l.credit) FROM journal_lines l "
        "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
        "WHERE a.code='1200' AND l.party_type='customer' AND l.party_id=cb.customer_id AND e.status='posted'),0) AS ledger_balance, "
        "COALESCE((SELECT cu.on_account FROM customer_unallocated cu WHERE cu.customer_id=cb.customer_id),0) AS on_account "
        "FROM customer_balance cb WHERE cb.customer_id = :id",
        {"id": customer_id},
    )
    if row is None:
        raise ServiceError(404, "Customer not found")
    row["difference"] = row["ledger_balance"] - row["balance"]
    row["ok"] = row["difference"] == 0
    return row
