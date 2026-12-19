
-- ============================================================
-- Revision 0006_sales_return_credit: unused credit-adjust sales-return credit settles later credit bills.
-- A return reduces its own bill first (oldest return first, against what that bill still owed after receipt
-- allocations). Only the remainder is reusable customer credit. Applying it never posts a journal entry: the
-- return already credited Receivables once, so the credit moves between bills, it is not created again.
-- Cash/UPI/card returns are refunds, not credit, and never appear here.
-- ============================================================
CREATE TABLE sales_return_allocations (                       -- one row per use of return credit on a later bill
  id INTEGER PRIMARY KEY,
  return_id INTEGER NOT NULL REFERENCES sales_returns(id),
  bill_id INTEGER NOT NULL REFERENCES bills(id),
  amount INTEGER NOT NULL CHECK (amount > 0),
  applied_at TEXT NOT NULL,
  applied_by INTEGER REFERENCES users(id),
  UNIQUE (return_id, bill_id)
);

-- What each return credit really is: how much of it the original bill consumed, how much is live on other bills,
-- and what is still available. Applications to a bill that was voided or returned in full release the credit.
CREATE VIEW sales_return_credit_application AS
  WITH live AS (
    SELECT a.id, a.return_id, a.bill_id, a.amount, a.applied_at, a.applied_by,
           b.credit_due,
           COALESCE((SELECT SUM(ra.amount) FROM receipt_allocations ra WHERE ra.bill_id = a.bill_id), 0) AS bill_allocated,
           COALESCE((SELECT SUM(r.refund_amount) FROM sales_returns r
                      WHERE r.bill_id = a.bill_id AND r.refund_mode = 'credit_adjust' AND r.status = 'posted'), 0) AS bill_refunds,
           COALESCE((SELECT SUM(p.amount) FROM sales_return_allocations p
                      WHERE p.bill_id = a.bill_id
                        AND (p.applied_at < a.applied_at OR (p.applied_at = a.applied_at AND p.id < a.id))), 0) AS prior_applied,
           EXISTS (SELECT 1 FROM bill_voids v WHERE v.bill_id = a.bill_id) AS bill_voided
    FROM sales_return_allocations a JOIN bills b ON b.id = a.bill_id
  )
  SELECT id, return_id, bill_id, amount, applied_at, applied_by,
         CASE WHEN bill_voided THEN 0
              ELSE MIN(amount, MAX(0, credit_due - bill_allocated - bill_refunds - prior_applied)) END AS effective
  FROM live;
CREATE VIEW sales_return_credit_basis AS
  SELECT r.id AS return_id, r.return_no, r.return_at, r.bill_id, r.customer_id, r.refund_amount,
         b.credit_due,
         COALESCE((SELECT SUM(ra.amount) FROM receipt_allocations ra WHERE ra.bill_id = r.bill_id), 0) AS bill_allocated,
         COALESCE((SELECT SUM(p.refund_amount) FROM sales_returns p
                    WHERE p.bill_id = r.bill_id AND p.refund_mode = 'credit_adjust' AND p.status = 'posted'
                      AND (p.return_at < r.return_at OR (p.return_at = r.return_at AND p.id < r.id))), 0) AS prior_refunds
  FROM sales_returns r JOIN bills b ON b.id = r.bill_id
  WHERE r.status = 'posted' AND r.refund_mode = 'credit_adjust';
CREATE VIEW sales_return_credit AS
  SELECT b.return_id, b.return_no, b.return_at, b.bill_id, b.customer_id, b.refund_amount,
         MIN(b.refund_amount, MAX(0, MAX(0, b.credit_due - b.bill_allocated) - b.prior_refunds)) AS consumed_by_original_bill,
         COALESCE((SELECT SUM(a.effective) FROM sales_return_credit_application a WHERE a.return_id = b.return_id), 0) AS applied_to_bills,
         b.refund_amount
           - MIN(b.refund_amount, MAX(0, MAX(0, b.credit_due - b.bill_allocated) - b.prior_refunds))
           - COALESCE((SELECT SUM(a.effective) FROM sales_return_credit_application a WHERE a.return_id = b.return_id), 0) AS available_credit
  FROM sales_return_credit_basis b;

-- Per-bill outstanding: its own returns (capped at what the bill still owed) plus earlier return credit used on it.
-- Never negative, and never counting the same credit on two bills.
DROP VIEW bill_outstanding;
CREATE VIEW bill_outstanding AS
  SELECT b.id AS bill_id, b.invoice_no, b.customer_id, b.bill_at, b.credit_due,
         COALESCE((SELECT SUM(a.amount) FROM receipt_allocations a WHERE a.bill_id = b.id), 0) AS allocated,
         COALESCE((SELECT SUM(sc.consumed_by_original_bill) FROM sales_return_credit sc WHERE sc.bill_id = b.id), 0)
           + COALESCE((SELECT SUM(a.effective) FROM sales_return_credit_application a WHERE a.bill_id = b.id), 0) AS credit_adjusted,
         b.credit_due
           - COALESCE((SELECT SUM(a.amount) FROM receipt_allocations a WHERE a.bill_id = b.id), 0)
           - COALESCE((SELECT SUM(sc.consumed_by_original_bill) FROM sales_return_credit sc WHERE sc.bill_id = b.id), 0)
           - COALESCE((SELECT SUM(a.effective) FROM sales_return_credit_application a WHERE a.bill_id = b.id), 0) AS outstanding
  FROM bills b WHERE b.status = 'posted' AND b.credit_due > 0;
