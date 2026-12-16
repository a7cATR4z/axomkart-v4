"""Supplier payments: one payment, one journal entry, optional allocation to credit purchases."""
from datetime import datetime

from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import MODE_ACCOUNT, atomic, next_document_no, now_ist, post_journal, require_active_user

PAYMENT_COLUMNS = "id, payment_no, paid_at, supplier_id, amount, mode, notes, cashier_id"
CREATE_ENDPOINT = "POST /api/supplier-payments"


def _allocations(db, payment_id: int) -> list[dict]:
    return db.all(
        "SELECT a.id, a.payment_id, a.purchase_id, a.amount, a.allocated_at, a.allocated_by, "
        "p.bill_no AS purchase_ref "
        "FROM supplier_payment_allocations a LEFT JOIN purchases p ON p.id = a.purchase_id "
        "WHERE a.payment_id = :id ORDER BY a.id", {"id": payment_id})


def get_payment(db, payment_id: int) -> dict:
    payment = db.one(f"SELECT {PAYMENT_COLUMNS} FROM supplier_payments WHERE id = :id", {"id": payment_id})
    if payment is None:
        raise ServiceError(404, "Supplier payment not found")
    payment["allocations"] = _allocations(db, payment_id)
    payment["unallocated"] = payment["amount"] - sum(a["amount"] for a in payment["allocations"])
    return payment


def voucher(db, payment_id: int) -> dict:
    """Read-only printable-voucher payload: the saved payment, its party, who recorded it, and bill references."""
    payment = get_payment(db, payment_id)
    payment["party"] = db.one(
        "SELECT code, name, phone, address FROM suppliers WHERE id = :id", {"id": payment["supplier_id"]}
    ) or {}
    cashier = db.one("SELECT name FROM users WHERE id = :id", {"id": payment["cashier_id"]})
    payment["recorded_by"] = cashier["name"] if cashier else None
    payment["allocated_total"] = sum(a["amount"] for a in payment["allocations"])
    return payment


def list_payments(db, supplier_id: int | None) -> list[dict]:
    sql, params = f"SELECT {PAYMENT_COLUMNS} FROM supplier_payments", {}
    if supplier_id is not None:
        sql += " WHERE supplier_id = :s"
        params["s"] = supplier_id
    return db.all(sql + " ORDER BY id", params)


def _insert_allocation(db, payment_id: int, purchase_id: int, amount: int, user_id: int, at: str) -> None:
    # The database checks: same supplier, posted credit purchase, within the payment, within what is still owed.
    db.execute(
        "INSERT INTO supplier_payment_allocations(payment_id, purchase_id, amount, allocated_at, allocated_by) "
        "VALUES (:p, :pu, :a, :at, :by)",
        {"p": payment_id, "pu": purchase_id, "a": amount, "at": at, "by": user_id},
    )


def _check_payment_user(db, user_id: int) -> None:
    require_active_user(db, user_id, "Cashier")
    role = db.one("SELECT role FROM users WHERE id = :id", {"id": user_id})["role"]
    if role == "viewer":
        raise ServiceError(403, "A viewer cannot record supplier payments")


def create_payment(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    supplier = db.one("SELECT id FROM suppliers WHERE id = :id", {"id": body["supplier_id"]})
    if supplier is None:
        raise ServiceError(400, "Supplier not found")
    paid_at = body.get("paid_at") or now_ist()
    try:
        payment_datetime = datetime.fromisoformat(paid_at)
        current_datetime = datetime.strptime(now_ist(), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        raise ServiceError(422, "Payment date must be a valid local date and time") from None
    if payment_datetime.tzinfo is not None:
        raise ServiceError(422, "Payment date must use the shop's local time")
    if payment_datetime > current_datetime:
        raise ServiceError(400, "A supplier payment cannot be dated in the future")
    request_body = {
        "supplier_id": body["supplier_id"], "amount": body["amount"], "mode": body["mode"],
        "paid_at": body.get("paid_at"), "notes": body.get("notes"),
        "allocations": body.get("allocations") or [], "user_id": body["cashier_id"],
    }
    digest = support.request_hash(request_body)
    with atomic(db, immediate=True):
        _check_payment_user(db, body["cashier_id"])
        prior = support.replay(db, key, CREATE_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        support.require_open_period(db, paid_at[:10])
        if body["mode"] == "cash":
            support.require_cash(db, body["amount"], now_ist()[:10])
        payment_no = next_document_no(db, "SP", "SP-")
        payment_id = db.execute(
            "INSERT INTO supplier_payments(payment_no, paid_at, supplier_id, amount, mode, notes, cashier_id) "
            "VALUES (:no, :at, :s, :a, :m, :n, :c)",
            {"no": payment_no, "at": paid_at, "s": body["supplier_id"], "a": body["amount"], "m": body["mode"],
             "n": body.get("notes"), "c": body["cashier_id"]},
        ).lastrowid
        # Dr Supplier Payables (this supplier), Cr Cash / Bank.
        post_journal(
            db,
            journal_no=f"JE-SPAY-{payment_id}",
            entry_date=paid_at[:10],
            source_type="supplier_payment",
            source_ref=payment_no,
            memo=f"Payment {payment_no}",
            posted_by=body["cashier_id"],
            lines=[
                ("2000", body["amount"], 0, "supplier", body["supplier_id"]),
                (MODE_ACCOUNT[body["mode"]], 0, body["amount"], None, None),
            ],
        )
        for allocation in body.get("allocations") or []:
            _insert_allocation(db, payment_id, allocation["purchase_id"], allocation["amount"], body["cashier_id"], paid_at)
        document = get_payment(db, payment_id)
        support.finish(db, key=key, endpoint=CREATE_ENDPOINT, digest=digest, user_id=body["cashier_id"],
                       action="supplier_payment", reference=document["payment_no"], document=document,
                       amount=document["amount"])
        return document, False


def allocate(db, payment_id: int, purchase_id: int, amount: int, user_id: int) -> dict:
    get_payment(db, payment_id)  # 404 if missing
    with atomic(db, immediate=True):
        _check_payment_user(db, user_id)
        _insert_allocation(db, payment_id, purchase_id, amount, user_id, now_ist())
    return get_payment(db, payment_id)
