from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import purchasing

router = APIRouter(prefix="/api/purchases", tags=["purchases"])


class PurchaseLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: StrictInt = Field(gt=0)
    qty_milli: StrictInt = Field(gt=0)            # 1.5 kg = 1500
    unit_cost: StrictInt = Field(ge=0)            # paise per unit, GST exclusive
    gst_rate_bp: StrictInt | None = Field(default=None, ge=0)   # default: the item's rate
    hsn: str | None = None
    batch_no: str | None = None
    expiry_date: date | None = None


class PurchaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    supplier_id: StrictInt = Field(gt=0)
    bill_no: str = Field(min_length=1)
    bill_date: date
    supply_type: Literal["intra", "inter"]
    payment_mode: Literal["cash", "upi", "card", "bank", "credit"]
    lines: list[PurchaseLineIn] = Field(min_length=1)


class NoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.post("", status_code=201)
def create_purchase(body: PurchaseIn, db=Depends(get_db)):
    return purchasing.create_draft(db, body.model_dump(mode="json"))


@router.get("")
def list_purchases(status: Literal["draft", "posted"] | None = None, supplier_id: int | None = None, db=Depends(get_db)):
    return purchasing.list_purchases(db, status, supplier_id)


@router.get("/{purchase_id}")
def get_purchase(purchase_id: int, db=Depends(get_db)):
    return purchasing.get_purchase(db, purchase_id)


@router.put("/{purchase_id}")
def replace_draft(purchase_id: int, body: PurchaseIn, db=Depends(get_db)):
    return purchasing.replace_draft(db, purchase_id, body.model_dump(mode="json"))


@router.delete("/{purchase_id}")
def discard_purchase(purchase_id: int, db=Depends(get_db)):
    return purchasing.discard_draft(db, purchase_id)


@router.post("/{purchase_id}/review")
def review_purchase(purchase_id: int, body: NoBody | None = None, user: Principal = Depends(require_user), db=Depends(get_db)):
    return purchasing.review(db, purchase_id, user.id)


@router.post("/{purchase_id}/post")
def post_purchase(purchase_id: int, body: NoBody | None = None, user: Principal = Depends(require_user), db=Depends(get_db)):
    return purchasing.post(db, purchase_id, user.id)
