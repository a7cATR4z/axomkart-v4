"""GST UQC mapping API (P1G2 slice S1). Operational only: nothing here is ready to file; no UI in this slice."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.api.security import Principal, require_owner
from app.db.deps import get_db
from app.services import uqc_map

router = APIRouter(prefix="/api/gst-uqc", tags=["gst-uqc"])


class MappingIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    unit: str = Field(min_length=1, max_length=200)
    uqc: str = Field(min_length=1, max_length=3)
    effective_from: str = Field(max_length=10)


class CorrectionIn(MappingIn):
    confirm: str = Field(max_length=300)


@router.get("")
def read_mapping(db=Depends(get_db)):
    return uqc_map.overview(db)


@router.put("/map", status_code=201)
def add_mapping(body: MappingIn, user: Principal = Depends(require_owner), db=Depends(get_db)):
    return uqc_map.add_mapping(db, user.id, unit=body.unit, uqc=body.uqc, effective_from=body.effective_from, retroactive=False)


@router.post("/map/correction", status_code=201)
def add_retroactive_correction(body: CorrectionIn, user: Principal = Depends(require_owner), db=Depends(get_db)):
    return uqc_map.add_mapping(db, user.id, unit=body.unit, uqc=body.uqc, effective_from=body.effective_from, retroactive=True,
                               confirm=body.confirm)
