from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, check_approver, require_user
from app.services import billing, invoice_a5_render, invoice_data, print_identity, receipt_render
from app.services.errors import ServiceError

router = APIRouter(prefix="/api/bills", tags=["bills"])


class BillLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: StrictInt = Field(gt=0)
    qty_milli: StrictInt = Field(gt=0)                              # 1.5 kg = 1500
    unit_price: StrictInt | None = Field(default=None, ge=0)        # paise; default: the item's selling price
    discount_bp: StrictInt = Field(default=0, ge=0, le=10000)       # manual discount, 5% = 500
    batch_id: StrictInt | None = Field(default=None, gt=0)          # an item that tracks expiry needs a batch; expired batches are refused
    auto_batch: StrictBool = False                                  # true: the server takes the stock from batches, earliest expiry first (not with batch_id)


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["cash", "upi", "card", "credit", "other"]
    amount: StrictInt = Field(gt=0)                                 # paise, counted towards the net total
    tendered: StrictInt | None = Field(default=None, ge=0)          # cash handed over (cash only); change = tendered - amount
    ref: str | None = None


class SupplyIn(BaseModel):
    """Where the goods go and who buys. There is deliberately no field for tax type or special supplies."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    route: Literal["pickup", "delivery"] = "pickup"
    recipient_name: str | None = Field(default=None, max_length=200)
    recipient_address: str | None = Field(default=None, max_length=500)
    recipient_state_code: str | None = Field(default=None, max_length=2)
    delivery_address: str | None = Field(default=None, max_length=500)
    delivery_state_code: str | None = Field(default=None, max_length=2)
    save_delivery_to_customer: StrictBool = False


class BillIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: StrictInt | None = Field(default=None, gt=0)
    tax_mode: Literal["inclusive", "exclusive"] | None = None       # default: setting tax_mode_default
    override_by: StrictInt | None = Field(default=None, gt=0)       # manager/owner allowing negative stock
    discount_approved_by: StrictInt | None = Field(default=None, gt=0)
    place_of_supply_approved_by: StrictInt | None = Field(default=None, gt=0)   # manager/owner approving a buyer GSTIN from another state
    whole_bill_discount_paise: StrictInt = Field(default=0, ge=0)
    approver_pin: str | None = Field(default=None, min_length=1, max_length=32)   # the approver's own PIN when it is not you
    supply: SupplyIn | None = None                                  # used only after the GST cutover
    lines: list[BillLineIn] = Field(min_length=1)
    payments: list[PaymentIn] | None = None                         # required to post; ignored by the preview


def one_approver_for_override(user: Principal, data: dict) -> None:
    """A bill carries one approver_pin, so a stock override approved by someone else cannot also be combined with a discount or
    buyer-GSTIN approval by a third person. Refuse that before any PIN is checked, so nobody's wrong-PIN count is burned."""
    override = data["override_by"]
    if override is None or override == user.id:
        return
    others = {data["discount_approved_by"], data["place_of_supply_approved_by"]} - {None, user.id, override}
    if others:
        raise ServiceError(400, "Use one approver for the stock override and the other approvals on this bill: "
                                "choose the same owner or manager for all of them.")


@router.post("/preview")
def preview_bill(body: BillIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data.pop("approver_pin")
    data["cashier_id"] = user.id
    return billing.preview(db, data)


@router.post("", status_code=201)
def create_bill(body: BillIn, response: Response, idempotency_key: str | None = Header(default=None),
                user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    one_approver_for_override(user, data)
    check_approver(db, user, data["override_by"], data["approver_pin"])
    data["cashier_id"] = user.id
    document, replayed = billing.create_bill(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_bills(customer_id: int | None = None, limit: int = Query(50, ge=1, le=500), search: str | None = None, db=Depends(get_db)):
    return billing.list_bills(db, customer_id, limit, search)


@router.get("/{bill_id}")
def get_bill(bill_id: int, db=Depends(get_db)):
    return billing.get_bill(db, bill_id)


@router.get("/{bill_id}/print", response_class=HTMLResponse)
def print_bill(bill_id: int, format: Literal["80mm", "a5", "invoice_a5", "invoice_a5_portrait"] = "80mm",
               copy: Literal["original", "duplicate"] = "duplicate", db=Depends(get_db)):
    try:
        bill = billing.get_bill(db, bill_id)
        if bill.get("gst") is not None:
            missing = invoice_data.missing_seller_snapshot(bill["gst"])
            if missing:
                raise invoice_data.seller_snapshot_error(missing)
        if format in ("invoice_a5", "invoice_a5_portrait"):
            orientation = "portrait" if format == "invoice_a5_portrait" else "landscape"
            return HTMLResponse(invoice_a5_render.render_invoice_a5(
                invoice_data.build_invoice(db, bill, copy), orientation=orientation))
        return HTMLResponse(receipt_render.render_posted_bill(bill, format, print_identity.load_print_identity(db)))
    except ServiceError as exc:
        if exc.status_code in (404, 409):
            return HTMLResponse(receipt_render.render_print_error(exc.detail), status_code=exc.status_code)
        raise
