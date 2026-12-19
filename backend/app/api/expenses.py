from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.security import Principal, require_user
from app.db.deps import get_db
from app.services import expenses

router = APIRouter(prefix="/api/expenses", tags=["expenses"])


class ExpenseIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    category_code: Literal["5100", "5200", "5300", "5400", "5500"]
    amount: StrictInt = Field(ge=1, le=100_000_000_000)  # integer paise
    mode: Literal["cash", "upi", "bank"]
    description: str = Field(min_length=1, max_length=200)


class ExpenseReversalIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=200)


@router.post("", status_code=201)
def create_expense(body: ExpenseIn, response: Response, idempotency_key: str | None = Header(default=None),
                   user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump()
    data["user_id"] = user.id
    document, replayed = expenses.create_expense(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_expenses(limit: int = Query(default=100, ge=1, le=100),
                  user: Principal = Depends(require_user), db=Depends(get_db)):
    return expenses.list_expenses(db, user.id, limit)


@router.post("/{expense_id}/reversal", status_code=201)
def reverse_expense(expense_id: int, body: ExpenseReversalIn, response: Response,
                    idempotency_key: str | None = Header(default=None),
                    user: Principal = Depends(require_user), db=Depends(get_db)):
    document, replayed = expenses.reverse_expense(db, expense_id, body.reason, user.id, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document
