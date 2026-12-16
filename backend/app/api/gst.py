import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import c6_support, gst, gst_export, gst_reclass
from app.services.errors import ServiceError
from app.services.ledger import atomic

router = APIRouter(prefix="/api/gst", tags=["gst"])
Paise = StrictInt


class Figures(BaseModel):
    """The accountant's approved figures, entered as given (paise). Nothing here is calculated."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    igst_credit_used: Paise = Field(ge=0, le=100_000_000_000)
    cgst_credit_used: Paise = Field(ge=0, le=100_000_000_000)
    sgst_credit_used: Paise = Field(ge=0, le=100_000_000_000)
    payable_igst: Paise = Field(ge=0, le=100_000_000_000)
    payable_cgst: Paise = Field(ge=0, le=100_000_000_000)
    payable_sgst: Paise = Field(ge=0, le=100_000_000_000)


class SetoffIn(Figures):
    period_end: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class CorrectionIn(Figures):
    reason: str = Field(min_length=1, max_length=200)


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    amount: StrictInt = Field(gt=0, le=100_000_000_000)
    mode: Literal["cash", "upi", "card", "bank"]
    challan_reference: str | None = Field(default=None, max_length=100)


def _respond(result, response: Response):
    document, replayed = result
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.post("/setoffs", status_code=201)
def create_setoff(body: SetoffIn, response: Response, idempotency_key: str | None = Header(default=None),
                  user: Principal = Depends(require_user), db=Depends(get_db)):
    return _respond(gst.create_setoff(db, {**body.model_dump(), "user_id": user.id}, idempotency_key), response)


@router.get("/setoffs")
def list_setoffs(db=Depends(get_db)):
    return gst.list_setoffs(db)


@router.get("/setoffs/{period_end}")
def get_setoff(period_end: str, db=Depends(get_db)):
    return gst.get_setoff(db, period_end)


@router.post("/setoffs/{period_end}/corrections", status_code=201)
def correct_setoff(period_end: str, body: CorrectionIn, response: Response, idempotency_key: str | None = Header(default=None),
                   user: Principal = Depends(require_user), db=Depends(get_db)):
    return _respond(gst.correct_setoff(db, period_end, {**body.model_dump(), "user_id": user.id}, idempotency_key), response)


@router.post("/payments", status_code=201)
def create_payment(body: PaymentIn, response: Response, idempotency_key: str | None = Header(default=None),
                   user: Principal = Depends(require_user), db=Depends(get_db)):
    return _respond(gst.create_payment(db, {**body.model_dump(), "user_id": user.id}, idempotency_key), response)


@router.get("/payments")
def list_payments(limit: int = Query(default=50, ge=1, le=500), db=Depends(get_db)):
    return gst.list_payments(db, limit)


@router.get("/payments/{payment_no}")
def get_payment(payment_no: str, db=Depends(get_db)):
    return gst.get_payment(db, payment_no)


class ReclassIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    bill_line_ids: list[StrictInt] = Field(min_length=1, max_length=500)
    new_class: Literal["nil_rated", "exempt", "non_gst"]
    reason: str = Field(min_length=1, max_length=300)
    confirm: StrictBool = False          # false: show what would change and write nothing


@router.get("/classification-pending")
def classification_pending(db=Depends(get_db)):
    return gst_reclass.pending(db)


@router.post("/reclassifications")
def reclassify(body: ReclassIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    return gst_reclass.classify(db, user_id=user.id, role=user.role, **body.model_dump())


class Gstr1Attestations(BaseModel):
    """Owner/manager attestations gating the draft. Every flag must be explicitly true."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    no_reverse_charge_supplies: StrictBool
    no_sez_or_deemed_export_supplies: StrictBool
    no_ecommerce_supplies: StrictBool
    no_differential_percent_supplies: StrictBool
    no_export_supplies: StrictBool
    no_cess_supplies: StrictBool
    aato_band: Literal["up_to_5cr", "above_5cr"]


