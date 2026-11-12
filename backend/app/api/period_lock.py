from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.db.deps import get_db
from app.services import period_lock

router = APIRouter(prefix="/api/period-lock", tags=["period-lock"])


class AdvanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: StrictInt = Field(gt=0)                              # an unverified user-id claim until M3
    locked_through: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


@router.get("")
def get_lock(db=Depends(get_db)):
    return period_lock.current(db)


@router.post("/advance")
def advance_lock(body: AdvanceIn, db=Depends(get_db)):
    return period_lock.advance(db, body.model_dump())
