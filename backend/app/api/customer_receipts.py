from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import customer_receipts, print_identity
from app.services.payment_voucher_render import render_customer_receipt_voucher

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
def create_receipt(body: ReceiptIn, response: Response, idempotency_key: str | None = Header(default=None),
                   user: Principal = Depends(require_user), db=Depends(get_db)):
    if body.received_at is not None and body.received_at.utcoffset() is not None:
        raise HTTPException(status_code=422, detail="Receipt date must use the shop's local time without a timezone offset")
    data = body.model_dump()
    data["cashier_id"] = user.id
    data["received_at"] = body.received_at.strftime("%Y-%m-%d %H:%M:%S") if body.received_at else None
    data["allocations"] = [a.model_dump() for a in body.allocations]
    document, replayed = customer_receipts.create_receipt(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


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


@router.get("/{receipt_id}/voucher", response_class=HTMLResponse)
def print_receipt_voucher(receipt_id: int, db=Depends(get_db)):
    """Printable voucher for an already-posted receipt. Read-only; creates nothing."""
    return HTMLResponse(render_customer_receipt_voucher(
        customer_receipts.voucher(db, receipt_id), print_identity.load_print_identity(db)))


@router.post("/{receipt_id}/allocations", status_code=201)
def allocate_receipt(receipt_id: int, body: AllocateIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    return customer_receipts.allocate(db, receipt_id, body.bill_id, body.amount, user.id)
