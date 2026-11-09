from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.crud import deactivate_row, fetch_all, fetch_one, insert_row, update_row
from app.db.deps import get_conn
from app.services.db import Db
from app.services.ledger import atomic

router = APIRouter(prefix="/api/items", tags=["items"])

# Money is integer paise, rates are integer basis points, quantities are integer milli-units.
Paise = StrictInt
Flag = Literal[0, 1]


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
    gst_rate_bp: StrictInt = Field(default=0, ge=0)
    hsn: str | None = None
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
    gst_rate_bp: StrictInt | None = Field(default=None, ge=0)
    hsn: str | None = None
    reorder_level_milli: StrictInt | None = Field(default=None, ge=0)
    default_supplier_id: StrictInt | None = None
    track_expiry: Flag | None = None
    base_item_id: StrictInt | None = None
    base_units_milli: StrictInt | None = None


@router.post("", status_code=201)
def create_item(body: ItemCreate, conn=Depends(get_conn)):
    data = body.model_dump(exclude={"barcode"})
    barcode = body.barcode
    if barcode is None:
        return insert_row(conn, "items", data, "Item")
    db = Db(conn)
    with atomic(db):
        columns = list(data)
        result = db.execute(
            f"INSERT INTO items ({', '.join(columns)}) "
            f"VALUES ({', '.join(':' + column for column in columns)})",
            data,
        )
        item_id = result.lastrowid
        db.execute(
            "INSERT INTO item_barcodes(barcode, item_id) VALUES (:barcode, :item_id)",
            {"barcode": barcode, "item_id": item_id},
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
    return update_row(conn, "items", item_id, body.model_dump(exclude_unset=True), "Item")


@router.post("/{item_id}/deactivate")
def deactivate_item(item_id: int, conn=Depends(get_conn)):
    return deactivate_row(conn, "items", item_id, "Item")
