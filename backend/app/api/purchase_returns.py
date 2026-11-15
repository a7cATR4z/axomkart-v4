from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import purchase_returns

router = APIRouter(prefix="/api/purchase-returns", tags=["purchase-returns"])


class PurchaseReturnLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purchase_line_id: StrictInt = Field(gt=0)
    qty_milli: StrictInt = Field(gt=0)                     # 1 unit = 1000


class PurchaseReturnIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    purchase_id: StrictInt = Field(gt=0)
    settlement_mode: Literal["cash", "upi", "bank", "credit_adjust"]
    reason: str | None = None
    lines: list[PurchaseReturnLineIn] = Field(min_length=1)


@router.post("", status_code=201)
def create_purchase_return(body: PurchaseReturnIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["cashier_id"] = user.id
    return purchase_returns.create_return(db, data)


@router.get("")
def list_purchase_returns(purchase_id: int | None = None, supplier_id: int | None = None, db=Depends(get_db)):
    return purchase_returns.list_returns(db, purchase_id, supplier_id)


@router.get("/{return_id}")
def get_purchase_return(return_id: int, db=Depends(get_db)):
    return purchase_returns.get_return(db, return_id)
