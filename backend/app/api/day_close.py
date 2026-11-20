from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, check_approver, require_user
from app.services import day_close

router = APIRouter(prefix="/api/day-close", tags=["day-close"])


class DayCloseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    counted_cash: StrictInt = Field(ge=0, le=100_000_000_000)     # paise
    approved_by: StrictInt | None = Field(default=None, gt=0)     # owner/manager; yourself, or another person who gives approver_pin
    approver_pin: str | None = Field(default=None, min_length=1, max_length=32)   # the approver's own PIN when it is not you


@router.post("", status_code=201)
def close_day(body: DayCloseIn, response: Response, idempotency_key: str | None = Header(default=None),
              user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    check_approver(db, user, data["approved_by"], data.pop("approver_pin"))
    data["closed_by"] = user.id
    document, replayed = day_close.close_day(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_closes(business_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"), limit: int = Query(default=50, ge=1, le=500),
                db=Depends(get_db)):
    return day_close.list_closes(db, business_date, limit)


@router.get("/preview")
def preview_close(business_date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"),
                  counted_cash: int | None = Query(default=None, ge=0, le=100_000_000_000), db=Depends(get_db)):
    return day_close.preview_close(db, business_date, counted_cash)


@router.get("/{close_id}")
def get_close(close_id: int, db=Depends(get_db)):
    return day_close.get_close(db, close_id)
