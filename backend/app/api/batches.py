from fastapi import APIRouter, Depends, Query

from app.db.deps import get_db
from app.services import batches

router = APIRouter(prefix="/api/batches", tags=["batches"])


@router.get("")
def list_batches(item_id: int | None = Query(None, gt=0), include_empty: int = Query(0, ge=0, le=1), db=Depends(get_db)):
    return batches.list_batches(db, item_id, bool(include_empty))


@router.get("/expiry")
def expiry_report(days: int = Query(30, ge=0, le=3650), db=Depends(get_db)):
    return batches.expiry_report(db, days)
