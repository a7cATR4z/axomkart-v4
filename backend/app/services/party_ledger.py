"""Date-range customer/supplier party ledgers and statements (read-only).

Entries come from posted journal lines on the control accounts (1200 Customer
Receivables, 2000 Supplier Payables) that carry the party tag. Allocations are
subledger detail only: they explain which documents a payment settled and never
change the running balance (the receipt/payment document already did).

Balances reconcile two ways, both reported rather than hidden:
  * summary_balance  -- the existing customer_balance / supplier_balance views
                        (master opening balance + document subledger totals);
  * ledger_balance   -- all-time posted journal balance on the control account.
A statement period closing balance is the ledger balance at the period end; it
equals the summary only when the period runs to the latest entry.
"""
from datetime import date, datetime

from app.services.errors import ServiceError
from app.services.ledger import now_ist


def _parse_date(value, label: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ServiceError(422, f"{label} must be a date in YYYY-MM-DD format") from None


def default_period() -> tuple[date, date]:
    """Current Indian financial year (1 Apr) through today (IST), for statement defaults."""
    today = datetime.strptime(now_ist()[:10], "%Y-%m-%d").date()
    start_year = today.year if today.month >= 4 else today.year - 1
    return date(start_year, 4, 1), today


def _period(from_date, to_date) -> tuple[date, date]:
    start = _parse_date(from_date, "from_date") if from_date else default_period()[0]
    end = _parse_date(to_date, "to_date") if to_date else default_period()[1]
    if start > end:
        raise ServiceError(422, "from_date must be on or before to_date")
    return start, end


def _refs(db, source_type: str, ids: set[int]) -> dict[int, str]:
    """Document numbers for a set of journal source refs (ids are ints validated by the caller)."""
    if not ids:
        return {}
    tables = {
        "sale": ("bills", "invoice_no"),
        "sales_return": ("sales_returns", "return_no"),
        "purchase": ("purchases", "bill_no"),
        "purchase_return": ("purchase_returns", "return_no"),
    }
    table, column = tables[source_type]
    rows = db.all(f"SELECT id, {column} AS ref FROM {table} WHERE id IN ({', '.join(str(int(i)) for i in sorted(ids))})")
    return {int(row["id"]): row["ref"] for row in rows}


def _ledger(db, *, party_type: str, party_id: int, account_code: str,
            party_table: str, party_columns: str, balance_view: str,
            from_date, to_date, allocations_sql: str) -> dict:
    start, end = _period(from_date, to_date)
    party = db.one(f"SELECT {party_columns} FROM {party_table} WHERE id = :id", {"id": party_id})
    if party is None:
        raise ServiceError(404, "Customer not found" if party_type == "customer" else "Supplier not found")

    # For customers the running balance is debit-normal (debit - credit);
    # for suppliers it is the amount owed, credit-normal (credit - debit).
    sign = "l.debit - l.credit" if party_type == "customer" else "l.credit - l.debit"
    base = (
        "FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id "
        "JOIN accounts a ON a.id = l.account_id "
        "WHERE e.status = 'posted' AND a.code = :account AND l.party_type = :ptype AND l.party_id = :party"
    )
    params = {"account": account_code, "ptype": party_type, "party": party_id}
    opening = db.one(
        f"SELECT COALESCE(SUM({sign}), 0) AS amount {base} AND e.entry_date < :start",
        {**params, "start": start.isoformat()})["amount"]
    ledger_all = db.one(f"SELECT COALESCE(SUM({sign}), 0) AS amount {base}", params)["amount"]
    raw = db.all(
        "SELECT e.entry_date, e.journal_no, e.source_type, e.source_ref, e.memo, l.debit, l.credit "
        + base + " AND e.entry_date BETWEEN :start AND :end ORDER BY e.entry_date, e.id, l.id",
        {**params, "start": start.isoformat(), "end": end.isoformat()},
    )

    wanted: dict[str, set[int]] = {}
    for entry in raw:
        if entry["source_type"] in ("sale", "sales_return", "purchase", "purchase_return"):
            try:
                wanted.setdefault(entry["source_type"], set()).add(int(entry["source_ref"]))
            except (TypeError, ValueError):
                pass
    ref_maps = {kind: _refs(db, kind, ids) for kind, ids in wanted.items()}

    entries, running = [], int(opening)
    for entry in raw:
        movement = int(entry["debit"]) - int(entry["credit"]) if party_type == "customer" \
            else int(entry["credit"]) - int(entry["debit"])
        running += movement
        ref = ref_maps.get(entry["source_type"], {}).get(_safe_int(entry["source_ref"]))
        if entry["source_type"] == "opening":
            document_ref = "Opening balances"
        elif entry["source_type"] in ("customer_receipt", "supplier_payment"):
            document_ref = entry["source_ref"]
        else:
            document_ref = ref or entry["source_ref"]
        entries.append({
            **entry,
            "document_ref": document_ref,
            "running_balance": running,
        })

    allocations = db.all(allocations_sql, {"party": party_id, "start": start.isoformat(), "end": end.isoformat()})
    summary = db.one(f"SELECT balance FROM {balance_view} WHERE {'customer_id' if party_type == 'customer' else 'supplier_id'} = :id",
                     {"id": party_id})
    summary_balance = int(summary["balance"]) if summary else int(party.get("opening_balance") or 0)
    return {
        "party_type": party_type,
        "party_id": party_id,
        "party": dict(party),
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "opening_balance": int(opening),
        "closing_balance": running,
        "total_debit": sum(int(e["debit"]) for e in entries),
        "total_credit": sum(int(e["credit"]) for e in entries),
        "net_movement": running - int(opening),
        "entries": entries,
        "allocations": allocations,
        "summary_balance": summary_balance,
        "ledger_balance": int(ledger_all),
        "difference": int(ledger_all) - summary_balance,
        "ok": int(ledger_all) - summary_balance == 0,
        "after_period_net": int(ledger_all) - running,
    }


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def customer_ledger(db, customer_id: int, from_date=None, to_date=None) -> dict:
    return _ledger(
        db, party_type="customer", party_id=customer_id, account_code="1200",
        party_table="customers", party_columns="id, code, name, phone, address, opening_balance",
        balance_view="customer_balance", from_date=from_date, to_date=to_date,
        allocations_sql=(
            "SELECT a.allocated_at, a.amount, b.invoice_no AS document_ref, r.receipt_no AS payment_ref "
            "FROM receipt_allocations a JOIN bills b ON b.id = a.bill_id "
            "JOIN customer_receipts r ON r.id = a.receipt_id "
            "WHERE r.customer_id = :party AND substr(a.allocated_at, 1, 10) BETWEEN :start AND :end "
            "ORDER BY a.allocated_at, a.id"),
    )


def supplier_ledger(db, supplier_id: int, from_date=None, to_date=None) -> dict:
    return _ledger(
        db, party_type="supplier", party_id=supplier_id, account_code="2000",
        party_table="suppliers", party_columns="id, code, name, phone, address, opening_balance",
        balance_view="supplier_balance", from_date=from_date, to_date=to_date,
        allocations_sql=(
            "SELECT a.allocated_at, a.amount, p.bill_no AS document_ref, sp.payment_no AS payment_ref "
            "FROM supplier_payment_allocations a JOIN purchases p ON p.id = a.purchase_id "
            "JOIN supplier_payments sp ON sp.id = a.payment_id "
            "WHERE sp.supplier_id = :party AND substr(a.allocated_at, 1, 10) BETWEEN :start AND :end "
            "ORDER BY a.allocated_at, a.id"),
    )
