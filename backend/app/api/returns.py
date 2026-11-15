from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, check_approver, require_user
from app.services import sales_returns

router = APIRouter(prefix="/api", tags=["returns"])


class ReturnLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bill_line_id: StrictInt = Field(gt=0)
    qty_milli: StrictInt = Field(gt=0)                     # 1 pack = 1000


class ReturnIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    bill_id: StrictInt = Field(gt=0)
    refund_mode: Literal["cash", "upi", "card", "credit_adjust"]
    approved_by: StrictInt | None = Field(default=None, gt=0)   # manager/owner; required while require_pin_returns = Yes
    approver_pin: str | None = Field(default=None, min_length=1, max_length=32)   # the approver's own PIN when it is not you
    reason: str | None = None
    lines: list[ReturnLineIn] = Field(min_length=1)


class VoidIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    refund_mode: Literal["cash", "upi", "card", "credit_adjust"]
    approved_by: StrictInt | None = Field(default=None, gt=0)
    approver_pin: str | None = Field(default=None, min_length=1, max_length=32)   # the approver's own PIN when it is not you
    reason: str = Field(min_length=1)


@router.post("/returns/preview")
def preview_return(body: ReturnIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data.pop("approver_pin")
    data["cashier_id"] = user.id
    return sales_returns.preview(db, data)


@router.post("/returns", status_code=201)
def create_return(body: ReturnIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    check_approver(db, user, data["approved_by"], data.pop("approver_pin"))
    data["cashier_id"] = user.id
    return sales_returns.create_return(db, data)


@router.get("/returns")
def list_returns(bill_id: int | None = None, db=Depends(get_db)):
    return sales_returns.list_returns(db, bill_id)


@router.get("/returns/{return_id}")
def get_return(return_id: int, db=Depends(get_db)):
    return sales_returns.get_return(db, return_id)


@router.post("/bills/{bill_id}/void", status_code=201)
def void_bill(bill_id: int, body: VoidIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    check_approver(db, user, data["approved_by"], data.pop("approver_pin"))
    data["voided_by"] = user.id
    return sales_returns.void_bill(db, bill_id, data)
