from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.crud import deactivate_row, fetch_all, fetch_one, insert_row, reactivate_row, update_row
from app.api.security import Principal, require_master_admin
from app.db.deps import get_conn
from app.services import opening
from app.services.gst_supply import clean_state
from app.services.master_data import (
    CUSTOMER_LOCK_MESSAGE,
    customer_has_bills,
    customer_lock_violations,
    customer_locked_fields,
    next_party_code,
)
from app.services.ledger import atomic
from app.services.db import Db
from app.services.errors import ServiceError

router = APIRouter(prefix="/api/customers", tags=["customers"])
GSTIN_ADDRESS_REQUIRED = "Enter the buyer's address: a customer with a GSTIN needs one for the tax invoice."


def _has_text(value) -> bool:
    return bool((value or "").strip())


class CustomerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str | None = Field(default=None, min_length=1)
    name: str = Field(min_length=1)
    phone: str | None = None
    gstin: str | None = None
    address: str | None = None
    delivery_address: str | None = Field(default=None, max_length=500)
    delivery_state_code: str | None = Field(default=None, max_length=2)
    opening_balance: StrictInt = 0  # paise; positive = customer owes us
    created_at: str | None = None
    notes: str | None = None


class CustomerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1)
    phone: str | None = None
    gstin: str | None = None
    address: str | None = None
    delivery_address: str | None = Field(default=None, max_length=500)
    delivery_state_code: str | None = Field(default=None, max_length=2)
    opening_balance: StrictInt | None = None
    created_at: str | None = None
    notes: str | None = None


@router.post("", status_code=201)
def create_customer(body: CustomerCreate, conn=Depends(get_conn)):
    data = body.model_dump()
    clean_state(data.get("delivery_state_code"), "delivery")
    if _has_text(data.get("gstin")) and not _has_text(data.get("address")):
        raise ServiceError(422, GSTIN_ADDRESS_REQUIRED)
    if not data["code"]:
        data["code"] = next_party_code(conn, "customers", "customer_code", "C")
    if data["opening_balance"]:
        db = Db(conn)
        with atomic(db, immediate=True):
            if opening.is_posted(db):
                raise ServiceError(409, "Opening balances are locked once the opening entry is posted; record a normal transaction instead")
            return insert_row(conn, "customers", data, "Customer")
    return insert_row(conn, "customers", data, "Customer")


@router.get("")
def list_customers(active: int | None = None, conn=Depends(get_conn)):
    return fetch_all(conn, "customers", active)


@router.get("/{customer_id}")
def get_customer(customer_id: int, conn=Depends(get_conn)):
    return fetch_one(conn, "customers", customer_id, "Customer")


@router.get("/{customer_id}/locks")
def get_customer_locks(customer_id: int, conn=Depends(get_conn)):
    """Read-only: which customer fields the setup screen should keep read-only."""
    current = fetch_one(conn, "customers", customer_id, "Customer")
    has_bills = customer_has_bills(Db(conn), customer_id)
    return {"has_bills": has_bills, "locked_fields": list(customer_locked_fields(current, has_bills))}


@router.put("/{customer_id}")
def update_customer(customer_id: int, body: CustomerUpdate, conn=Depends(get_conn)):
    data = body.model_dump(exclude_unset=True)
    clean_state(data.get("delivery_state_code"), "delivery")
    db = Db(conn)
    with atomic(db, immediate=True):
        current = fetch_one(conn, "customers", customer_id, "Customer")   # 404 if missing
        locked = customer_locked_fields(current, customer_has_bills(db, customer_id))
        if customer_lock_violations(current, data, locked):
            raise ServiceError(409, CUSTOMER_LOCK_MESSAGE)
        resulting_gstin = data.get("gstin", current.get("gstin"))
        resulting_address = data.get("address", current.get("address"))
        gstin_changed = "gstin" in data and (data["gstin"] or "").strip() != (current.get("gstin") or "").strip()
        address_changed = "address" in data and (data["address"] or "").strip() != (current.get("address") or "").strip()
        if (gstin_changed or address_changed) and _has_text(resulting_gstin) and not _has_text(resulting_address):
            raise ServiceError(422, GSTIN_ADDRESS_REQUIRED)
        if "opening_balance" in data and opening.is_posted(db) and data["opening_balance"] != current["opening_balance"]:
            raise ServiceError(409, "Opening balances are locked once the opening entry is posted; record a normal transaction instead")
        return update_row(conn, "customers", customer_id, data, "Customer")


@router.post("/{customer_id}/deactivate")
def deactivate_customer(customer_id: int, user: Principal = Depends(require_master_admin), conn=Depends(get_conn)):
    return deactivate_row(conn, "customers", customer_id, "Customer", actor_id=user.id)


@router.post("/{customer_id}/reactivate")
def reactivate_customer(customer_id: int, user: Principal = Depends(require_master_admin), conn=Depends(get_conn)):
    """Only the active flag changes; bills, receipts, balances and every other field stay as they were."""
    return reactivate_row(conn, "customers", customer_id, "Customer", actor_id=user.id)
