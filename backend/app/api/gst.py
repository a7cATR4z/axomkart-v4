from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import gst

router = APIRouter(prefix="/api/gst", tags=["gst"])
Paise = StrictInt


class Figures(BaseModel):
    """The accountant's approved figures, entered as given (paise). Nothing here is calculated."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    igst_credit_used: Paise = Field(ge=0, le=100_000_000_000)
    cgst_credit_used: Paise = Field(ge=0, le=100_000_000_000)
    sgst_credit_used: Paise = Field(ge=0, le=100_000_000_000)
    payable_igst: Paise = Field(ge=0, le=100_000_000_000)
    payable_cgst: Paise = Field(ge=0, le=100_000_000_000)
    payable_sgst: Paise = Field(ge=0, le=100_000_000_000)


class SetoffIn(Figures):
    period_end: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class CorrectionIn(Figures):
    reason: str = Field(min_length=1, max_length=200)


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    amount: StrictInt = Field(gt=0, le=100_000_000_000)
    mode: Literal["cash", "upi", "card", "bank"]
    challan_reference: str | None = Field(default=None, max_length=100)


def _respond(result, response: Response):
    document, replayed = result
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.post("/setoffs", status_code=201)
def create_setoff(body: SetoffIn, response: Response, idempotency_key: str | None = Header(default=None),
                  user: Principal = Depends(require_user), db=Depends(get_db)):
    return _respond(gst.create_setoff(db, {**body.model_dump(), "user_id": user.id}, idempotency_key), response)


@router.get("/setoffs")
def list_setoffs(db=Depends(get_db)):
    return gst.list_setoffs(db)


@router.get("/setoffs/{period_end}")
def get_setoff(period_end: str, db=Depends(get_db)):
    return gst.get_setoff(db, period_end)


@router.post("/setoffs/{period_end}/corrections", status_code=201)
def correct_setoff(period_end: str, body: CorrectionIn, response: Response, idempotency_key: str | None = Header(default=None),
                   user: Principal = Depends(require_user), db=Depends(get_db)):
    return _respond(gst.correct_setoff(db, period_end, {**body.model_dump(), "user_id": user.id}, idempotency_key), response)


@router.post("/payments", status_code=201)
def create_payment(body: PaymentIn, response: Response, idempotency_key: str | None = Header(default=None),
                   user: Principal = Depends(require_user), db=Depends(get_db)):
    return _respond(gst.create_payment(db, {**body.model_dump(), "user_id": user.id}, idempotency_key), response)


@router.get("/payments")
def list_payments(limit: int = Query(default=50, ge=1, le=500), db=Depends(get_db)):
    return gst.list_payments(db, limit)


@router.get("/payments/{payment_no}")
def get_payment(payment_no: str, db=Depends(get_db)):
    return gst.get_payment(db, payment_no)
