# Sales return credit (revision 0006)

Reusable customer credit created by a `credit_adjust` sales return can settle later credit bills.

## What the return really is

A return reduces its own bill first, oldest return first, against what that bill still owed after
customer-receipt allocations. Only the remainder is store credit:

```
capacity       = max(0, bill.credit_due - receipt allocations on the bill)
absorbed       = min(return.refund_amount, max(0, capacity - earlier credit-adjust refunds on the bill))
available      = refund_amount - absorbed - credit still live on other bills
```

So the same money is never counted against the original bill and a later bill. A return on a fully
paid bill is therefore all credit; a return on a partly unpaid bill first cancels what was still due.

Cash, UPI and card refunds are refunds, not credit. They never appear in `sales_return_credit` and can
never be reused.

## Applying it

When a credit bill posts, `customer_receipts.apply_on_account_to_bill` first applies unapplied receipt
money (unchanged behaviour), then `apply_return_credit_to_bill` uses the oldest unused return credit for
what is left. Both run inside the bill's transaction before the sale journal is posted.

Each use writes one immutable `sales_return_allocations` row with the source return, target bill, amount,
date/time and actor, plus an audit row `sales_return_credit_applied`. Applying credit posts **no journal
entry**: the return already credited Receivables (1200) once. Journal totals therefore do not change when
existing credit is moved to another bill.

Ordering and safety are enforced in SQLite as well as the service:

- same customer, posted credit-adjust return, posted target bill with credit due;
- the target cannot be the return's original bill;
- per-return cap = what that return left unused;
- per-bill cap = what the bill still owes after receipt allocations, its own credit-adjust returns and
  return credit already used;
- receipt allocations are also capped after return credit, so a bill cannot be paid twice.

## Void and reversal

A void of a bill that used return credit releases those applications automatically (the application view
reports `effective = 0`), so the credit becomes available again. The rows are kept for audit; no journal
is edited. Voiding such a bill with a cash/UPI/card refund is refused with a clear reason: the money was
never paid in cash, so it must be voided as a credit adjustment.

## Views

- `sales_return_credit` - per return: refund, `consumed_by_original_bill`, `applied_to_bills`, `available_credit`.
- `customer_return_credit` - per customer: `available_credit`, `applied_to_bills`.
- `bill_outstanding` - redefined so `credit_adjusted` = its own consumed returns + return credit used on it,
  and `outstanding` is never negative.

Reconciliation identity:

```
customer_balance.balance
  = customer.opening_balance
  + SUM(bill_outstanding.outstanding)
  - customer_unallocated.on_account
  - customer_return_credit.available_credit
```

## Applying the migration to an existing database

Revision `0006_sales_return_credit` is forward-only and additive; it does not edit past journals or
documents. Take a verified backup first, then:

```
set DATABASE_URL=sqlite:///C:/path/to/axomkart.db
python -m alembic -c backend/alembic.ini upgrade head
```

The backup/restore tool upgrades an older archive on its staged copy automatically. A fresh database
built from `schema.sql` already includes the revision; no migration step is needed.

## Known assumptions

- Applications are derived live from the views, so a later partial return or void on the target bill
  releases exactly the credit that bill no longer needs.
- Cash/UPI/card returns on a bill partly settled by return credit do not release that credit (they must
  not become reusable credit). Such a return should be recorded as `credit_adjust` when the credit needs
  to go back to the customer.
- Voiding a bill that also has receipt allocations follows the pre-existing void behaviour for the
  receipt-paid part.
