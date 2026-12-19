from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.api.security import Principal, require_user
from app.services import period_lock

router = APIRouter(prefix="/api/period-lock", tags=["period-lock"])


class AdvanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    locked_through: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


@router.get("")
def get_lock(db=Depends(get_db)):
    return period_lock.current(db)


@router.post("/advance")
def advance_lock(body: AdvanceIn, user: Principal = Depends(require_user), db=Depends(get_db)):
    data = body.model_dump()
    data["user_id"] = user.id
    return period_lock.advance(db, data)
