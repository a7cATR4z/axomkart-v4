"""Shared master-data helpers."""
from app.services import c6_support
from app.services.db import Db
from app.services.ledger import atomic


def next_party_code(conn, table: str, sequence: str, prefix: str) -> str:
    if table not in {"customers", "suppliers"}:
        raise ValueError("Unsupported party table")
    db = Db(conn)
    with atomic(db, immediate=True):
        db.execute(
            "INSERT OR IGNORE INTO document_sequences(document_type,prefix,next_number) "
            "VALUES (:type,:prefix,1)",
            {"type": sequence, "prefix": prefix},
        )
        while True:
            db.execute(
                "UPDATE document_sequences SET next_number=next_number+1 WHERE document_type=:type",
                {"type": sequence},
            )
            row = db.one(
                "SELECT prefix,next_number-1 AS number FROM document_sequences WHERE document_type=:type",
                {"type": sequence},
            )
            code = f"{row['prefix']}{row['number']:03d}"
            if db.one(f"SELECT id FROM {table} WHERE code=:code", {"code": code}) is None:
                return code



def item_has_history(db, item_id: int) -> bool:
    """Check the item and its pack SKUs across stock, documents, returns and batches."""
    row = db.one(
        """
        WITH affected(item_id) AS (
            SELECT :item_id
            UNION
            SELECT id FROM items WHERE base_item_id = :item_id
        )
        SELECT EXISTS (
            SELECT 1 FROM stock_movements WHERE item_id IN (SELECT item_id FROM affected)
            UNION ALL SELECT 1 FROM bill_lines WHERE item_id IN (SELECT item_id FROM affected)
            UNION ALL SELECT 1 FROM purchase_lines WHERE item_id IN (SELECT item_id FROM affected)
            UNION ALL SELECT 1 FROM sales_return_lines WHERE item_id IN (SELECT item_id FROM affected)
            UNION ALL SELECT 1 FROM purchase_return_lines WHERE item_id IN (SELECT item_id FROM affected)
            UNION ALL SELECT 1 FROM item_batches WHERE item_id IN (SELECT item_id FROM affected)
        ) AS has_history
        """,
        {"item_id": item_id},
    )
    return bool(row and row["has_history"])


CUSTOMER_LOCK_MESSAGE = (
    "Customer has bills; GSTIN cannot change, and for a GSTIN customer name and address cannot change. "
    "Create a new customer code for a changed GSTIN."
)


def customer_has_bills(db, customer_id: int) -> bool:
    """Any bill row (open, posted or later voided) ties the customer's tax identity to history."""
    row = db.one(
        "SELECT EXISTS (SELECT 1 FROM bills WHERE customer_id = :customer_id) AS has_bills",
        {"customer_id": customer_id},
    )
    return bool(row and row["has_bills"])


def _blank(value) -> str:
    return (value or "").strip()


def customer_locked_fields(current: dict, has_bills: bool) -> tuple[str, ...]:
    """Fields that may no longer change. Blank, whitespace and NULL count as the same value."""
    if not has_bills:
        return ()
    has_gstin = bool(_blank(current.get("gstin")))      # _blank() returns the stripped text: truthy means "has a value"
    has_address = bool(_blank(current.get("address")))
    if not has_gstin:
        return ("gstin",)
    if has_address:
        return ("gstin", "name", "address")
    return ("gstin", "name")                            # blank address stays editable (G2 D2)


def customer_lock_violations(current: dict, data: dict, locked: tuple[str, ...]) -> list[str]:
    return [field for field in locked if field in data and _blank(data[field]) != _blank(current.get(field))]


def audit_master_change(db, *, actor_id: int, table: str, row_id: int, action: str) -> None:
    """One audit_log row for a real deactivate/reactivate of a master record. Names the actor; holds no other data."""
    c6_support.audit(db, user_id=actor_id, action=action, reference=f"{table}:{row_id}",
                     details={"by": actor_id, "table": table, "id": row_id})
