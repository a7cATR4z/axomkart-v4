from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.services import day_close

router = APIRouter(prefix="/api/day-close", tags=["day-close"])


class DayCloseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    counted_cash: StrictInt = Field(ge=0, le=100_000_000_000)     # paise
    closed_by: StrictInt = Field(gt=0)
    approved_by: StrictInt | None = Field(default=None, gt=0)     # an unverified user-id claim until M3


@router.post("", status_code=201)
def close_day(body: DayCloseIn, response: Response, idempotency_key: str | None = Header(default=None), db=Depends(get_db)):
    document, replayed = day_close.close_day(db, body.model_dump(mode="json"), idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_closes(business_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"), limit: int = Query(default=50, ge=1, le=500),
                db=Depends(get_db)):
    return day_close.list_closes(db, business_date, limit)


@router.get("/{close_id}")
def get_close(close_id: int, db=Depends(get_db)):
    return day_close.get_close(db, close_id)
