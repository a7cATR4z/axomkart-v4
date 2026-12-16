from datetime import date

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse

from app.db.deps import get_db
from app.services import party_ledger, print_identity, stock
from app.services.party_statement_render import render_party_statement

router = APIRouter(prefix="/api/payables", tags=["payables"])


@router.get("/balances")
def balances(db=Depends(get_db)):
    return stock.supplier_balances(db)


@router.get("/balances/{supplier_id}")
def balance(supplier_id: int, db=Depends(get_db)):
    return stock.supplier_balance(db, supplier_id)


@router.get("/balances/{supplier_id}/ledger")
def ledger(supplier_id: int, from_date: date | None = Query(default=None), to_date: date | None = Query(default=None),
           db=Depends(get_db)):
    """Date-range supplier ledger from posted journal entries (defaults: current financial year to date).

    Running balance is credit-normal: positive means owed to the supplier, negative an advance.
    """
    return party_ledger.supplier_ledger(db, supplier_id, from_date, to_date)


@router.get("/balances/{supplier_id}/ledger/print", response_class=HTMLResponse)
def print_ledger(supplier_id: int, from_date: date | None = Query(default=None), to_date: date | None = Query(default=None),
                 db=Depends(get_db)):
    """Printable supplier statement. Read-only; creates nothing."""
    return HTMLResponse(render_party_statement(
        party_ledger.supplier_ledger(db, supplier_id, from_date, to_date),
        print_identity.load_print_identity(db)))


@router.get("/outstanding")
def outstanding(supplier_id: int | None = None, db=Depends(get_db)):
    return stock.purchases_outstanding(db, supplier_id)


@router.get("/unallocated")
def unallocated(db=Depends(get_db)):
    return stock.supplier_unallocated(db)
