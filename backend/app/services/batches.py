"""Batch and expiry reads (C5). Everything is derived from the batch_stock view; no batch state is stored or changed."""
from datetime import date, timedelta

from app.services.errors import ServiceError
from app.services.ledger import now_ist

BATCH_SQL = (
    "SELECT bs.batch_id, bs.item_id, i.sku, i.name, bs.batch_no, bs.expiry_date, bs.qty_milli "
    "FROM batch_stock bs JOIN items i ON i.id = bs.item_id"
)
# Batches without an expiry date sort last.
ORDER_SQL = " ORDER BY bs.expiry_date IS NULL, bs.expiry_date, bs.batch_id"


def _today() -> date:
    return date.fromisoformat(now_ist()[:10])


def _with_status(rows: list[dict], today: date, soon: date | None = None) -> list[dict]:
    for row in rows:
        if row["expiry_date"] is None:
            row["status"], row["days_to_expiry"] = "ok", None
            continue
        row["days_to_expiry"] = (date.fromisoformat(row["expiry_date"]) - today).days
        if row["days_to_expiry"] < 0:
            row["status"] = "expired"
        else:
            row["status"] = "expiring" if soon is not None else "ok"
    return rows


def list_batches(db, item_id: int | None, include_empty: bool) -> list[dict]:
    """Batches for the screen that picks a batch. A pack is sold from its base item's batches, so a pack id is resolved."""
    where, params = [], {}
    if item_id is not None:
        item = db.one("SELECT id, base_item_id FROM items WHERE id = :id", {"id": item_id})
        if item is None:
            raise ServiceError(404, "Item not found")
        where.append("bs.item_id = :item")
        params["item"] = item["base_item_id"] or item["id"]
    if not include_empty:
        where.append("bs.qty_milli > 0")
    sql = BATCH_SQL + (" WHERE " + " AND ".join(where) if where else "") + ORDER_SQL
    return _with_status(db.all(sql, params), _today())


def expiry_report(db, days: int) -> list[dict]:
    """Batches that still hold stock and are expired or expire within `days` days (0 = only the expired; a batch that
    expires today is not expired yet, because it can still be sold today)."""
    today = _today()
    if days == 0:
        where, limit = " AND bs.expiry_date < :limit", today.isoformat()
    else:
        where, limit = " AND bs.expiry_date <= :limit", (today + timedelta(days=days)).isoformat()
    rows = db.all(BATCH_SQL + " WHERE bs.qty_milli > 0 AND bs.expiry_date IS NOT NULL" + where + ORDER_SQL, {"limit": limit})
    return _with_status(rows, today, soon=today + timedelta(days=days))
