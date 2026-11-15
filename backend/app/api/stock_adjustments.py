from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import stock_adjustments

router = APIRouter(prefix="/api/stock-adjustments", tags=["stock-adjustments"])


class NewBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    batch_no: str = Field(min_length=1, max_length=60)
    expiry_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")     # YYYY-MM-DD; the service checks it is a real date


class AdjustmentLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: StrictInt = Field(gt=0)
    batch_id: StrictInt | None = Field(default=None, gt=0)
    new_batch: NewBatchIn | None = None                    # create this batch for the stock; not together with batch_id
    qty_change_milli: StrictInt = Field(ge=-1_000_000_000, le=1_000_000_000)   # signed: -2 kg = -2000; zero is refused by the service


class StockAdjustmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["adjustment", "wastage", "batch_assign"]   # batch_assign: move stock that is in no batch into a batch
    adjustment_reason: str = Field(min_length=1, max_length=200)
    lines: list[AdjustmentLineIn] = Field(min_length=1, max_length=100)


@router.post("", status_code=201)
def create_stock_adjustment(body: StockAdjustmentIn, response: Response,
                            idempotency_key: str | None = Header(default=None), user: Principal = Depends(require_user),
                            db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["user_id"] = user.id                              # the logged-in owner or manager who approves and posts it
    document, replayed = stock_adjustments.create_adjustment(db, data, idempotency_key)
    if replayed:                                           # the same key and request: the earlier result, nothing posted again
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_stock_adjustments(limit: int = Query(50, ge=1, le=500), db=Depends(get_db)):
    return stock_adjustments.list_adjustments(db, limit)


@router.get("/{adjustment_id}")
def get_stock_adjustment(adjustment_id: int, db=Depends(get_db)):
    return stock_adjustments.get_adjustment(db, adjustment_id)
