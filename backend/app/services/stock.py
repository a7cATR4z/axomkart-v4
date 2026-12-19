"""Read-only stock figures. Stock is always the sum of stock movements; nothing here changes data."""
from app.services.errors import ServiceError

STOCK_SQL = (
    "SELECT i.id AS item_id, i.sku, i.name, i.unit, i.active, i.reorder_level_milli, "
    "COALESCE(v.qty_milli, 0) AS qty_milli, COALESCE(v.value_paise, 0) AS value_paise, "
    "v.avg_cost_paise_per_unit "
    "FROM items i LEFT JOIN stock_valuation v ON v.item_id = i.id"
)


def list_stock(db) -> list[dict]:
    return db.all(STOCK_SQL + " ORDER BY i.id")


def get_stock(db, item_id: int) -> dict:
    row = db.one(STOCK_SQL + " WHERE i.id = :id", {"id": item_id})
    if row is None:
        raise ServiceError(404, "Item not found")
    return row


def reconciliation(db) -> dict:
    """Inventory ledger (1100) against stock value, and unbalanced journal entries. Reports only; never blocks."""
    recon = db.one("SELECT ledger_paise, stock_paise, difference FROM inventory_reconciliation")
    unbalanced = db.all("SELECT entry_id, diff FROM unbalanced_entries")
    return {**recon, "unbalanced_entries": unbalanced, "ok": recon["difference"] == 0 and not unbalanced}


def supplier_balances(db) -> list[dict]:
    return db.all("SELECT supplier_id, code, name, balance FROM supplier_balance ORDER BY supplier_id")


def supplier_balance(db, supplier_id: int) -> dict:
    row = db.one("SELECT supplier_id, code, name, balance FROM supplier_balance WHERE supplier_id = :id", {"id": supplier_id})
    if row is None:
        raise ServiceError(404, "Supplier not found")
    return row


def purchases_outstanding(db, supplier_id: int | None) -> list[dict]:
    sql, params = "SELECT * FROM purchase_outstanding", {}
    if supplier_id is not None:
        sql += " WHERE supplier_id = :s"
        params["s"] = supplier_id
    return db.all(sql + " ORDER BY due_date, purchase_id", params)


def supplier_unallocated(db) -> list[dict]:
    return db.all("SELECT supplier_id, payments_total, allocated_total, on_account FROM supplier_unallocated ORDER BY supplier_id")
