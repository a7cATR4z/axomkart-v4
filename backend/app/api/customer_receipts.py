from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import customer_receipts

router = APIRouter(prefix="/api/customer-receipts", tags=["customer-receipts"])


class AllocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bill_id: StrictInt = Field(gt=0)
    amount: StrictInt = Field(gt=0)  # paise


class ReceiptIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    customer_id: StrictInt = Field(gt=0)
    amount: StrictInt = Field(gt=0)  # paise
    mode: Literal["cash", "upi", "card", "bank"]
    received_at: datetime | None = None
    notes: str | None = None
    allocations: list[AllocationIn] = Field(default_factory=list)


class AllocateIn(AllocationIn):
    pass


@router.post("", status_code=201)
def create_receipt(body: ReceiptIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump()
    data["cashier_id"] = user.id
    data["received_at"] = body.received_at.strftime("%Y-%m-%d %H:%M:%S") if body.received_at else None
    data["allocations"] = [a.model_dump() for a in body.allocations]
    return customer_receipts.create_receipt(db, data)


@router.get("")
def list_receipts(customer_id: int | None = Query(default=None, gt=0), db=Depends(get_db)):
    return customer_receipts.list_receipts(db, customer_id)


@router.get("/outstanding")
def list_outstanding(customer_id: int | None = Query(default=None, gt=0), db=Depends(get_db)):
    return customer_receipts.outstanding(db, customer_id)


@router.get("/unallocated")
def list_unallocated(customer_id: int | None = Query(default=None, gt=0), db=Depends(get_db)):
    return customer_receipts.unallocated(db, customer_id)


@router.get("/{receipt_id}")
def get_receipt(receipt_id: int, db=Depends(get_db)):
    return customer_receipts.get_receipt(db, receipt_id)


@router.post("/{receipt_id}/allocations", status_code=201)
def allocate_receipt(receipt_id: int, body: AllocateIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    return customer_receipts.allocate(db, receipt_id, body.bill_id, body.amount, user.id)
