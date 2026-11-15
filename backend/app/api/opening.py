from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import opening

router = APIRouter(prefix="/api/opening", tags=["opening"])


class OpeningLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: StrictInt = Field(gt=0)
    qty_milli: StrictInt = Field(gt=0)
    unit_cost: StrictInt | None = Field(default=None, ge=0)   # paise per unit; default: the item's purchase price
    batch_no: str | None = None
    expiry_date: date | None = None


class OpeningIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: date
    cash: StrictInt = Field(default=0, ge=0)                  # paise
    bank: StrictInt = Field(default=0, ge=0)                  # paise
    equity_account: Literal["3000", "9990"] = "3000"          # Owner Capital (default) or Opening Balance Suspense
    lines: list[OpeningLineIn] = []


@router.get("")
def opening_status(db=Depends(get_db)):
    return opening.status(db)


@router.post("", status_code=201)
def post_opening(body: OpeningIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["user_id"] = user.id
    return opening.post(db, data)
