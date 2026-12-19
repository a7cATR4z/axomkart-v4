from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import migration_import
from app.services.opening import MAX_GST_OPENING_PAISE

GST_IMPORT_CODES = {"1201", "1202", "1203", "2100", "2101", "2102", "2200"}

router = APIRouter(prefix="/api/migration", tags=["migration"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AccountFigure(Strict):
    code: str = Field(min_length=1, max_length=10)
    debit: StrictInt = Field(ge=0)      # paise
    credit: StrictInt = Field(ge=0)     # paise

    @model_validator(mode="after")
    def bound_gst_opening_amounts(self):
        if self.code in GST_IMPORT_CODES and max(self.debit, self.credit) > MAX_GST_OPENING_PAISE:
            raise ValueError(f"GST opening amounts cannot exceed {MAX_GST_OPENING_PAISE} paise per account")
        return self


class WorkbookIn(Strict):
    accounts: list[AccountFigure]


class SupplierIn(Strict):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    phone: str | None = None
    gstin: str | None = None
    address: str | None = None
    state_code: str | None = None
    opening_balance: StrictInt = 0      # paise, + = we owe the supplier, - = we overpaid


class CustomerIn(Strict):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    phone: str | None = None
    gstin: str | None = None
    address: str | None = None
    opening_balance: StrictInt = 0      # paise, + = customer owes us, - = customer advance
    created_at: str | None = None
    notes: str | None = None
    active: StrictBool = True


class ItemIn(Strict):
    sku: str = Field(min_length=1)
    name: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    category: str | None = None
    brand: str | None = None
    allow_fraction: Literal[0, 1] = 0
    cost_price: StrictInt = Field(default=0, ge=0)      # paise
    sell_price: StrictInt = Field(ge=0)                 # paise (required, as in POST /api/items)
    gst_rate_bp: StrictInt = Field(default=0, ge=0, le=10000)
    hsn: str | None = None
    reorder_level_milli: StrictInt = Field(default=0, ge=0)
    track_expiry: Literal[0, 1] = 0
    base_units_milli: StrictInt | None = Field(default=None, gt=0)
    supplier_code: str | None = None
    base_sku: str | None = None
    barcode: str | None = Field(default=None, min_length=1)
    active: StrictBool = True


class StockLineIn(Strict):
    sku: str = Field(min_length=1)
    qty_milli: StrictInt = Field(gt=0)
    batch_no: str | None = None
    expiry_date: date | None = None


class MigrationImportIn(Strict):
    as_of: date
    equity_account: Literal["3000", "9990"]             # explicit choice; never read from the workbook
    cash: StrictInt = Field(default=0, ge=0)            # paise
    bank: StrictInt = Field(default=0, ge=0)            # paise
    workbook: WorkbookIn
    suppliers: list[SupplierIn] = []
    customers: list[CustomerIn] = []
    items: list[ItemIn] = []
    stock_lines: list[StockLineIn] = []


@router.post("/import", status_code=201)
def import_workbook(body: MigrationImportIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    """All-or-nothing: masters + opening entry in one transaction, reconciled with the workbook before commit."""
    data = body.model_dump(mode="json")
    data["user_id"] = user.id
    return migration_import.run(db, data)
