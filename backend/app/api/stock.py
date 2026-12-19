from fastapi import APIRouter, Depends

from app.db.deps import get_db
from app.services import stock

router = APIRouter(prefix="/api/stock", tags=["stock"])


@router.get("")
def list_stock(db=Depends(get_db)):
    return stock.list_stock(db)


# Declared before /{item_id} so "reconciliation" is not read as an item id.
@router.get("/reconciliation")
def reconciliation(db=Depends(get_db)):
    return stock.reconciliation(db)


@router.get("/{item_id}")
def get_stock(item_id: int, db=Depends(get_db)):
    return stock.get_stock(db, item_id)
