from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.migration import AccountFigure
from app.db.deps import get_db
from app.services import reconciliation

router = APIRouter(prefix="/api/reconciliation", tags=["reconciliation"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PartyBalance(Strict):
    code: str = Field(min_length=1)
    balance: StrictInt                                  # paise (customer + = owes us; supplier + = we owe)


class ItemOpening(Strict):
    sku: str = Field(min_length=1)
    qty_milli: StrictInt = Field(ge=0)
    value: StrictInt = Field(ge=0)                      # paise


class WorkbookFigures(Strict):
    equity_account: Literal["3000", "9990"]
    accounts: list[AccountFigure]
    customers: list[PartyBalance] | None = None
    suppliers: list[PartyBalance] | None = None
    items: list[ItemOpening] | None = None


@router.get("/opening")
def opening_report(db=Depends(get_db)):
    """Opening entry per account, current ledger balances (information only) and integrity checks. Read-only."""
    return reconciliation.opening_report(db)


@router.post("/opening")
def compare_workbook(body: WorkbookFigures, db=Depends(get_db)):
    """Same report plus a comparison of the workbook figures in the body with the opening entry.
    POST only carries the figures; this endpoint writes nothing."""
    return reconciliation.opening_report(db, body.model_dump())
