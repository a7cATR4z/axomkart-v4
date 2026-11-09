from fastapi import APIRouter, Depends

from app.db.deps import get_db
from app.services import stock

router = APIRouter(prefix="/api/payables", tags=["payables"])


@router.get("/balances")
def balances(db=Depends(get_db)):
    return stock.supplier_balances(db)


@router.get("/balances/{supplier_id}")
def balance(supplier_id: int, db=Depends(get_db)):
    return stock.supplier_balance(db, supplier_id)


@router.get("/outstanding")
def outstanding(supplier_id: int | None = None, db=Depends(get_db)):
    return stock.purchases_outstanding(db, supplier_id)


@router.get("/unallocated")
def unallocated(db=Depends(get_db)):
    return stock.supplier_unallocated(db)
