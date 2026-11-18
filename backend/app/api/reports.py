"""M4 read-only reports backed directly by the frozen schema views."""
from fastapi import APIRouter, Depends

from app.db.deps import get_db

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/trial-balance")
def trial_balance(db=Depends(get_db)):
    """Return every account's posted debit, credit and net from the schema view."""
    return db.all("SELECT code, name, type, debit, credit, net FROM trial_balance ORDER BY code")
