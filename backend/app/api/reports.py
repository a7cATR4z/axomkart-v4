"""M4 read-only reports backed directly by the frozen schema views."""
from fastapi import APIRouter, Depends

from app.db.deps import get_db
from app.services import gst_workings
from app.services.errors import ServiceError
from app.api.security import Principal, require_user

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/trial-balance")
def trial_balance(db=Depends(get_db)):
    """Return every account's posted debit, credit and net from the schema view."""
    return db.all("SELECT code, name, type, debit, credit, net FROM trial_balance ORDER BY code")


@router.get("/gst-workings")
def gst_workings_report(period_type: str | None = None, period_key: str | None = None,
                        db=Depends(get_db), user: Principal = Depends(require_user)):
    """Return an owner/manager-only, read-only GST workings report."""
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only owners and managers can view GST workings.")
    return gst_workings.get_workings(db, period_type, period_key)