CREATE VIEW customer_return_credit AS                       -- available store credit, kept apart from receipt money on account
  SELECT c.id AS customer_id, c.code, c.name,
         COALESCE((SELECT SUM(sc.available_credit) FROM sales_return_credit sc WHERE sc.customer_id = c.id), 0) AS available_credit,
         COALESCE((SELECT SUM(sc.applied_to_bills) FROM sales_return_credit sc WHERE sc.customer_id = c.id), 0) AS applied_to_bills
  FROM customers c;

-- A receipt allocation must also respect return credit already used on the bill, so a bill can never be settled twice.
DROP TRIGGER ra_within_bill;
CREATE TRIGGER ra_within_bill BEFORE INSERT ON receipt_allocations
WHEN NEW.amount > (SELECT credit_due FROM bills WHERE id = NEW.bill_id)
                 - (SELECT COALESCE(SUM(amount),0) FROM receipt_allocations WHERE bill_id = NEW.bill_id)
                 - (SELECT COALESCE(SUM(refund_amount),0) FROM sales_returns WHERE bill_id = NEW.bill_id AND refund_mode = 'credit_adjust' AND status = 'posted')
                 - (SELECT COALESCE(SUM(amount),0) FROM sales_return_allocations WHERE bill_id = NEW.bill_id)
BEGIN SELECT RAISE(ABORT,'Allocation exceeds what is still owed on the bill'); END;

-- ---- the ledger of return credit is immutable and checked ----
CREATE TRIGGER sra_same_customer BEFORE INSERT ON sales_return_allocations
WHEN (SELECT b.customer_id FROM bills b WHERE b.id = NEW.bill_id)
     IS NOT (SELECT r.customer_id FROM sales_returns r WHERE r.id = NEW.return_id)
BEGIN SELECT RAISE(ABORT,'Return credit and bill belong to different customers'); END;
CREATE TRIGGER sra_return_eligible BEFORE INSERT ON sales_return_allocations
WHEN NOT EXISTS (SELECT 1 FROM sales_returns r
                 WHERE r.id = NEW.return_id AND r.status = 'posted' AND r.refund_mode = 'credit_adjust')
BEGIN SELECT RAISE(ABORT,'Only a posted credit-adjust return can fund a bill'); END;
CREATE TRIGGER sra_bill_open_credit BEFORE INSERT ON sales_return_allocations
WHEN NOT EXISTS (SELECT 1 FROM bills b WHERE b.id = NEW.bill_id AND b.status = 'posted' AND b.credit_due > 0)
  OR EXISTS (SELECT 1 FROM bill_voids v WHERE v.bill_id = NEW.bill_id)
BEGIN SELECT RAISE(ABORT,'Only a posted, unvoided credit bill can use return credit'); END;
CREATE TRIGGER sra_not_original_bill BEFORE INSERT ON sales_return_allocations
WHEN NEW.bill_id = (SELECT bill_id FROM sales_returns WHERE id = NEW.return_id)
BEGIN SELECT RAISE(ABORT,'A return already reduced its own bill; its credit cannot be used on it again'); END;
CREATE TRIGGER sra_within_available BEFORE INSERT ON sales_return_allocations
WHEN NEW.amount > COALESCE((SELECT available_credit FROM sales_return_credit WHERE return_id = NEW.return_id), 0)
BEGIN SELECT RAISE(ABORT,'Return credit applied exceeds what the return left unused'); END;
CREATE TRIGGER sra_within_bill BEFORE INSERT ON sales_return_allocations
WHEN NEW.amount > (SELECT credit_due FROM bills WHERE id = NEW.bill_id)
                 - COALESCE((SELECT SUM(amount) FROM receipt_allocations WHERE bill_id = NEW.bill_id), 0)
                 - COALESCE((SELECT SUM(refund_amount) FROM sales_returns
                              WHERE bill_id = NEW.bill_id AND refund_mode = 'credit_adjust' AND status = 'posted'), 0)
                 - COALESCE((SELECT SUM(amount) FROM sales_return_allocations WHERE bill_id = NEW.bill_id), 0)
BEGIN SELECT RAISE(ABORT,'Return credit exceeds what the bill still owes'); END;
CREATE TRIGGER sra_no_replace BEFORE INSERT ON sales_return_allocations
WHEN EXISTS (SELECT 1 FROM sales_return_allocations WHERE id = NEW.id)
   OR EXISTS (SELECT 1 FROM sales_return_allocations WHERE return_id = NEW.return_id AND bill_id = NEW.bill_id)
BEGIN SELECT RAISE(ABORT,'Return credit applications are never replaced'); END;
CREATE TRIGGER sra_no_update BEFORE UPDATE ON sales_return_allocations BEGIN SELECT RAISE(ABORT,'Return credit applications are immutable'); END;
CREATE TRIGGER sra_no_delete BEFORE DELETE ON sales_return_allocations BEGIN SELECT RAISE(ABORT,'Return credit applications are immutable'); END;
