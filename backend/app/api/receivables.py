from fastapi import APIRouter, Depends

from app.db.deps import get_db
from app.services import customer_receipts

router = APIRouter(prefix="/api/receivables", tags=["receivables"])


@router.get("/balances")
def balances(db=Depends(get_db)):
    rows = customer_receipts.receivables(db)
    for row in rows:
        row["difference"] = row["ledger_balance"] - row["balance"]
        row["ok"] = row["difference"] == 0
    return rows


@router.get("/balances/{customer_id}")
def balance(customer_id: int, db=Depends(get_db)):
    return customer_receipts.receivable(db, customer_id)


@router.get("/outstanding")
def outstanding(customer_id: int | None = None, db=Depends(get_db)):
    return customer_receipts.outstanding(db, customer_id)


@router.get("/unallocated")
def unallocated(customer_id: int | None = None, db=Depends(get_db)):
    return customer_receipts.unallocated(db, customer_id)
