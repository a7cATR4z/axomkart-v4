from fastapi import APIRouter, Depends, Query

from app.api.security import Principal, require_user
from app.db.deps import get_db
from app.services import expenses

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/profit-and-loss")
def profit_and_loss(start_date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"),
                    end_date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"),
                    user: Principal = Depends(require_user), db=Depends(get_db)):
    return expenses.profit_and_loss(db, user.id, start_date, end_date)
