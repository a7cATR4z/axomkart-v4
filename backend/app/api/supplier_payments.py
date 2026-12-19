from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import payments, print_identity
from app.services.payment_voucher_render import render_supplier_payment_voucher

router = APIRouter(prefix="/api/supplier-payments", tags=["supplier-payments"])


class AllocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purchase_id: StrictInt = Field(gt=0)
    amount: StrictInt = Field(gt=0)               # paise


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    supplier_id: StrictInt = Field(gt=0)
    amount: StrictInt = Field(gt=0)               # paise
    mode: Literal["cash", "upi", "card", "bank"]
    paid_at: datetime | None = None
    notes: str | None = None
    allocations: list[AllocationIn] = []


class AllocateIn(AllocationIn):
    pass


@router.post("", status_code=201)
def create_payment(body: PaymentIn, response: Response, idempotency_key: str | None = Header(default=None),
                   user: Principal = Depends(require_user), db=Depends(get_db)):
    if body.paid_at is not None and body.paid_at.utcoffset() is not None:
        raise HTTPException(status_code=422, detail="Payment date must use the shop's local time without a timezone offset")
    data = body.model_dump()
    data["cashier_id"] = user.id
    data["paid_at"] = body.paid_at.strftime("%Y-%m-%d %H:%M:%S") if body.paid_at else None
    document, replayed = payments.create_payment(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_payments(supplier_id: int | None = None, db=Depends(get_db)):
    return payments.list_payments(db, supplier_id)


@router.get("/{payment_id}")
def get_payment(payment_id: int, db=Depends(get_db)):
    return payments.get_payment(db, payment_id)


@router.get("/{payment_id}/voucher", response_class=HTMLResponse)
def print_payment_voucher(payment_id: int, db=Depends(get_db)):
    """Printable voucher for an already-posted supplier payment. Read-only; creates nothing."""
    return HTMLResponse(render_supplier_payment_voucher(
        payments.voucher(db, payment_id), print_identity.load_print_identity(db)))


@router.post("/{payment_id}/allocations", status_code=201)
def allocate_payment(payment_id: int, body: AllocateIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    return payments.allocate(db, payment_id, body.purchase_id, body.amount, user.id)
