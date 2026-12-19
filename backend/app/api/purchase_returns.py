from typing import Literal

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import purchase_returns, purchasing
from app.services.errors import ServiceError
from app.services.receipt_render import _money as _fmt_money, _rate as _fmt_rate
from app.services.return_note_render import render_return_note

router = APIRouter(prefix="/api/purchase-returns", tags=["purchase-returns"])


class PurchaseReturnLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purchase_line_id: StrictInt = Field(gt=0)
    qty_milli: StrictInt = Field(gt=0)                     # 1 unit = 1000


class PurchaseReturnIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    purchase_id: StrictInt = Field(gt=0)
    settlement_mode: Literal["cash", "upi", "bank", "credit_adjust"]
    reason: str | None = None
    lines: list[PurchaseReturnLineIn] = Field(min_length=1)


@router.post("", status_code=201)
def create_purchase_return(body: PurchaseReturnIn, response: Response, idempotency_key: str | None = Header(default=None),
                           user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump(mode="json")
    data["cashier_id"] = user.id
    document, replayed = purchase_returns.create_return(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_purchase_returns(purchase_id: int | None = None, supplier_id: int | None = None, db=Depends(get_db)):
    return purchase_returns.list_returns(db, purchase_id, supplier_id)


@router.get("/{return_id}")
def get_purchase_return(return_id: int, db=Depends(get_db)):
    return purchase_returns.get_return(db, return_id)


@router.get("/{return_id}/debit-note", response_class=HTMLResponse)
def print_debit_note(return_id: int, db=Depends(get_db)):
    returned = purchase_returns.get_return(db, return_id)
    if returned["status"] != "posted":
        raise ServiceError(409, "Only a posted purchase return can be printed as a debit note")
    original = purchasing.get_purchase(db, returned["purchase_id"])
    supplier = db.one("SELECT code, name, phone, address FROM suppliers WHERE id = :id", {"id": returned["supplier_id"]})
    purchase_lines = {int(line["id"]): line for line in original["lines"]}
    lines = []
    for line in returned["lines"]:
        source = purchase_lines.get(int(line["purchase_line_id"]), {})
        item = db.one("SELECT sku, name, unit FROM items WHERE id = :id", {"id": line["item_id"]})
        product = (item["sku"] + " · " + item["name"]) if item else "Item"
        rate_text = None
        if source.get("unit_cost") is not None and source.get("gst_rate_bp") is not None:
            rate_text = f"{_fmt_money(source['unit_cost'])} @ {_fmt_rate(source['gst_rate_bp'])}"
        lines.append({**line, "product": product, "hsn": source.get("hsn"), "unit": item.get("unit") if item else None,
                      "rate_text": rate_text})
    return HTMLResponse(render_return_note(
        note_type="debit", number=returned["return_no"], note_date=returned["return_at"], party_label="Supplier",
        party_name=supplier["name"] if supplier else "Supplier",
        party_details=[supplier.get("code"), supplier.get("phone"), supplier.get("address")] if supplier else [],
        source_label="Original supplier bill", source_number=original["bill_no"], source_date=original["bill_date"],
        settlement=returned["settlement_mode"], reason=returned["reason"], lines=lines, total=returned["total"]))
