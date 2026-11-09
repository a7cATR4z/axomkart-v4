from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.crud import deactivate_row, fetch_all, fetch_one, insert_row, update_row
from app.db.deps import get_conn
from app.services import opening
from app.services.master_data import next_party_code
from app.services.db import Db
from app.services.errors import ServiceError

router = APIRouter(prefix="/api/suppliers", tags=["suppliers"])


class SupplierCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str | None = Field(default=None, min_length=1)
    name: str = Field(min_length=1)
    phone: str | None = None
    gstin: str | None = None
    address: str | None = None
    state_code: str | None = None
    opening_balance: StrictInt = 0  # paise; positive = we owe the supplier
    credit_days: StrictInt = Field(default=0, ge=0)


class SupplierUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1)
    phone: str | None = None
    gstin: str | None = None
    address: str | None = None
    state_code: str | None = None
    opening_balance: StrictInt | None = None
    credit_days: StrictInt | None = Field(default=None, ge=0)


@router.post("", status_code=201)
def create_supplier(body: SupplierCreate, conn=Depends(get_conn)):
    if body.opening_balance != 0 and opening.is_posted(Db(conn)):
        raise ServiceError(409, "Opening balances are locked once the opening entry is posted; record a normal transaction instead")
    data = body.model_dump()
    if not data["code"]:
        data["code"] = next_party_code(conn, "suppliers", "supplier_code", "SUP")
    return insert_row(conn, "suppliers", data, "Supplier")


@router.get("")
def list_suppliers(active: int | None = None, conn=Depends(get_conn)):
    return fetch_all(conn, "suppliers", active)


@router.get("/{supplier_id}")
def get_supplier(supplier_id: int, conn=Depends(get_conn)):
    return fetch_one(conn, "suppliers", supplier_id, "Supplier")


@router.put("/{supplier_id}")
def update_supplier(supplier_id: int, body: SupplierUpdate, conn=Depends(get_conn)):
    data = body.model_dump(exclude_unset=True)
    if "opening_balance" in data and opening.is_posted(Db(conn)):
        current = fetch_one(conn, "suppliers", supplier_id, "Supplier")   # 404 if missing
        if data["opening_balance"] != current["opening_balance"]:
            raise ServiceError(409, "Opening balances are locked once the opening entry is posted; record a normal transaction instead")
    return update_row(conn, "suppliers", supplier_id, data, "Supplier")


@router.post("/{supplier_id}/deactivate")
def deactivate_supplier(supplier_id: int, conn=Depends(get_conn)):
    return deactivate_row(conn, "suppliers", supplier_id, "Supplier")
