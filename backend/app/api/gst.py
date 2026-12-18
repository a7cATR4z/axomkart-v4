import hashlib
import json
import re
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import c6_support, gst, gst_2b_match, gst_export, gst_reclass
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


# Second-audit FIX 3: exactly six ASCII digits, MMYYYY, month 01-12. fullmatch (never .match(): Python's $
# also matches before a trailing newline). Note the API whitespace behaviour: every string field of this
# payload is trimmed by pydantic (str_strip_whitespace) BEFORE validation, so " 122026\n" reaches the
# validator as "122026". The engine itself trims nothing and would reject a padded period.
MMYYYY_PATTERN = re.compile(r"(0[1-9]|1[0-2])[0-9]{4}")


def _mm_yyyy(value: str) -> str:
    """A GSTR period is MMYYYY with a real month (01-12). 002026, 132026 and 992026 are refused."""
    if not MMYYYY_PATTERN.fullmatch(value):
        raise ValueError("must be exactly six ASCII digits, MMYYYY with month 01-12")
    return value


class Gstr2bDocumentIn(BaseModel):
    """One normalized GSTR-2B B2B invoice document. Field names map 1:1 onto the portal GSTR-2B B2B columns
    (GSTIN of supplier, Invoice number, Invoice date, Taxable value, IGST, CGST, SGST, Cess, Return Period for
    which the invoice is reported in GSTR-1/IFF). Amounts are integer paise. This is the slice's normalized import
    shape, not a verified portal-download parser: parsing real downloads is a gated follow-up.

    Policy: a missing supplier GSTIN or an invalid-format GSTIN is accepted and listed as a flagged, reviewable
    record (unsupported_missing_gstin / unsupported_invalid_gstin); it is never matched and never silently
    discarded. A genuinely omitted doctype defaults to invoice (compatibility); an explicitly empty,
    whitespace-only or null doctype is blank and is listed unsupported_document_type - it never becomes
    invoice. Structurally malformed input (bad period, negative amounts, missing invoice number) is refused
    here with an actionable 422. Whitespace: every string field is trimmed before validation (see
    MMYYYY_PATTERN); the engine behind this endpoint trims nothing."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    supplier_gstin: str = Field(default="", max_length=30)   # empty/missing is allowed: such documents are flagged, never matched
    invoice_no: str = Field(min_length=1, max_length=64)
    invoice_date: date | None = None
    taxable_value: StrictInt = Field(ge=0)
    igst: StrictInt = Field(ge=0, default=0)
    cgst: StrictInt = Field(ge=0, default=0)
    sgst: StrictInt = Field(ge=0, default=0)
    cess: StrictInt = Field(ge=0, default=0)
    return_period: str
    # Omitted -> defaults to invoice at the endpoint; explicit null/empty/whitespace -> unsupported at the engine.
    doctype: str | None = Field(default=None, max_length=30)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("return_period")
    @classmethod
    def _check_return_period(cls, value: str) -> str:
        return _mm_yyyy(value)


class Gstr2bMatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    statement_period: str   # MMYYYY of the GSTR-2B statement being matched, month 01-12
    documents: list[Gstr2bDocumentIn] = Field(default_factory=list)   # an empty statement is valid

    @field_validator("statement_period")
    @classmethod
    def _check_statement_period(cls, value: str) -> str:
        return _mm_yyyy(value)


@router.post("/gstr2b-match")
def match_gstr2b(body: Gstr2bMatchIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    """Read-only GSTR-2B document matching against posted purchases. Owner/manager only.

    Writes nothing (no import table and no audit row in this slice), files nothing, and never infers ITC
    eligibility from a match: the section 16(2) CGST Act conditions beyond a 2B presence are not decided here
    and the owner-approved ITC policy does not exist yet. The response always carries
    itc_eligibility = not_determined; see docs/GST_SLICE_2B_MATCH_DESIGN.md for the gated follow-ups.

    Whitespace normalization (second-audit FIX 3): pydantic trims leading/trailing whitespace on every string
    field of the payload BEFORE validation, so " 122026\\n" is validated as "122026". The engine trims nothing
    and enforces six ASCII digits via fullmatch; only this API layer performs the trim.
    Doctype (second-audit FIX 2): a genuinely omitted doctype is defaulted to invoice here for compatibility;
    an explicitly empty, whitespace-only or null doctype is passed through as blank and listed
    unsupported_document_type by the engine."""
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only owners and managers can run GSTR-2B matching.")
    statement_documents = []
    for document in body.documents:
        data = document.model_dump(mode="json")
        if "doctype" not in document.model_fields_set:
            data["doctype"] = "invoice"      # genuinely omitted -> compatibility default; blank stays blank
        statement_documents.append(data)
    report = gst_2b_match.match(gst_2b_match.load_posted_purchases(db), statement_documents,
                                body.statement_period)
    return JSONResponse(content=report, headers={
        "X-Itc-Eligibility": "not-determined",
        "X-Filing-Readiness": "not_ready_to_file",
    })
