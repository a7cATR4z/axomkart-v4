from datetime import date

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse

from app.db.deps import get_db
from app.services import customer_receipts, party_ledger, print_identity
from app.services.party_statement_render import render_party_statement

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


@router.get("/balances/{customer_id}/ledger")
def ledger(customer_id: int, from_date: date | None = Query(default=None), to_date: date | None = Query(default=None),
           db=Depends(get_db)):
    """Date-range customer ledger from posted journal entries (defaults: current financial year to date)."""
    return party_ledger.customer_ledger(db, customer_id, from_date, to_date)


@router.get("/balances/{customer_id}/ledger/print", response_class=HTMLResponse)
def print_ledger(customer_id: int, from_date: date | None = Query(default=None), to_date: date | None = Query(default=None),
                 db=Depends(get_db)):
    """Printable customer statement. Read-only; creates nothing."""
    return HTMLResponse(render_party_statement(
        party_ledger.customer_ledger(db, customer_id, from_date, to_date),
        print_identity.load_print_identity(db)))


@router.get("/outstanding")
def outstanding(customer_id: int | None = None, db=Depends(get_db)):
    return customer_receipts.outstanding(db, customer_id)


@router.get("/unallocated")
def unallocated(customer_id: int | None = None, db=Depends(get_db)):
    return customer_receipts.unallocated(db, customer_id)
