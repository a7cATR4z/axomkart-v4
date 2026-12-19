"""Item barcodes (a scanned code finds the item)."""
from app.services.errors import ServiceError
from app.services.ledger import atomic


def _item(db, item_id: int) -> dict:
    item = db.one("SELECT id, sku, name, unit, sell_price, gst_rate_bp, allow_fraction, active FROM items WHERE id = :id",
                  {"id": item_id})
    if item is None:
        raise ServiceError(404, "Item not found")
    return item


def list_barcodes(db, item_id: int) -> list[dict]:
    _item(db, item_id)
    return db.all("SELECT barcode, item_id FROM item_barcodes WHERE item_id = :id ORDER BY barcode", {"id": item_id})


def add_barcode(db, item_id: int, barcode: str) -> dict:
    _item(db, item_id)
    with atomic(db):
        db.execute("INSERT INTO item_barcodes(barcode, item_id) VALUES (:b, :i)", {"b": barcode, "i": item_id})
    return {"barcode": barcode, "item_id": item_id}


def find_by_barcode(db, barcode: str) -> dict:
    row = db.one("SELECT item_id FROM item_barcodes WHERE barcode = :b", {"b": barcode})
    if row is None:
        raise ServiceError(404, "Barcode not found")
    return {"barcode": barcode, "item": _item(db, row["item_id"])}
