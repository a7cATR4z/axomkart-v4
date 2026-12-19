from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import fy_close

router = APIRouter(prefix="/api/fy-close", tags=["fy-close"])


class FyCloseIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    fy_label: str = Field(pattern=r"^\d{4}-\d{2}$")               # e.g. 2026-27
    notes: str | None = Field(default=None, max_length=500)


@router.post("", status_code=201)
def close_year(body: FyCloseIn, response: Response, idempotency_key: str | None = Header(default=None),
               user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump()
    data["user_id"] = user.id
    document, replayed = fy_close.close_year(db, data, idempotency_key)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return document


@router.get("")
def list_closes(db=Depends(get_db)):
    return fy_close.list_closes(db)


@router.get("/{fy_label}")
def get_close(fy_label: str, db=Depends(get_db)):
    return fy_close.get_close(db, fy_label)
