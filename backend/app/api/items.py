from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.crud import fetch_all, fetch_one
from app.api.security import Principal, require_master_admin
from app.db.deps import get_conn
from app.services.db import Db
from app.services.errors import ServiceError
from app.services.ledger import atomic
from app.services.master_data import audit_master_change, item_has_history

router = APIRouter(prefix="/api/items", tags=["items"])

# Money is integer paise, rates are integer basis points, quantities are integer milli-units.
Paise = StrictInt
Flag = Literal[0, 1]
TaxClass = Literal["taxable", "nil_rated", "exempt", "non_gst"]
CLASS_DISAGREES = "A rate above 0 is taxable; only a 0% item can be nil-rated, exempt or non-GST"


def _class_for(rate: int, requested: str | None, current: str | None) -> str | None:
    """The class to store: taxable above 0; for a 0% item the requested class, else what it has (never taxable)."""
    if requested is not None and (requested == "taxable") != (rate > 0):
        raise ServiceError(422, CLASS_DISAGREES)
    if rate > 0:
        return "taxable"
    return requested or (None if current == "taxable" else current)


class ItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: str = Field(min_length=1)
    barcode: str | None = Field(default=None, min_length=1)
    name: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    sell_price: Paise = Field(ge=0)
    category: str | None = None
    brand: str | None = None
    allow_fraction: Flag = 0
    cost_price: Paise = Field(default=0, ge=0)
    gst_rate_bp: StrictInt = Field(default=0, ge=0, le=10000)
    hsn: str | None = None
    tax_class: TaxClass | None = None
    reorder_level_milli: StrictInt = Field(default=0, ge=0)
    default_supplier_id: StrictInt | None = None
    track_expiry: Flag = 0
    base_item_id: StrictInt | None = None
    base_units_milli: StrictInt | None = None


