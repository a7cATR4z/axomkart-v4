from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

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


class GSTOpeningIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["verified", "unresolved"]
    input_cgst: StrictInt | None = Field(default=None, ge=0, le=opening.MAX_GST_OPENING_PAISE)
    input_sgst: StrictInt | None = Field(default=None, ge=0, le=opening.MAX_GST_OPENING_PAISE)
    input_igst: StrictInt | None = Field(default=None, ge=0, le=opening.MAX_GST_OPENING_PAISE)
    output_cgst: StrictInt | None = Field(default=None, ge=0, le=opening.MAX_GST_OPENING_PAISE)
    output_sgst: StrictInt | None = Field(default=None, ge=0, le=opening.MAX_GST_OPENING_PAISE)
    output_igst: StrictInt | None = Field(default=None, ge=0, le=opening.MAX_GST_OPENING_PAISE)
    gst_payable: StrictInt | None = Field(default=None, ge=0, le=opening.MAX_GST_OPENING_PAISE)

    @model_validator(mode="after")
    def validate_status_and_balances(self):
        values = (self.input_cgst, self.input_sgst, self.input_igst, self.output_cgst,
                  self.output_sgst, self.output_igst, self.gst_payable)
        if self.status == "verified" and any(value is None for value in values):
            raise ValueError("A verified GST opening position requires every GST head, including explicit zeros")
        if self.status == "unresolved" and any(value is not None for value in values):
            raise ValueError("An unresolved GST opening position cannot include balance amounts")
        return self


class OpeningIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: date
    cash: StrictInt = Field(default=0, ge=0)                  # paise
    bank: StrictInt = Field(default=0, ge=0)                  # paise
    equity_account: Literal["3000", "9990"] = "3000"          # Owner Capital (default) or Opening Balance Suspense
    lines: list[OpeningLineIn] = []
    gst_opening: GSTOpeningIn | None = None                    # omitted legacy requests are recorded as unresolved, never zero


@router.get("")
def opening_status(db=Depends(get_db)):
    return opening.status(db)


@router.post("", status_code=201)
def post_opening(body: OpeningIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["user_id"] = user.id
    return opening.post(db, data)