class Gstr1DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    period_type: Literal["month", "quarter"]
    period_key: str = Field(pattern=r"^\d{4}-\d{2}(-\d{2}-Q[1-4])?$")
    attestations: Gstr1Attestations


class DraftCorrectionIn(BaseModel):
    """One whitelisted draft-only field correction. Posted bills/lines are never edited."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    bill_line_id: StrictInt = Field(gt=0)
    field: Literal["hsn", "uqc_code"]
    new_value: str = Field(min_length=1, max_length=30)
    reason: str = Field(min_length=1, max_length=300)


@router.post("/draft-corrections")
def create_draft_correction(body: DraftCorrectionIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    """Store an audited draft correction (actor, timestamp, reason, before/after). Owner/manager only."""
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only owners and managers can correct draft fields.")
    return gst_export.correct_draft_field(db, user_id=user.id, role=user.role, **body.model_dump())


@router.get("/draft-corrections")
def list_draft_corrections(period_type: str, period_key: str,
                           user: Principal = Depends(require_user), db=Depends(get_db)):
    """Draft-correction history for a period. Owner/manager only, like the preview.

    Both period parameters are required (422 when missing) - an unbounded history
    across all periods is never returned.
    """
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only owners and managers can view draft corrections.")
    return {"corrections": gst_export.draft_correction_history(db, period_type, period_key)}


class DraftBillCorrectionIn(BaseModel):
    """One whitelisted draft-only bill correction. Posted bills/snapshots are never edited."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    bill_id: StrictInt = Field(gt=0)
    field: Literal["recipient_gstin"]
    new_value: str = Field(min_length=1, max_length=30)
    reason: str = Field(min_length=1, max_length=300)


@router.post("/draft-bill-corrections")
def create_draft_bill_correction(body: DraftBillCorrectionIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    """Store an audited draft bill correction (actor, timestamp, reason, before/after). Owner/manager only."""
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only owners and managers can correct draft fields.")
    return gst_export.correct_bill_draft_field(db, user_id=user.id, role=user.role, **body.model_dump())


@router.post("/gstr1-preview")
def preview_gstr1_draft(body: Gstr1DraftIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    """Preview a draft GSTR-1 with structured, classified blockers. Owner/manager only.

    Blockers never raise here: each carries code/category/message, the affected
    invoice/line and current value, and an explicit correction action where safe.
    The payload is included only when nothing blocks; filing readiness stays false.
    """
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only owners and managers can preview the draft GSTR-1 JSON.")
    return gst_export.preview_gstr1(db, body.period_type, body.period_key,
                                    attestations=body.attestations.model_dump())


@router.post("/gstr1-draft")
def download_gstr1_draft(body: Gstr1DraftIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    """Download a clearly-labelled DRAFT GSTR-1 JSON. Owner/manager only, like GST workings.

    Never a filing or portal upload: filing readiness stays not_ready_to_file, and any
    service blocker (ServiceError 409) refuses the download with the blockers as detail.
    A successful download is audit-logged (actor, period, attestations, payload digest).
    """
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only owners and managers can download the draft GSTR-1 JSON.")
    result = gst_export.build_gstr1(db, body.period_type, body.period_key,
                                    attestations=body.attestations.model_dump())
    payload, meta = result["payload"], result["meta"]
    with atomic(db, immediate=True):
        c6_support.audit(db, user_id=user.id, action="gstr1_draft_downloaded", reference=payload["fp"],
                         details={"period_type": body.period_type, "period_key": body.period_key,
                                  "gstin": payload["gstin"], "attestations": body.attestations.model_dump(),
                                  "payload_sha256_audit_only": hashlib.sha256(
                                      json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest(),
                                  "sections": sorted(payload.keys())})
    filename = f"gstr1-DRAFT-{payload['fp']}-{payload['gstin']}-NOT-UPLOAD-READY.json"
    return JSONResponse(content=payload, media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Draft-Status": meta["status"],
        "X-Filing-Readiness": meta["filing_readiness"],
    })
