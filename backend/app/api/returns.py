from typing import Literal

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import billing, invoice_data, sales_returns
from app.services.gst_states import state_line
from app.services.errors import ServiceError
from app.services.receipt_render import _money as _fmt_money, _rate as _fmt_rate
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


class ExternalRefundNoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    bill_id: StrictInt = Field(gt=0)
    amount: StrictInt = Field(gt=0, le=100_000_000_000)           # paise refunded outside the app
    reason: str = Field(min_length=1, max_length=200)
    reference: str = Field(min_length=1, max_length=100)          # e.g. the cheque or transfer reference of the refund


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


@router.post("/returns/external-refund-note", status_code=201)
def record_external_refund_note(body: ExternalRefundNoteIn, response: Response,
                                idempotency_key: str | None = Header(default=None),
                                user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["user_id"] = user.id
    document, replayed = sales_returns.record_external_refund_note(db, data, idempotency_key)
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
        rate_text = None
        if original.get("unit_price") is not None and original.get("gst_rate_bp") is not None:
            rate_text = f"{_fmt_money(original['unit_price'])} @ {_fmt_rate(original['gst_rate_bp'])}"
        lines.append({**line, "product": original.get("product") or "Item", "hsn": original.get("hsn"),
                      "unit": original.get("unit"), "rate_text": rate_text})
    gst, tax = bill.get("gst"), None
    party_name = customer["name"] if customer else "Walk-in customer"
    party_details = [customer.get("code"), customer.get("phone"), customer.get("address")] if customer else []
    if gst is not None:          # parties and place of supply as saved with the original sale
        missing = invoice_data.missing_seller_snapshot(gst)
        if missing:
            raise invoice_data.seller_snapshot_error(missing, "credit note")
        tax = {"shop_name": str(gst["shop_name"]).strip(), "shop_address": str(gst["shop_address"]).strip(),
               "shop_gstin": gst["shop_gstin"], "place_of_supply": state_line(gst["pos_state_code"])}
        party_name = gst["recipient_name"] or "Walk-in customer"
        party_details = [f"GSTIN {gst['recipient_gstin']}" if gst["recipient_gstin"] else None, gst["recipient_address"],
                         f"State: {state_line(gst['recipient_state_code'])}" if gst["recipient_state_code"] else None,
                         f"Delivered to: {gst['delivery_address']}, {state_line(gst['delivery_state_code'])}"
                         if gst["delivery_address"] else None]
    return HTMLResponse(render_return_note(
        tax=tax, note_type="credit", number=returned["return_no"], note_date=returned["return_at"], party_label="Customer",
        party_name=party_name, party_details=party_details,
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
