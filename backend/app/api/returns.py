from typing import Literal

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import billing, sales_returns
from app.services.errors import ServiceError
from app.services.return_note_render import render_return_note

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
def create_return(body: ReturnIn, response: Response, idempotency_key: str | None = Header(default=None),
                  user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["cashier_id"] = user.id
    document, replayed = sales_returns.create_return(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("/returns")
def list_returns(bill_id: int | None = None, db=Depends(get_db)):
    return sales_returns.list_returns(db, bill_id)


@router.get("/returns/{return_id}")
def get_return(return_id: int, db=Depends(get_db)):
    return sales_returns.get_return(db, return_id)


@router.get("/returns/{return_id}/credit-note", response_class=HTMLResponse)
def print_credit_note(return_id: int, db=Depends(get_db)):
    returned = sales_returns.get_return(db, return_id)
    if returned["status"] != "posted":
        raise ServiceError(409, "Only a posted sales return can be printed as a credit note")
    bill = billing.get_bill(db, returned["bill_id"])
    customer = db.one("SELECT code, name, phone, address FROM customers WHERE id = :id", {"id": returned["customer_id"]}) if returned["customer_id"] else None
    bill_lines = {int(line["id"]): line for line in bill["lines"]}
    lines = []
    for line in returned["lines"]:
        original = bill_lines.get(int(line["bill_line_id"]), {})
        lines.append({**line, "product": original.get("product") or "Item", "hsn": original.get("hsn"), "unit": original.get("unit")})
    return HTMLResponse(render_return_note(
        note_type="credit", number=returned["return_no"], note_date=returned["return_at"], party_label="Customer",
        party_name=customer["name"] if customer else "Walk-in customer",
        party_details=[customer.get("code"), customer.get("phone"), customer.get("address")] if customer else [],
        source_label="Original sale invoice", source_number=bill["invoice_no"], source_date=bill["bill_at"],
        settlement=returned["refund_mode"], reason=returned["reason"], lines=lines, total=returned["refund_amount"]))


@router.post("/bills/{bill_id}/void", status_code=201)
def void_bill(bill_id: int, body: VoidIn, response: Response, idempotency_key: str | None = Header(default=None),
              user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["voided_by"] = user.id
    document, replayed = sales_returns.void_bill(db, bill_id, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document