class ItemUpdate(BaseModel):
    """Only fields present in the request are changed. 'active' changes only via /deactivate."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1)
    unit: str | None = Field(default=None, min_length=1)
    sell_price: Paise | None = Field(default=None, ge=0)
    category: str | None = None
    brand: str | None = None
    allow_fraction: Flag | None = None
    cost_price: Paise | None = Field(default=None, ge=0)
    gst_rate_bp: StrictInt | None = Field(default=None, ge=0, le=10000)
    hsn: str | None = None
    tax_class: TaxClass | None = None
    reorder_level_milli: StrictInt | None = Field(default=None, ge=0)
    default_supplier_id: StrictInt | None = None
    track_expiry: Flag | None = None
    base_item_id: StrictInt | None = None
    base_units_milli: StrictInt | None = None


@router.post("", status_code=201)
def create_item(body: ItemCreate, conn=Depends(get_conn)):
    data = body.model_dump(exclude={"barcode"})
    data["tax_class"] = _class_for(data["gst_rate_bp"], data["tax_class"], None)
    db = Db(conn)
    with atomic(db, immediate=True):
        base_id = data.get("base_item_id")
        if base_id is not None:
            base = db.one("SELECT active FROM items WHERE id = :id", {"id": base_id})
            if base is None:
                raise ServiceError(400, "Base item not found")
            if not base["active"]:
                raise ServiceError(409, "An inactive item cannot be used as a pack base.")
        columns = list(data)
        result = db.execute(
            f"INSERT INTO items ({', '.join(columns)}) "
            f"VALUES ({', '.join(':' + column for column in columns)})",
            data,
        )
        item_id = result.lastrowid
        if body.barcode is not None:
            db.execute(
                "INSERT INTO item_barcodes(barcode, item_id) VALUES (:barcode, :item_id)",
                {"barcode": body.barcode, "item_id": item_id},
            )
    return fetch_one(conn, "items", item_id, "Item")


@router.get("")
def list_items(active: int | None = None, conn=Depends(get_conn)):
    return fetch_all(conn, "items", active)


@router.get("/{item_id}")
def get_item(item_id: int, conn=Depends(get_conn)):
    return fetch_one(conn, "items", item_id, "Item")


@router.put("/{item_id}")
def update_item(item_id: int, body: ItemUpdate, conn=Depends(get_conn)):
    data = body.model_dump(exclude_unset=True)
    db = Db(conn)
    with atomic(db, immediate=True):
        current = fetch_one(conn, "items", item_id, "Item")
        rate = data.get("gst_rate_bp")
        if rate is None:
            rate = current["gst_rate_bp"]
        if "tax_class" in data or "gst_rate_bp" in data:
            explicit_clear = "tax_class" in data and data["tax_class"] is None
            data["tax_class"] = _class_for(rate, data.get("tax_class"), None if explicit_clear else current["tax_class"])
        identity_fields = ("sku", "unit", "allow_fraction", "track_expiry", "base_item_id", "base_units_milli")
        changed = any(field in data and data[field] != current[field] for field in identity_fields)
        if changed and item_has_history(db, item_id):
            raise ServiceError(
                409,
                "SKU, unit, fraction, expiry and pack fields cannot change after item history; create a new SKU.",
            )
        if data.get("base_item_id") is not None and data["base_item_id"] != current["base_item_id"]:
            base = db.one("SELECT active FROM items WHERE id = :id", {"id": data["base_item_id"]})
            if base is None:
                raise ServiceError(400, "Base item not found")
            if not base["active"]:
                raise ServiceError(409, "An inactive item cannot be used as a pack base.")
        if data:
            assignments = ", ".join(f"{key} = :{key}" for key in data)
            db.execute(
                f"UPDATE items SET {assignments} WHERE id = :_id",
                {**data, "_id": item_id},
            )
        updated = fetch_one(conn, "items", item_id, "Item")
    return updated


@router.post("/{item_id}/deactivate")
def deactivate_item(item_id: int, user: Principal = Depends(require_master_admin), conn=Depends(get_conn)):
    db = Db(conn)
    with atomic(db, immediate=True):
        current = fetch_one(conn, "items", item_id, "Item")
        active_pack = db.one(
            "SELECT id FROM items WHERE base_item_id = :id AND active = 1 LIMIT 1", {"id": item_id}
        )
        if active_pack is not None:
            raise ServiceError(409, "Deactivate active pack SKUs before deactivating their base item.")
        draft_purchase = db.one(
            "SELECT p.id FROM purchases p JOIN purchase_lines pl ON pl.purchase_id = p.id "
            "WHERE pl.item_id = :id AND p.status = 'draft' LIMIT 1", {"id": item_id}
        )
        if draft_purchase is not None:
            raise ServiceError(409, f"Item has draft purchase {draft_purchase['id']}; edit or discard it before deactivating this item.")
        db.execute("UPDATE items SET active = 0 WHERE id = :id", {"id": item_id})
        if current["active"]:
            audit_master_change(db, actor_id=user.id, table="items", row_id=item_id, action="master_deactivated")
        updated = fetch_one(conn, "items", item_id, "Item")
    # Remaining stock stays in the ledger and remains visible through /api/stock.
    return updated


@router.post("/{item_id}/reactivate")
def reactivate_item(item_id: int, user: Principal = Depends(require_master_admin), conn=Depends(get_conn)):
    """Only the active flag changes. A pack stays inactive until its base is active (the same rule create, update and the
    importer already apply: an inactive base cannot have an active pack). Already active is a no-change."""
    db = Db(conn)
    with atomic(db, immediate=True):
        current = fetch_one(conn, "items", item_id, "Item")
        if not current["active"]:
            if current["base_item_id"] is not None:
                base = db.one("SELECT sku, active FROM items WHERE id = :id", {"id": current["base_item_id"]})
                if base is not None and not base["active"]:
                    raise ServiceError(
                        409, f"Reactivate the base item {base['sku']} first; a pack cannot be active while its base is inactive."
                    )
            db.execute("UPDATE items SET active = 1 WHERE id = :id", {"id": item_id})
            audit_master_change(db, actor_id=user.id, table="items", row_id=item_id, action="master_reactivated")
        updated = fetch_one(conn, "items", item_id, "Item")
    return updated
