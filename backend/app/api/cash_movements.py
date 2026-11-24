from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import cash_movements

router = APIRouter(prefix="/api/cash-movements", tags=["cash-movements"])


class CashMovementIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["owner_drawing", "bank_deposit", "bank_withdrawal"]
    amount: StrictInt = Field(gt=0, le=100_000_000_000)           # paise
    memo: str | None = Field(default=None, max_length=200)


@router.post("", status_code=201)
def create_movement(body: CashMovementIn, response: Response, idempotency_key: str | None = Header(default=None),
                    user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["user_id"] = user.id
    document, replayed = cash_movements.create_movement(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_movements(limit: int = Query(default=50, ge=1, le=500), db=Depends(get_db)):
    return cash_movements.list_movements(db, limit)


@router.get("/{document_no}")
def get_movement(document_no: str, db=Depends(get_db)):
    return cash_movements.get_movement(db, document_no)
