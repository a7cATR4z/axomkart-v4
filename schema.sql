-- AxomKart SQLite schema v1.0-CANDIDATE 6 (candidate 5 + allocations, batch quantity checks, repeat day-close, supplier credit days; extends the tested v0_2; FROZEN BASELINE — 2026-11-08)
-- Names kept from v0_2 (bills, bill_lines, items) so the existing triggers and their tests stay valid.
-- Conventions
--   money    = INTEGER paise (Rs 1 = 100)          qty = INTEGER thousandths (1.5 kg = 1500)
--   dates    = ISO text 'YYYY-MM-DD'; timestamps = 'YYYY-MM-DD HH:MM:SS' (local, IST)
--   rates    = INTEGER basis points (5% = 500)
--   Posted records are immutable. Corrections = returns / reversing journal entries.
--   Documents use open->posted (bills, returns, journal) or draft->posted (purchases);
--   posting runs the balance/total checks inside the database itself.
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- ---------- Settings / users ----------
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
INSERT INTO settings(key,value) VALUES
 ('shop_name','AxomKart'),('shop_gst_state_code','18'),('tax_mode_default','inclusive'),
 ('round_bills_to_rupee','Yes'),('round_noncash_too','Yes'),
 ('max_negative_milli','5000'),            -- negative stock allowed ONLY with manager override (0 = never)
 ('cash_variance_pin_threshold','5000'),  -- Rs 50
 ('require_pin_returns','Yes'),('require_pin_stock_adj','Yes'),
 ('period_locked_through',''),            -- blank = all open
 ('next_invoice_no','1001'),
 ('upi_id',''),('default_payment_mode','cash'),('loyalty_paise_per_point','10000'),('loyalty_point_value_paise','100'),
 ('shop_tagline',''),('shop_address',''),('shop_phone',''),('shop_email',''),('shop_gstin',''),('shop_fssai',''),
 ('alert_email',''),('whatsapp_country_code','91'),('currency','INR');

CREATE TABLE users (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL CHECK (role IN ('owner','manager','cashier','viewer')),
  pin_hash TEXT,                              -- never store the PIN in plain text
  active INTEGER NOT NULL DEFAULT 1
);

-- ---------- Master data ----------
CREATE TABLE suppliers (
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,         -- SUP001
  name TEXT NOT NULL, phone TEXT, gstin TEXT, address TEXT, state_code TEXT,
  opening_balance INTEGER NOT NULL DEFAULT 0,                 -- + = we owe them
  credit_days INTEGER NOT NULL DEFAULT 0 CHECK (credit_days >= 0),   -- candidate 6: bill is due bill_date + credit_days
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE customers (
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,         -- C001
  name TEXT NOT NULL, phone TEXT, gstin TEXT, address TEXT,
  opening_balance INTEGER NOT NULL DEFAULT 0,                 -- + = they owe us
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT, notes TEXT                                 -- workbook Customers: Created On, Notes
);
CREATE TABLE items (
  id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  category TEXT, brand TEXT, unit TEXT NOT NULL,              -- Bag, Bottle, Pack, kg ...
  allow_fraction INTEGER NOT NULL DEFAULT 0,                  -- 1 for loose/weight items
  cost_price INTEGER NOT NULL DEFAULT 0,                      -- master purchase price (workbook costing basis)
  sell_price INTEGER NOT NULL CHECK (sell_price >= 0),
  gst_rate_bp INTEGER NOT NULL DEFAULT 0, hsn TEXT,
  reorder_level_milli INTEGER NOT NULL DEFAULT 0,
  default_supplier_id INTEGER REFERENCES suppliers(id),
  track_expiry INTEGER NOT NULL DEFAULT 0,
  base_item_id INTEGER REFERENCES items(id),                  -- Product_Master col O: this SKU is a pack of that base SKU
  base_units_milli INTEGER,                                   -- col P: base units in 1 pack (x1000); stock is kept on the base item
  active INTEGER NOT NULL DEFAULT 1,
  CHECK ((base_item_id IS NULL) = (base_units_milli IS NULL)),
  CHECK (base_item_id IS NULL OR (base_units_milli > 0 AND base_item_id <> id))
);
CREATE TABLE item_barcodes (barcode TEXT PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id));
CREATE TABLE item_batches (                                    -- Expiry_Tracking
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id),
  batch_no TEXT NOT NULL, expiry_date TEXT, supplier_id INTEGER REFERENCES suppliers(id),
  UNIQUE (item_id, batch_no)
);

-- ---------- Chart of accounts ----------
CREATE TABLE accounts (
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('Asset','Liability','Equity','Income','Expense'))
);
INSERT INTO accounts(code,name,type) VALUES
 ('1000','Cash','Asset'),('1010','Bank/UPI','Asset'),('1100','Inventory','Asset'),
 ('1200','Customer Receivables','Asset'),('1201','Input CGST','Asset'),('1202','Input SGST','Asset'),('1203','Input IGST','Asset'),
 ('2000','Supplier Payables','Liability'),('2100','Output CGST','Liability'),('2101','Output SGST','Liability'),
 ('2102','Output IGST','Liability'),('2200','GST Payable (after set-off)','Liability'),
 ('3000','Owner Capital','Equity'),('3100','Retained Earnings','Equity'),('3200','Owner Drawings','Equity'),('9990','Opening Balance Suspense','Equity'),
 ('4000','Sales','Income'),('4100','Sales Returns','Income'),('4900','Bill Round-Off','Income'),
 ('5000','Purchases/COGS','Expense'),('5100','Rent','Expense'),('5200','Electricity','Expense'),
 ('5300','Salary/Wages','Expense'),('5400','Transport','Expense'),('5500','Other Expenses','Expense'),
 ('5600','Stock Adjustment / Shrinkage','Expense'),('5700','Purchase Price Variance','Expense'),('5800','Cash Over/Short','Expense');

-- ---------- Sales ----------
CREATE TABLE bills (
  id INTEGER PRIMARY KEY, invoice_no TEXT NOT NULL UNIQUE,
  device_bill_id TEXT UNIQUE,                                  -- mobile/offline idempotency key
  bill_at TEXT NOT NULL, customer_id INTEGER REFERENCES customers(id),
  cashier_id INTEGER NOT NULL REFERENCES users(id),
  tax_mode TEXT NOT NULL CHECK (tax_mode IN ('inclusive','exclusive')),
  taxable INTEGER NOT NULL, cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0,
  round_off INTEGER NOT NULL DEFAULT 0, net_total INTEGER NOT NULL, credit_due INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','posted')),
  CHECK (net_total = taxable + cgst + sgst + igst + round_off),
  CHECK (credit_due >= 0 AND (credit_due = 0 OR customer_id IS NOT NULL))   -- credit needs a customer
);
CREATE TABLE bill_lines (
  id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills(id), line_no INTEGER NOT NULL,
  item_id INTEGER NOT NULL REFERENCES items(id), barcode TEXT, product TEXT NOT NULL, hsn TEXT,
  batch_id INTEGER REFERENCES item_batches(id),
  qty_milli INTEGER NOT NULL CHECK (qty_milli > 0), unit_price INTEGER NOT NULL, discount INTEGER NOT NULL DEFAULT 0 CHECK (discount >= 0),   -- total discount on the line (manual + offer), paise
  offer_id INTEGER REFERENCES offers(id), offer_discount INTEGER NOT NULL DEFAULT 0 CHECK (offer_discount >= 0),   -- the offer part of discount
  taxable INTEGER NOT NULL, gst_rate_bp INTEGER NOT NULL,
  cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0,
  line_total INTEGER NOT NULL, unit_cost INTEGER NOT NULL, cogs INTEGER NOT NULL,   -- cost snapshot at sale
  UNIQUE (bill_id, line_no), CHECK (line_total = taxable + cgst + sgst + igst),
  CHECK (offer_discount = 0 OR (offer_id IS NOT NULL AND offer_discount = discount))   -- an offer REPLACES a smaller manual discount; no stacking (V3.5.27)
);
CREATE TABLE payments (
  id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills(id),
  mode TEXT NOT NULL CHECK (mode IN ('cash','upi','card','credit','other')),
  amount INTEGER NOT NULL CHECK (amount > 0), ref TEXT,
  tendered INTEGER,                                   -- cash handed over; change = tendered - amount (cash rows only)
  CHECK (tendered IS NULL OR (mode = 'cash' AND tendered >= amount))
);

CREATE TABLE sales_returns (
  id INTEGER PRIMARY KEY, return_no TEXT NOT NULL UNIQUE, return_at TEXT NOT NULL,
  bill_id INTEGER NOT NULL REFERENCES bills(id), customer_id INTEGER REFERENCES customers(id),
  refund_mode TEXT NOT NULL CHECK (refund_mode IN ('cash','upi','card','credit_adjust')),
  refund_amount INTEGER NOT NULL, taxable INTEGER NOT NULL,
  cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0, cogs INTEGER NOT NULL DEFAULT 0,
  reason TEXT, cashier_id INTEGER NOT NULL REFERENCES users(id), approved_by INTEGER REFERENCES users(id),
  loyalty_points_reversed INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','posted')),
  CHECK (refund_amount = taxable + cgst + sgst + igst)
);
CREATE TABLE sales_return_lines (
  id INTEGER PRIMARY KEY, return_id INTEGER NOT NULL REFERENCES sales_returns(id),
  bill_line_id INTEGER NOT NULL REFERENCES bill_lines(id), item_id INTEGER NOT NULL REFERENCES items(id),
  qty_milli INTEGER NOT NULL CHECK (qty_milli > 0), taxable INTEGER NOT NULL,
  cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0, cogs INTEGER NOT NULL DEFAULT 0
);

-- ---------- Purchases (staging folded in: status 'draft' = Purchase_Staging PENDING_REVIEW) ----------
CREATE TABLE purchases (
  id INTEGER PRIMARY KEY, supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
  bill_no TEXT NOT NULL, bill_date TEXT NOT NULL,
  supply_type TEXT NOT NULL CHECK (supply_type IN ('intra','inter')),   -- intra = CGST+SGST, inter = IGST
  payment_mode TEXT NOT NULL CHECK (payment_mode IN ('cash','upi','card','bank','credit')),
  taxable INTEGER NOT NULL DEFAULT 0, cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0,
  total INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','ocr')),
  source_file TEXT, match_confidence INTEGER, staging_json TEXT,          -- raw OCR extract
  reviewed_by INTEGER REFERENCES users(id), reviewed_at TEXT,
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted')),
  UNIQUE (supplier_id, bill_no),                                          -- duplicate-bill protection
  CHECK (total = taxable + cgst + sgst + igst)
);
CREATE TABLE purchase_lines (
  id INTEGER PRIMARY KEY, purchase_id INTEGER NOT NULL REFERENCES purchases(id),
  item_id INTEGER NOT NULL REFERENCES items(id), barcode TEXT, hsn TEXT,
  qty_milli INTEGER NOT NULL CHECK (qty_milli > 0), unit_cost INTEGER NOT NULL, gst_rate_bp INTEGER NOT NULL DEFAULT 0,
  taxable INTEGER NOT NULL, cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0,
  line_total INTEGER NOT NULL, batch_no TEXT, expiry_date TEXT,
  CHECK (line_total = taxable + cgst + sgst + igst)
);
CREATE TABLE purchase_returns (
  id INTEGER PRIMARY KEY, return_no TEXT NOT NULL UNIQUE, return_at TEXT NOT NULL,
  purchase_id INTEGER NOT NULL REFERENCES purchases(id), supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
  settlement_mode TEXT NOT NULL CHECK (settlement_mode IN ('cash','upi','bank','credit_adjust')),
  taxable INTEGER NOT NULL, cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0,
  total INTEGER NOT NULL, reason TEXT, cashier_id INTEGER NOT NULL REFERENCES users(id),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','posted')),
  CHECK (total = taxable + cgst + sgst + igst)
);
CREATE TABLE purchase_return_lines (
  id INTEGER PRIMARY KEY, return_id INTEGER NOT NULL REFERENCES purchase_returns(id),
  purchase_line_id INTEGER NOT NULL REFERENCES purchase_lines(id), item_id INTEGER NOT NULL REFERENCES items(id),
  qty_milli INTEGER NOT NULL CHECK (qty_milli > 0), taxable INTEGER NOT NULL,
  cgst INTEGER NOT NULL DEFAULT 0, sgst INTEGER NOT NULL DEFAULT 0, igst INTEGER NOT NULL DEFAULT 0
);

-- ---------- Money in / out ----------
CREATE TABLE customer_receipts (                                -- Customer_Payments (khata)
  id INTEGER PRIMARY KEY, receipt_no TEXT NOT NULL UNIQUE, received_at TEXT NOT NULL,
  customer_id INTEGER NOT NULL REFERENCES customers(id), amount INTEGER NOT NULL CHECK (amount > 0),
  mode TEXT NOT NULL CHECK (mode IN ('cash','upi','card','bank')), notes TEXT, cashier_id INTEGER NOT NULL REFERENCES users(id)
);
CREATE TABLE supplier_payments (
  id INTEGER PRIMARY KEY, payment_no TEXT NOT NULL UNIQUE, paid_at TEXT NOT NULL,
  supplier_id INTEGER NOT NULL REFERENCES suppliers(id), amount INTEGER NOT NULL CHECK (amount > 0),
  mode TEXT NOT NULL CHECK (mode IN ('cash','upi','card','bank')), notes TEXT, cashier_id INTEGER NOT NULL REFERENCES users(id)
);
CREATE TABLE expenses (
  id INTEGER PRIMARY KEY, expense_no TEXT NOT NULL UNIQUE, expense_date TEXT NOT NULL,
  account_id INTEGER NOT NULL REFERENCES accounts(id), description TEXT,
  amount INTEGER NOT NULL CHECK (amount > 0), mode TEXT NOT NULL CHECK (mode IN ('cash','upi','card','bank')), notes TEXT
);

-- ---------- Stock ledger (on-hand is ALWAYS derived) ----------
CREATE TABLE stock_movements (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id), batch_id INTEGER REFERENCES item_batches(id),
  moved_at TEXT NOT NULL, qty_change_milli INTEGER NOT NULL CHECK (qty_change_milli <> 0),
  value_change INTEGER NOT NULL DEFAULT 0,      -- paise, same direction as the quantity: + received at cost, - cost taken out (weighted average)
  reason TEXT NOT NULL CHECK (reason IN ('opening','purchase','purchase_return','sale','sale_return','adjustment','wastage')),
  ref_table TEXT, ref_id INTEGER, adjustment_reason TEXT,
  user_id INTEGER REFERENCES users(id), override_by INTEGER REFERENCES users(id),   -- manager override for negative stock
  CHECK ((qty_change_milli > 0 AND value_change >= 0) OR (qty_change_milli < 0 AND value_change <= 0))
);
CREATE INDEX idx_stock_item ON stock_movements(item_id);

CREATE TABLE loyalty_ledger (
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id), at TEXT NOT NULL,
  points INTEGER NOT NULL, reason TEXT NOT NULL CHECK (reason IN ('earned','redeemed','return_reversal','adjustment')),
  ref_table TEXT, ref_id INTEGER,
  approved_by INTEGER REFERENCES users(id),     -- required to redeem or adjust ("only if the cashier allows it")
  CHECK ((reason = 'earned' AND points > 0) OR (reason IN ('redeemed','return_reversal') AND points < 0) OR (reason = 'adjustment' AND points <> 0)),
  CHECK ((reason = 'earned' AND ref_table = 'bills' AND ref_id IS NOT NULL)
      OR (reason = 'return_reversal' AND ref_table = 'sales_returns' AND ref_id IS NOT NULL)
      OR reason IN ('redeemed','adjustment')),
  CHECK (reason NOT IN ('redeemed','adjustment') OR approved_by IS NOT NULL)
);
CREATE UNIQUE INDEX uq_loyalty_earned_per_bill ON loyalty_ledger(ref_id) WHERE reason = 'earned';

-- ---------- Double-entry ----------
CREATE TABLE journal_entries (
  id INTEGER PRIMARY KEY, journal_no TEXT NOT NULL UNIQUE, entry_date TEXT NOT NULL,
  source_type TEXT NOT NULL, source_ref TEXT, memo TEXT, posted_by INTEGER REFERENCES users(id),
  reverses_entry_id INTEGER REFERENCES journal_entries(id),
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted'))
);
-- one journal per source document (stops double posting); reversals are exempt
CREATE UNIQUE INDEX uq_journal_source ON journal_entries(source_type, source_ref) WHERE reverses_entry_id IS NULL;
CREATE TABLE journal_lines (
  id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL REFERENCES journal_entries(id),
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  debit INTEGER NOT NULL DEFAULT 0 CHECK (debit >= 0), credit INTEGER NOT NULL DEFAULT 0 CHECK (credit >= 0),
  party_type TEXT CHECK (party_type IN ('customer','supplier')), party_id INTEGER,
  CHECK ((debit = 0) <> (credit = 0))
);
CREATE INDEX idx_jl_entry ON journal_lines(entry_id);
CREATE INDEX idx_jl_acct  ON journal_lines(account_id);

-- ---------- Close / audit ----------
CREATE TABLE day_close (                                        -- candidate 6: a date can be closed again; each close is its own row
  id INTEGER PRIMARY KEY, business_date TEXT NOT NULL, close_no INTEGER NOT NULL DEFAULT 1 CHECK (close_no >= 1),
  opening_cash INTEGER NOT NULL, expected_cash INTEGER NOT NULL, counted_cash INTEGER NOT NULL,
  variance INTEGER NOT NULL, approved_by INTEGER REFERENCES users(id), closed_by INTEGER NOT NULL REFERENCES users(id), closed_at TEXT NOT NULL,
  UNIQUE (business_date, close_no)
);
CREATE TABLE fy_close (
  id INTEGER PRIMARY KEY, fy_label TEXT NOT NULL UNIQUE, close_date TEXT NOT NULL, net_sales INTEGER, cogs INTEGER,
  expenses INTEGER, net_profit INTEGER, journal_entry_id INTEGER REFERENCES journal_entries(id), closed_by INTEGER REFERENCES users(id), notes TEXT
);
CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL DEFAULT (datetime('now','+5 hours','30 minutes')),
  user_id INTEGER, action TEXT NOT NULL, reference TEXT, details TEXT, amount INTEGER
);

-- =====================================================================
-- V1.0-candidate ADDITIONS (not in v0_2): offers, voids, purchase orders, aliases,
-- dues follow-up, GST set-off/payments, idempotency, document numbers
-- =====================================================================

-- ---------- Offers (workbook sheet Offers) ----------
-- ITEM_PCT: value1 = basis points off one item.   BUY_X_GET_Y: value1 = buy, value2 = free (whole units).
-- BILL_PCT: value1 = basis points off the whole bill.   BILL_AMT: value1 = paise off the whole bill.
-- Rule (V3.5.27): per line the best offer wins; offers do not stack; an offer applies only if it beats the manual discount.
CREATE TABLE offers (
  id INTEGER PRIMARY KEY, offer_code TEXT NOT NULL UNIQUE,
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  type TEXT NOT NULL CHECK (type IN ('ITEM_PCT','BUY_X_GET_Y','BILL_PCT','BILL_AMT')),
  item_id INTEGER REFERENCES items(id),
  value1 INTEGER NOT NULL CHECK (value1 >= 0), value2 INTEGER NOT NULL DEFAULT 0 CHECK (value2 >= 0),
  min_bill INTEGER NOT NULL DEFAULT 0 CHECK (min_bill >= 0),
  start_date TEXT, end_date TEXT, note TEXT,
  CHECK (type NOT IN ('ITEM_PCT','BUY_X_GET_Y') OR item_id IS NOT NULL),
  CHECK (type NOT IN ('ITEM_PCT','BILL_PCT') OR value1 <= 10000),
  CHECK (type <> 'BUY_X_GET_Y' OR (value1 > 0 AND value2 > 0)),
  CHECK (start_date IS NULL OR end_date IS NULL OR start_date <= end_date)
);

-- ---------- Voids ----------
-- V3.5.27 voids a bill by posting a full sales return of its lines (VD-<invoice>-n) plus a Void_Log row.
-- V4 keeps that design: a void is a POSTED sales return that brings the bill's returned quantity to its sold quantity.
CREATE TABLE bill_voids (
  id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL UNIQUE REFERENCES bills(id),
  return_id INTEGER NOT NULL UNIQUE REFERENCES sales_returns(id),
  voided_at TEXT NOT NULL, voided_by INTEGER NOT NULL REFERENCES users(id), approved_by INTEGER REFERENCES users(id),
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  amount_reversed INTEGER NOT NULL CHECK (amount_reversed >= 0)
);

-- ---------- Purchase orders (Purchase_Orders + PO_Lines) ----------
CREATE TABLE purchase_orders (
  id INTEGER PRIMARY KEY, po_no TEXT NOT NULL UNIQUE, po_date TEXT NOT NULL,
  supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
  est_amount INTEGER NOT NULL DEFAULT 0 CHECK (est_amount >= 0),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','sent','received','cancelled')),
  sent_via_whatsapp INTEGER NOT NULL DEFAULT 0 CHECK (sent_via_whatsapp IN (0,1)),
  created_by INTEGER REFERENCES users(id)
);
CREATE TABLE purchase_order_lines (
  id INTEGER PRIMARY KEY, po_id INTEGER NOT NULL REFERENCES purchase_orders(id), line_no INTEGER NOT NULL,
  item_id INTEGER NOT NULL REFERENCES items(id),
  order_qty_milli INTEGER NOT NULL CHECK (order_qty_milli > 0),
  est_rate INTEGER NOT NULL DEFAULT 0 CHECK (est_rate >= 0), est_amount INTEGER NOT NULL DEFAULT 0 CHECK (est_amount >= 0),
  UNIQUE (po_id, line_no)
);

-- ---------- Supplier-bill product name -> item (Purchase_Aliases) ----------
CREATE TABLE purchase_aliases (
  id INTEGER PRIMARY KEY, alias_name TEXT NOT NULL CHECK (length(trim(alias_name)) > 0),   -- normalised bill product name
  item_id INTEGER NOT NULL REFERENCES items(id), supplier_id INTEGER REFERENCES suppliers(id), last_used TEXT,
  UNIQUE (alias_name, supplier_id)
);
CREATE UNIQUE INDEX uq_alias_no_supplier ON purchase_aliases(alias_name) WHERE supplier_id IS NULL;

-- ---------- Dues follow-up log (Dues_Followup_Log) ----------
CREATE TABLE dues_followups (
  id INTEGER PRIMARY KEY, followup_date TEXT NOT NULL, customer_id INTEGER NOT NULL REFERENCES customers(id),
  channel TEXT NOT NULL, outcome TEXT NOT NULL, promised_date TEXT,
  promised_amount INTEGER CHECK (promised_amount IS NULL OR promised_amount >= 0),
  recorded_by INTEGER REFERENCES users(id)
);

-- ---------- GST set-off and payment (month end) ----------
CREATE TABLE gst_setoffs (
  id INTEGER PRIMARY KEY, period_end TEXT NOT NULL UNIQUE,
  igst_credit_used INTEGER NOT NULL DEFAULT 0 CHECK (igst_credit_used >= 0),
  cgst_credit_used INTEGER NOT NULL DEFAULT 0 CHECK (cgst_credit_used >= 0),
  sgst_credit_used INTEGER NOT NULL DEFAULT 0 CHECK (sgst_credit_used >= 0),
  payable_igst INTEGER NOT NULL DEFAULT 0 CHECK (payable_igst >= 0),
  payable_cgst INTEGER NOT NULL DEFAULT 0 CHECK (payable_cgst >= 0),
  payable_sgst INTEGER NOT NULL DEFAULT 0 CHECK (payable_sgst >= 0),
  journal_entry_id INTEGER NOT NULL UNIQUE REFERENCES journal_entries(id),
  created_at TEXT, created_by INTEGER NOT NULL REFERENCES users(id)
);
CREATE TABLE gst_payments (
  id INTEGER PRIMARY KEY, payment_no TEXT NOT NULL UNIQUE, payment_date TEXT NOT NULL,
  amount INTEGER NOT NULL CHECK (amount > 0), mode TEXT NOT NULL CHECK (mode IN ('cash','upi','card','bank')),
  challan_reference TEXT, journal_entry_id INTEGER NOT NULL UNIQUE REFERENCES journal_entries(id),
  created_by INTEGER NOT NULL REFERENCES users(id)
);

-- ---------- Safe retries and document numbers ----------
CREATE TABLE idempotency_keys (
  id INTEGER PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, endpoint TEXT NOT NULL,
  request_hash TEXT NOT NULL, ref_table TEXT, ref_id INTEGER, created_at TEXT NOT NULL
);
CREATE TABLE document_sequences (
  document_type TEXT PRIMARY KEY, prefix TEXT NOT NULL DEFAULT '', next_number INTEGER NOT NULL CHECK (next_number > 0)
);

-- ---------- Candidate 6: receipt and payment allocation (which bill a payment settles) ----------
-- Totals in customer_balance / supplier_balance are unchanged. Allocations only say WHICH bills a receipt paid.
-- Receipt not fully allocated = money on account (customer_unallocated / supplier_unallocated).
CREATE TABLE receipt_allocations (
  id INTEGER PRIMARY KEY, receipt_id INTEGER NOT NULL REFERENCES customer_receipts(id), bill_id INTEGER NOT NULL REFERENCES bills(id),
  amount INTEGER NOT NULL CHECK (amount > 0), allocated_at TEXT NOT NULL, allocated_by INTEGER REFERENCES users(id),
  UNIQUE (receipt_id, bill_id)
);
CREATE TABLE supplier_payment_allocations (
  id INTEGER PRIMARY KEY, payment_id INTEGER NOT NULL REFERENCES supplier_payments(id), purchase_id INTEGER NOT NULL REFERENCES purchases(id),
  amount INTEGER NOT NULL CHECK (amount > 0), allocated_at TEXT NOT NULL, allocated_by INTEGER REFERENCES users(id),
  UNIQUE (payment_id, purchase_id)
);

-- =====================================================================
-- ENFORCED RULES
-- =====================================================================
-- audit log is append-only
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit_log BEGIN SELECT RAISE(ABORT,'audit_log is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT,'audit_log is append-only'); END;

-- stock ledger immutable
CREATE TRIGGER stock_no_update BEFORE UPDATE ON stock_movements BEGIN SELECT RAISE(ABORT,'Stock movements are immutable; post a reversing movement'); END;
CREATE TRIGGER stock_no_delete BEFORE DELETE ON stock_movements BEGIN SELECT RAISE(ABORT,'Stock movements are immutable; post a reversing movement'); END;
-- no negative stock, except manager override within max_negative_milli
CREATE TRIGGER stock_no_negative BEFORE INSERT ON stock_movements
WHEN NEW.qty_change_milli < 0 AND NEW.reason IN ('sale','wastage','adjustment','purchase_return') AND
     ( (SELECT COALESCE(SUM(qty_change_milli),0) FROM stock_movements WHERE item_id=NEW.item_id) + NEW.qty_change_milli < 0 )
 AND ( NEW.override_by IS NULL
    OR (SELECT COALESCE(SUM(qty_change_milli),0) FROM stock_movements WHERE item_id=NEW.item_id) + NEW.qty_change_milli
       < -CAST((SELECT value FROM settings WHERE key='max_negative_milli') AS INTEGER) )
BEGIN SELECT RAISE(ABORT,'Insufficient stock'); END;
-- fractional quantities only on items that allow them
CREATE TRIGGER stock_fraction_check BEFORE INSERT ON stock_movements
WHEN (NEW.qty_change_milli % 1000) <> 0 AND (SELECT allow_fraction FROM items WHERE id=NEW.item_id) = 0
BEGIN SELECT RAISE(ABORT,'Fractional quantity not allowed for this item'); END;

-- journal: draft -> posted once, must balance, then frozen
CREATE TRIGGER je_period_lock BEFORE INSERT ON journal_entries
WHEN COALESCE(NULLIF((SELECT value FROM settings WHERE key='period_locked_through'),''),'0000-00-00') >= NEW.entry_date
BEGIN SELECT RAISE(ABORT,'Period is locked'); END;
CREATE TRIGGER jl_only_draft BEFORE INSERT ON journal_lines
WHEN (SELECT status FROM journal_entries WHERE id=NEW.entry_id) <> 'draft'
BEGIN SELECT RAISE(ABORT,'Cannot add lines to a posted journal entry'); END;
CREATE TRIGGER jl_no_update BEFORE UPDATE ON journal_lines
WHEN (SELECT status FROM journal_entries WHERE id=OLD.entry_id) = 'posted'
BEGIN SELECT RAISE(ABORT,'Posted journal lines are immutable; post a reversal'); END;
CREATE TRIGGER jl_no_delete BEFORE DELETE ON journal_lines
WHEN (SELECT status FROM journal_entries WHERE id=OLD.entry_id) = 'posted'
BEGIN SELECT RAISE(ABORT,'Posted journal lines are immutable; post a reversal'); END;
CREATE TRIGGER je_no_delete BEFORE DELETE ON journal_entries WHEN OLD.status='posted'
BEGIN SELECT RAISE(ABORT,'Posted entries are immutable; post a reversal'); END;
CREATE TRIGGER je_guard_update BEFORE UPDATE ON journal_entries
WHEN NOT (OLD.status='draft' AND NEW.status='posted' AND NEW.id=OLD.id AND NEW.journal_no=OLD.journal_no
          AND NEW.entry_date=OLD.entry_date AND NEW.source_type=OLD.source_type
          AND IFNULL(NEW.source_ref,'')=IFNULL(OLD.source_ref,'') AND IFNULL(NEW.reverses_entry_id,0)=IFNULL(OLD.reverses_entry_id,0))
BEGIN SELECT RAISE(ABORT,'Posted entries are immutable; only draft->posted is allowed'); END;
CREATE TRIGGER je_post_check BEFORE UPDATE ON journal_entries
WHEN OLD.status='draft' AND NEW.status='posted' AND
     ( (SELECT COUNT(*) FROM journal_lines WHERE entry_id=NEW.id) < 2
    OR (SELECT COALESCE(SUM(debit),0)-COALESCE(SUM(credit),0) FROM journal_lines WHERE entry_id=NEW.id) <> 0 )
BEGIN SELECT RAISE(ABORT,'Journal entry must have 2+ lines and balance (debit = credit)'); END;

-- bills: open -> posted once; header must equal lines and payments
CREATE TRIGGER bill_lines_only_open BEFORE INSERT ON bill_lines
WHEN (SELECT status FROM bills WHERE id=NEW.bill_id) <> 'open' BEGIN SELECT RAISE(ABORT,'Bill is posted'); END;
CREATE TRIGGER payments_only_open BEFORE INSERT ON payments
WHEN (SELECT status FROM bills WHERE id=NEW.bill_id) <> 'open' BEGIN SELECT RAISE(ABORT,'Bill is posted'); END;
CREATE TRIGGER bill_lines_no_update BEFORE UPDATE ON bill_lines BEGIN SELECT RAISE(ABORT,'Bill lines are immutable'); END;
CREATE TRIGGER bill_lines_no_delete BEFORE DELETE ON bill_lines
WHEN (SELECT status FROM bills WHERE id=OLD.bill_id)='posted' BEGIN SELECT RAISE(ABORT,'Bill lines are immutable'); END;
CREATE TRIGGER payments_no_update BEFORE UPDATE ON payments BEGIN SELECT RAISE(ABORT,'Payments are immutable'); END;
CREATE TRIGGER payments_no_delete BEFORE DELETE ON payments
WHEN (SELECT status FROM bills WHERE id=OLD.bill_id)='posted' BEGIN SELECT RAISE(ABORT,'Payments are immutable'); END;
CREATE TRIGGER bills_no_delete BEFORE DELETE ON bills WHEN OLD.status='posted'
BEGIN SELECT RAISE(ABORT,'Bills cannot be deleted; use a sales return'); END;
CREATE TRIGGER bills_guard_update BEFORE UPDATE ON bills
WHEN NOT (OLD.status='open' AND NEW.status='posted' AND NEW.id=OLD.id AND NEW.invoice_no=OLD.invoice_no AND NEW.bill_at=OLD.bill_at
          AND NEW.taxable=OLD.taxable AND NEW.cgst=OLD.cgst AND NEW.sgst=OLD.sgst AND NEW.igst=OLD.igst
          AND NEW.round_off=OLD.round_off AND NEW.net_total=OLD.net_total AND NEW.credit_due=OLD.credit_due
          AND IFNULL(NEW.customer_id,0)=IFNULL(OLD.customer_id,0))
BEGIN SELECT RAISE(ABORT,'Posted bills are immutable; only open->posted is allowed'); END;
CREATE TRIGGER bills_post_check BEFORE UPDATE ON bills
WHEN OLD.status='open' AND NEW.status='posted' AND
     ( (SELECT COUNT(*) FROM bill_lines WHERE bill_id=NEW.id) = 0
    OR (SELECT COALESCE(SUM(taxable),0) FROM bill_lines WHERE bill_id=NEW.id) <> NEW.taxable
    OR (SELECT COALESCE(SUM(cgst),0)    FROM bill_lines WHERE bill_id=NEW.id) <> NEW.cgst
    OR (SELECT COALESCE(SUM(sgst),0)    FROM bill_lines WHERE bill_id=NEW.id) <> NEW.sgst
    OR (SELECT COALESCE(SUM(igst),0)    FROM bill_lines WHERE bill_id=NEW.id) <> NEW.igst
    OR (SELECT COALESCE(SUM(amount),0)  FROM payments   WHERE bill_id=NEW.id) <> NEW.net_total
    OR (SELECT COALESCE(SUM(amount),0)  FROM payments   WHERE bill_id=NEW.id AND mode='credit') <> NEW.credit_due )
BEGIN SELECT RAISE(ABORT,'Bill header must equal its lines and payments'); END;

-- sales returns: cannot return more than was sold; header must equal lines
CREATE TRIGGER srl_over_return BEFORE INSERT ON sales_return_lines
WHEN (SELECT COALESCE(SUM(qty_milli),0) FROM sales_return_lines WHERE bill_line_id=NEW.bill_line_id) + NEW.qty_milli
     > (SELECT qty_milli FROM bill_lines WHERE id=NEW.bill_line_id)
BEGIN SELECT RAISE(ABORT,'Return quantity exceeds quantity sold'); END;
CREATE TRIGGER srl_only_open BEFORE INSERT ON sales_return_lines
WHEN (SELECT status FROM sales_returns WHERE id=NEW.return_id) <> 'open' BEGIN SELECT RAISE(ABORT,'Return is posted'); END;
CREATE TRIGGER srl_no_update BEFORE UPDATE ON sales_return_lines BEGIN SELECT RAISE(ABORT,'Return lines are immutable'); END;
CREATE TRIGGER sr_no_delete BEFORE DELETE ON sales_returns WHEN OLD.status='posted' BEGIN SELECT RAISE(ABORT,'Returns cannot be deleted'); END;
CREATE TRIGGER sr_post_check BEFORE UPDATE ON sales_returns
WHEN OLD.status='posted' OR
     (NEW.status='posted' AND
       ( (SELECT COUNT(*) FROM sales_return_lines WHERE return_id=NEW.id) = 0
      OR (SELECT COALESCE(SUM(taxable+cgst+sgst+igst),0) FROM sales_return_lines WHERE return_id=NEW.id) <> NEW.refund_amount ))
BEGIN SELECT RAISE(ABORT,'Return is posted/immutable or header does not equal its lines'); END;

-- purchases: editable only while draft; posting checks totals
CREATE TRIGGER pl_only_draft_ins BEFORE INSERT ON purchase_lines
WHEN (SELECT status FROM purchases WHERE id=NEW.purchase_id) <> 'draft' BEGIN SELECT RAISE(ABORT,'Purchase is posted'); END;
CREATE TRIGGER pl_only_draft_upd BEFORE UPDATE ON purchase_lines
WHEN (SELECT status FROM purchases WHERE id=OLD.purchase_id) <> 'draft' BEGIN SELECT RAISE(ABORT,'Purchase is posted'); END;
CREATE TRIGGER pl_only_draft_del BEFORE DELETE ON purchase_lines
WHEN (SELECT status FROM purchases WHERE id=OLD.purchase_id) <> 'draft' BEGIN SELECT RAISE(ABORT,'Purchase is posted'); END;
CREATE TRIGGER p_no_delete BEFORE DELETE ON purchases WHEN OLD.status='posted' BEGIN SELECT RAISE(ABORT,'Posted purchases cannot be deleted; use a purchase return'); END;
CREATE TRIGGER p_no_edit_posted BEFORE UPDATE ON purchases WHEN OLD.status='posted' BEGIN SELECT RAISE(ABORT,'Posted purchases are immutable'); END;
CREATE TRIGGER p_post_check BEFORE UPDATE ON purchases
WHEN OLD.status='draft' AND NEW.status='posted' AND
     ( (SELECT COUNT(*) FROM purchase_lines WHERE purchase_id=NEW.id) = 0
    OR (SELECT COALESCE(SUM(taxable),0)    FROM purchase_lines WHERE purchase_id=NEW.id) <> NEW.taxable
    OR (SELECT COALESCE(SUM(line_total),0) FROM purchase_lines WHERE purchase_id=NEW.id) <> NEW.total
    OR NEW.reviewed_by IS NULL )
BEGIN SELECT RAISE(ABORT,'Purchase totals must equal its lines and it must be reviewed'); END;

-- other ledgers: no delete/edit after entry
CREATE TRIGGER cr_no_update BEFORE UPDATE ON customer_receipts BEGIN SELECT RAISE(ABORT,'Receipts are immutable'); END;
CREATE TRIGGER cr_no_delete BEFORE DELETE ON customer_receipts BEGIN SELECT RAISE(ABORT,'Receipts are immutable'); END;
CREATE TRIGGER sp_no_update BEFORE UPDATE ON supplier_payments BEGIN SELECT RAISE(ABORT,'Payments are immutable'); END;
CREATE TRIGGER sp_no_delete BEFORE DELETE ON supplier_payments BEGIN SELECT RAISE(ABORT,'Payments are immutable'); END;
CREATE TRIGGER ex_no_update BEFORE UPDATE ON expenses BEGIN SELECT RAISE(ABORT,'Expenses are immutable'); END;
CREATE TRIGGER ex_no_delete BEFORE DELETE ON expenses BEGIN SELECT RAISE(ABORT,'Expenses are immutable'); END;

-- ---- V1.0-candidate: voids must be a posted full return of the bill, and are immutable ----
CREATE TRIGGER bv_check BEFORE INSERT ON bill_voids
WHEN (SELECT bill_id FROM sales_returns WHERE id=NEW.return_id) IS NOT NEW.bill_id
  OR (SELECT status FROM sales_returns WHERE id=NEW.return_id) IS NOT 'posted'
  OR NEW.amount_reversed <> (SELECT refund_amount FROM sales_returns WHERE id=NEW.return_id)
  OR (SELECT COALESCE(SUM(l.qty_milli),0) FROM sales_return_lines l JOIN sales_returns r ON r.id=l.return_id
       WHERE r.bill_id=NEW.bill_id AND r.status='posted')
     <> (SELECT COALESCE(SUM(qty_milli),0) FROM bill_lines WHERE bill_id=NEW.bill_id)
BEGIN SELECT RAISE(ABORT,'A void must be a posted return that brings the bill fully back'); END;
CREATE TRIGGER bv_no_update BEFORE UPDATE ON bill_voids BEGIN SELECT RAISE(ABORT,'Voids are immutable'); END;
CREATE TRIGGER bv_no_delete BEFORE DELETE ON bill_voids BEGIN SELECT RAISE(ABORT,'Voids are immutable'); END;
CREATE TRIGGER df_no_update BEFORE UPDATE ON dues_followups BEGIN SELECT RAISE(ABORT,'Follow-up log is append-only'); END;
CREATE TRIGGER df_no_delete BEFORE DELETE ON dues_followups BEGIN SELECT RAISE(ABORT,'Follow-up log is append-only'); END;

-- ---- pack items: a pack points at ONE base item (V3.5.27 Product_Master cols O and P); no chains of packs ----
CREATE TRIGGER items_base_ins BEFORE INSERT ON items
WHEN NEW.base_item_id IS NOT NULL AND (SELECT base_item_id FROM items WHERE id=NEW.base_item_id) IS NOT NULL
BEGIN SELECT RAISE(ABORT,'Base SKU cannot itself be a pack'); END;
CREATE TRIGGER items_base_upd BEFORE UPDATE OF base_item_id ON items
WHEN NEW.base_item_id IS NOT NULL
 AND ( (SELECT base_item_id FROM items WHERE id=NEW.base_item_id) IS NOT NULL
    OR EXISTS (SELECT 1 FROM items WHERE base_item_id=NEW.id) )
BEGIN SELECT RAISE(ABORT,'Base SKU cannot itself be a pack'); END;

-- ---- loyalty: earned only on a posted bill of that same customer, on the part not left on credit, capped by the rate; reversals capped by what the bill earned ----
CREATE TRIGGER ll_earned_check BEFORE INSERT ON loyalty_ledger
WHEN NEW.reason = 'earned'
 AND ( (SELECT status FROM bills WHERE id=NEW.ref_id) IS NOT 'posted'
    OR (SELECT customer_id FROM bills WHERE id=NEW.ref_id) IS NOT NEW.customer_id
    OR NEW.points > (SELECT net_total - credit_due FROM bills WHERE id=NEW.ref_id)
                    / (SELECT CAST(value AS INTEGER) FROM settings WHERE key='loyalty_paise_per_point') )
BEGIN SELECT RAISE(ABORT,'Points are earned once, on a posted bill of this customer, at the set rate'); END;
CREATE TRIGGER ll_reversal_check BEFORE INSERT ON loyalty_ledger
WHEN NEW.reason = 'return_reversal'
 AND ( (SELECT customer_id FROM bills WHERE id=(SELECT bill_id FROM sales_returns WHERE id=NEW.ref_id)) IS NOT NEW.customer_id
    OR COALESCE((SELECT SUM(-l.points) FROM loyalty_ledger l JOIN sales_returns r ON r.id=l.ref_id
                  WHERE l.reason='return_reversal' AND l.ref_table='sales_returns'
                    AND r.bill_id=(SELECT bill_id FROM sales_returns WHERE id=NEW.ref_id)),0) + (-NEW.points)
       > COALESCE((SELECT SUM(points) FROM loyalty_ledger WHERE reason='earned' AND ref_table='bills'
                    AND ref_id=(SELECT bill_id FROM sales_returns WHERE id=NEW.ref_id)),0) )
BEGIN SELECT RAISE(ABORT,'Cannot reverse more points than the bill earned'); END;
CREATE TRIGGER ll_no_overdraw BEFORE INSERT ON loyalty_ledger
WHEN NEW.reason IN ('redeemed','adjustment') AND NEW.points < 0
 AND (SELECT COALESCE(SUM(points),0) FROM loyalty_ledger WHERE customer_id=NEW.customer_id) + NEW.points < 0
BEGIN SELECT RAISE(ABORT,'Not enough loyalty points'); END;
CREATE TRIGGER ll_no_update BEFORE UPDATE ON loyalty_ledger BEGIN SELECT RAISE(ABORT,'Loyalty ledger is append-only'); END;
CREATE TRIGGER ll_no_delete BEFORE DELETE ON loyalty_ledger BEGIN SELECT RAISE(ABORT,'Loyalty ledger is append-only'); END;

-- =====================================================================
-- VIEWS (reports are derived, never typed)
-- =====================================================================
CREATE VIEW stock_on_hand AS
  SELECT i.id AS item_id, i.sku, i.name, COALESCE(SUM(m.qty_change_milli),0) AS qty_milli,
         i.reorder_level_milli, i.cost_price,
         COALESCE(SUM(m.qty_change_milli),0) * i.cost_price / 1000 AS stock_value_at_cost
  FROM items i LEFT JOIN stock_movements m ON m.item_id = i.id GROUP BY i.id;

CREATE VIEW trial_balance AS
  SELECT a.code, a.name, a.type, COALESCE(SUM(l.debit),0) AS debit, COALESCE(SUM(l.credit),0) AS credit,
         COALESCE(SUM(l.debit),0) - COALESCE(SUM(l.credit),0) AS net
  FROM accounts a
  LEFT JOIN journal_lines l ON l.account_id = a.id
  LEFT JOIN journal_entries e ON e.id = l.entry_id AND e.status = 'posted'
  WHERE l.id IS NULL OR e.id IS NOT NULL GROUP BY a.id;

CREATE VIEW unbalanced_entries AS     -- integrity check: must return 0 rows
  SELECT entry_id, SUM(debit) - SUM(credit) AS diff FROM journal_lines GROUP BY entry_id HAVING SUM(debit) <> SUM(credit);

CREATE VIEW customer_balance AS       -- NOTE: differs from workbook Customer_Ledger; see audit finding F3
  SELECT c.id AS customer_id, c.code, c.name,
    c.opening_balance
    + COALESCE((SELECT SUM(credit_due) FROM bills WHERE customer_id=c.id AND status='posted'),0)
    - COALESCE((SELECT SUM(amount) FROM customer_receipts WHERE customer_id=c.id),0)
    - COALESCE((SELECT SUM(refund_amount) FROM sales_returns WHERE customer_id=c.id AND refund_mode='credit_adjust' AND status='posted'),0)
    AS balance
  FROM customers c;

CREATE VIEW supplier_balance AS
  SELECT s.id AS supplier_id, s.code, s.name,
    s.opening_balance
    + COALESCE((SELECT SUM(total) FROM purchases WHERE supplier_id=s.id AND payment_mode='credit' AND status='posted'),0)
    - COALESCE((SELECT SUM(amount) FROM supplier_payments WHERE supplier_id=s.id),0)
    - COALESCE((SELECT SUM(total) FROM purchase_returns WHERE supplier_id=s.id AND settlement_mode='credit_adjust' AND status='posted'),0)
    AS balance
  FROM suppliers s;

-- ONE final figure per bill: net_total (after discounts and offers) must equal what was paid (trigger bills_post_check).
-- Change is only the cash the customer handed over beyond the cash share of that net total.
CREATE VIEW bill_payment_summary AS
  SELECT b.id AS bill_id, b.invoice_no, b.net_total,
         COALESCE((SELECT SUM(amount) FROM payments WHERE bill_id=b.id),0) AS paid_total,
         (SELECT SUM(tendered) FROM payments WHERE bill_id=b.id) AS cash_tendered,
         COALESCE((SELECT SUM(tendered-amount) FROM payments WHERE bill_id=b.id AND tendered IS NOT NULL),0) AS change_due,
         COALESCE((SELECT SUM(discount) FROM bill_lines WHERE bill_id=b.id),0) AS savings
  FROM bills b;

CREATE VIEW voided_bills AS
  SELECT v.bill_id, b.invoice_no, v.voided_at, v.reason, v.amount_reversed FROM bill_voids v JOIN bills b ON b.id=v.bill_id;

-- Stock quantity and value from the movements. Average cost = value / quantity (weighted average, as the Sheets till).
-- Sales, returns and adjustments take value out at value * qty_out / qty_on_hand, so inventory value always equals this view.
CREATE VIEW stock_valuation AS
  SELECT item_id, SUM(qty_change_milli) AS qty_milli, SUM(value_change) AS value_paise,
         CASE WHEN SUM(qty_change_milli) > 0 AND SUM(value_change) >= 0
              THEN (2 * SUM(value_change) * 1000 + SUM(qty_change_milli)) / (2 * SUM(qty_change_milli)) END AS avg_cost_paise_per_unit
  FROM stock_movements GROUP BY item_id;

-- Safety check for every stock-affecting transaction: the Inventory ledger (account 1100) must equal the stock value.
-- difference must be 0. The tills show a warning (never block the counter); V4 can alert the same way.
CREATE VIEW inventory_reconciliation AS
  SELECT ledger_paise, stock_paise, ledger_paise - stock_paise AS difference FROM (
    SELECT COALESCE((SELECT SUM(l.debit - l.credit) FROM journal_lines l
                       JOIN journal_entries e ON e.id = l.entry_id JOIN accounts a ON a.id = l.account_id
                      WHERE e.status = 'posted' AND a.code = '1100'), 0) AS ledger_paise,
           COALESCE((SELECT SUM(value_change) FROM stock_movements), 0) AS stock_paise);

-- =====================================================================
-- CANDIDATE 6 ADDITIONS (triggers and views)
-- =====================================================================
-- ---- daily close: a repeat close of the same date needs a manager or owner approval; closes are numbered 1, 2, 3 ... and immutable ----
CREATE TRIGGER dc_sequence BEFORE INSERT ON day_close
WHEN NEW.close_no <> COALESCE((SELECT MAX(close_no) FROM day_close WHERE business_date = NEW.business_date), 0) + 1
BEGIN SELECT RAISE(ABORT,'Close number must be the next one for this date'); END;
CREATE TRIGGER dc_repeat_needs_approval BEFORE INSERT ON day_close
WHEN NEW.close_no > 1 AND (NEW.approved_by IS NULL OR (SELECT role FROM users WHERE id = NEW.approved_by) NOT IN ('owner','manager'))
BEGIN SELECT RAISE(ABORT,'Closing a day again needs a manager or owner approval'); END;
CREATE TRIGGER dc_no_update BEFORE UPDATE ON day_close BEGIN SELECT RAISE(ABORT,'Day close rows are immutable; close again with approval'); END;
CREATE TRIGGER dc_no_delete BEFORE DELETE ON day_close BEGIN SELECT RAISE(ABORT,'Day close rows are immutable; close again with approval'); END;

-- ---- batches: a movement that names a batch must use that batch's item, and a batch can never go below zero ----
CREATE TRIGGER stock_batch_item_match BEFORE INSERT ON stock_movements
WHEN NEW.batch_id IS NOT NULL AND (SELECT item_id FROM item_batches WHERE id = NEW.batch_id) IS NOT NEW.item_id
BEGIN SELECT RAISE(ABORT,'Batch belongs to a different item'); END;
CREATE TRIGGER stock_batch_no_negative BEFORE INSERT ON stock_movements
WHEN NEW.batch_id IS NOT NULL AND NEW.qty_change_milli < 0
 AND (SELECT COALESCE(SUM(qty_change_milli),0) FROM stock_movements WHERE batch_id = NEW.batch_id) + NEW.qty_change_milli < 0
BEGIN SELECT RAISE(ABORT,'Batch quantity cannot go below zero'); END;

-- ---- customer receipt allocation ----
CREATE TRIGGER ra_same_customer BEFORE INSERT ON receipt_allocations
WHEN (SELECT customer_id FROM bills WHERE id = NEW.bill_id) IS NOT (SELECT customer_id FROM customer_receipts WHERE id = NEW.receipt_id)
BEGIN SELECT RAISE(ABORT,'Receipt and bill belong to different customers'); END;
CREATE TRIGGER ra_bill_posted BEFORE INSERT ON receipt_allocations
WHEN (SELECT status FROM bills WHERE id = NEW.bill_id) <> 'posted'
BEGIN SELECT RAISE(ABORT,'Only a posted bill can be settled'); END;
CREATE TRIGGER ra_within_receipt BEFORE INSERT ON receipt_allocations
WHEN (SELECT COALESCE(SUM(amount),0) FROM receipt_allocations WHERE receipt_id = NEW.receipt_id) + NEW.amount
     > (SELECT amount FROM customer_receipts WHERE id = NEW.receipt_id)
BEGIN SELECT RAISE(ABORT,'Allocations exceed the receipt amount'); END;
CREATE TRIGGER ra_within_bill BEFORE INSERT ON receipt_allocations
WHEN NEW.amount > (SELECT credit_due FROM bills WHERE id = NEW.bill_id)
                 - (SELECT COALESCE(SUM(amount),0) FROM receipt_allocations WHERE bill_id = NEW.bill_id)
                 - (SELECT COALESCE(SUM(refund_amount),0) FROM sales_returns WHERE bill_id = NEW.bill_id AND refund_mode = 'credit_adjust' AND status = 'posted')
BEGIN SELECT RAISE(ABORT,'Allocation exceeds what is still owed on the bill'); END;
CREATE TRIGGER ra_no_update BEFORE UPDATE ON receipt_allocations BEGIN SELECT RAISE(ABORT,'Allocations are immutable'); END;
CREATE TRIGGER ra_no_delete BEFORE DELETE ON receipt_allocations BEGIN SELECT RAISE(ABORT,'Allocations are immutable'); END;

-- ---- supplier payment allocation ----
CREATE TRIGGER spa_same_supplier BEFORE INSERT ON supplier_payment_allocations
WHEN (SELECT supplier_id FROM purchases WHERE id = NEW.purchase_id) IS NOT (SELECT supplier_id FROM supplier_payments WHERE id = NEW.payment_id)
BEGIN SELECT RAISE(ABORT,'Payment and purchase belong to different suppliers'); END;
CREATE TRIGGER spa_purchase_ok BEFORE INSERT ON supplier_payment_allocations
WHEN (SELECT status FROM purchases WHERE id = NEW.purchase_id) <> 'posted' OR (SELECT payment_mode FROM purchases WHERE id = NEW.purchase_id) <> 'credit'
BEGIN SELECT RAISE(ABORT,'Only a posted credit purchase can be settled'); END;
CREATE TRIGGER spa_within_payment BEFORE INSERT ON supplier_payment_allocations
WHEN (SELECT COALESCE(SUM(amount),0) FROM supplier_payment_allocations WHERE payment_id = NEW.payment_id) + NEW.amount
     > (SELECT amount FROM supplier_payments WHERE id = NEW.payment_id)
BEGIN SELECT RAISE(ABORT,'Allocations exceed the payment amount'); END;
CREATE TRIGGER spa_within_purchase BEFORE INSERT ON supplier_payment_allocations
WHEN NEW.amount > (SELECT total FROM purchases WHERE id = NEW.purchase_id)
                 - (SELECT COALESCE(SUM(amount),0) FROM supplier_payment_allocations WHERE purchase_id = NEW.purchase_id)
                 - (SELECT COALESCE(SUM(total),0) FROM purchase_returns WHERE purchase_id = NEW.purchase_id AND settlement_mode = 'credit_adjust' AND status = 'posted')
BEGIN SELECT RAISE(ABORT,'Allocation exceeds what is still owed on the purchase'); END;
CREATE TRIGGER spa_no_update BEFORE UPDATE ON supplier_payment_allocations BEGIN SELECT RAISE(ABORT,'Allocations are immutable'); END;
CREATE TRIGGER spa_no_delete BEFORE DELETE ON supplier_payment_allocations BEGIN SELECT RAISE(ABORT,'Allocations are immutable'); END;

-- ---- views ----
CREATE VIEW batch_stock AS
  SELECT b.id AS batch_id, b.item_id, b.batch_no, b.expiry_date,
         COALESCE((SELECT SUM(qty_change_milli) FROM stock_movements WHERE batch_id = b.id), 0) AS qty_milli
  FROM item_batches b;
CREATE VIEW expired_batches AS          -- stock still on hand past its expiry date (the app blocks selling these)
  SELECT * FROM batch_stock
  WHERE qty_milli > 0 AND expiry_date IS NOT NULL AND expiry_date < date('now','+5 hours','30 minutes');

CREATE VIEW bill_outstanding AS         -- credit bills not yet fully settled (opening balances are not bills and are not listed)
  SELECT b.id AS bill_id, b.invoice_no, b.customer_id, b.bill_at, b.credit_due,
         COALESCE((SELECT SUM(amount) FROM receipt_allocations WHERE bill_id = b.id), 0) AS allocated,
         COALESCE((SELECT SUM(refund_amount) FROM sales_returns WHERE bill_id = b.id AND refund_mode = 'credit_adjust' AND status = 'posted'), 0) AS credit_adjusted,
         b.credit_due
           - COALESCE((SELECT SUM(amount) FROM receipt_allocations WHERE bill_id = b.id), 0)
           - COALESCE((SELECT SUM(refund_amount) FROM sales_returns WHERE bill_id = b.id AND refund_mode = 'credit_adjust' AND status = 'posted'), 0) AS outstanding
  FROM bills b WHERE b.status = 'posted' AND b.credit_due > 0;
CREATE VIEW customer_unallocated AS     -- receipts not yet matched to bills (money on account)
  SELECT r.customer_id, SUM(r.amount) AS receipts_total,
         COALESCE(SUM((SELECT SUM(amount) FROM receipt_allocations WHERE receipt_id = r.id)), 0) AS allocated_total,
         SUM(r.amount) - COALESCE(SUM((SELECT SUM(amount) FROM receipt_allocations WHERE receipt_id = r.id)), 0) AS on_account
  FROM customer_receipts r GROUP BY r.customer_id;

CREATE VIEW purchase_outstanding AS     -- credit purchases with due date and days overdue (today = IST)
  SELECT p.id AS purchase_id, p.supplier_id, p.bill_no, p.bill_date, s.credit_days,
         date(p.bill_date, '+' || s.credit_days || ' days') AS due_date,
         p.total,
         COALESCE((SELECT SUM(amount) FROM supplier_payment_allocations WHERE purchase_id = p.id), 0) AS allocated,
         COALESCE((SELECT SUM(total) FROM purchase_returns WHERE purchase_id = p.id AND settlement_mode = 'credit_adjust' AND status = 'posted'), 0) AS credit_adjusted,
         p.total
           - COALESCE((SELECT SUM(amount) FROM supplier_payment_allocations WHERE purchase_id = p.id), 0)
           - COALESCE((SELECT SUM(total) FROM purchase_returns WHERE purchase_id = p.id AND settlement_mode = 'credit_adjust' AND status = 'posted'), 0) AS outstanding,
         MAX(0, CAST(julianday(date('now','+5 hours','30 minutes')) - julianday(date(p.bill_date, '+' || s.credit_days || ' days')) AS INTEGER)) AS days_overdue
  FROM purchases p JOIN suppliers s ON s.id = p.supplier_id
  WHERE p.status = 'posted' AND p.payment_mode = 'credit';
CREATE VIEW supplier_unallocated AS
  SELECT p.supplier_id, SUM(p.amount) AS payments_total,
         COALESCE(SUM((SELECT SUM(amount) FROM supplier_payment_allocations WHERE payment_id = p.id)), 0) AS allocated_total,
         SUM(p.amount) - COALESCE(SUM((SELECT SUM(amount) FROM supplier_payment_allocations WHERE payment_id = p.id)), 0) AS on_account
  FROM supplier_payments p GROUP BY p.supplier_id;

-- ============================================================
-- Revision 0002_gst_supply: domestic IGST, sale-time GST snapshot and 0% classification (GST Design Rev 3).
-- Additive only. The 0001 text above is unchanged (kept byte for byte as schema_0001_frozen.sql).
-- ============================================================
ALTER TABLE customers ADD COLUMN delivery_address TEXT;
ALTER TABLE customers ADD COLUMN delivery_state_code TEXT;
-- taxable = rate above 0; the other classes = rate 0. NULL on a 0% item = unresolved until a person classifies it.
ALTER TABLE items ADD COLUMN tax_class TEXT CHECK (tax_class IS NULL OR tax_class IN ('taxable','nil_rated','exempt','non_gst'));
UPDATE items SET tax_class = 'taxable' WHERE gst_rate_bp > 0;
-- Saved on bills that carry a GST snapshot; all NULL on legacy lines (never backfilled).
ALTER TABLE bill_lines ADD COLUMN tax_class TEXT CHECK (tax_class IS NULL OR tax_class IN ('taxable','nil_rated','exempt','non_gst'));
ALTER TABLE bill_lines ADD COLUMN uqc_code TEXT;
ALTER TABLE bill_lines ADD COLUMN unit_label TEXT;

CREATE TABLE bill_gst (                                       -- one row per bill billed under the GST rules; never edited
  bill_id INTEGER PRIMARY KEY REFERENCES bills(id),
  rules_version INTEGER NOT NULL,
  supply_route TEXT NOT NULL CHECK (supply_route IN ('pickup','delivery')),
  supply_type TEXT NOT NULL CHECK (supply_type IN ('intra','inter')),
  pos_state_code TEXT NOT NULL CHECK (length(pos_state_code) = 2),
  shop_state_code TEXT NOT NULL CHECK (length(shop_state_code) = 2),
  shop_gstin TEXT NOT NULL CHECK (length(shop_gstin) = 15),
  recipient_type TEXT NOT NULL CHECK (recipient_type IN ('registered','unregistered')),
  recipient_name TEXT, recipient_address TEXT, recipient_gstin TEXT, recipient_state_code TEXT,
  delivery_address TEXT, delivery_state_code TEXT,
  CHECK ((supply_type = 'inter') = (pos_state_code <> shop_state_code)),
  CHECK ((recipient_type = 'registered') = (recipient_gstin IS NOT NULL)),
  CHECK (recipient_type = 'unregistered' OR (length(recipient_gstin) = 15 AND recipient_name IS NOT NULL
         AND recipient_address IS NOT NULL AND recipient_state_code = substr(recipient_gstin, 1, 2))),
  CHECK (supply_route = 'pickup' OR (delivery_address IS NOT NULL AND delivery_state_code IS NOT NULL))
);
CREATE TRIGGER bill_gst_only_open BEFORE INSERT ON bill_gst
WHEN COALESCE((SELECT status FROM bills WHERE id = NEW.bill_id), '') <> 'open'
  OR EXISTS (SELECT 1 FROM bill_gst WHERE bill_id = NEW.bill_id)
BEGIN SELECT RAISE(ABORT,'A GST snapshot can only be added once, while the bill is open'); END;
CREATE TRIGGER bill_gst_no_update BEFORE UPDATE ON bill_gst BEGIN SELECT RAISE(ABORT,'GST snapshots are immutable'); END;
CREATE TRIGGER bill_gst_no_delete BEFORE DELETE ON bill_gst BEGIN SELECT RAISE(ABORT,'GST snapshots cannot be deleted'); END;

-- Cutover switch: absent = legacy behaviour. Written once, never changed or removed.
CREATE TRIGGER gst_cutover_insert BEFORE INSERT ON settings
WHEN NEW.key = 'gst_cutover_at' AND (EXISTS (SELECT 1 FROM settings WHERE key = 'gst_cutover_at')
     OR NEW.value IS NULL OR NEW.value NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9]')
BEGIN SELECT RAISE(ABORT,'The GST cutover is written once, as YYYY-MM-DD HH:MM:SS'); END;
CREATE TRIGGER gst_cutover_no_update BEFORE UPDATE ON settings
WHEN OLD.key = 'gst_cutover_at' OR NEW.key = 'gst_cutover_at'
BEGIN SELECT RAISE(ABORT,'The GST cutover cannot be changed'); END;
CREATE TRIGGER gst_cutover_no_delete BEFORE DELETE ON settings
WHEN OLD.key = 'gst_cutover_at'
BEGIN SELECT RAISE(ABORT,'The GST cutover cannot be removed'); END;

-- Checked when a bill is posted, so the snapshot and the lines may be inserted in either order.
CREATE TRIGGER bills_gst_post_check BEFORE UPDATE ON bills
WHEN OLD.status = 'open' AND NEW.status = 'posted' AND (
     ( EXISTS (SELECT 1 FROM settings WHERE key = 'gst_cutover_at' AND NEW.bill_at >= value)
       AND NOT EXISTS (SELECT 1 FROM bill_gst WHERE bill_id = NEW.id) )
  OR EXISTS (SELECT 1 FROM bill_gst g JOIN bill_lines l ON l.bill_id = g.bill_id WHERE g.bill_id = NEW.id AND (
        (g.supply_type = 'inter' AND (l.cgst <> 0 OR l.sgst <> 0))
     OR (g.supply_type = 'intra' AND (l.igst <> 0 OR l.cgst <> l.sgst))
     OR (l.gst_rate_bp > 0 AND COALESCE(l.tax_class, '') <> 'taxable')
     OR (l.gst_rate_bp = 0 AND COALESCE(l.tax_class, '') = 'taxable'))) )
BEGIN SELECT RAISE(ABORT,'GST snapshot is missing or does not match the bill lines'); END;

-- A return of a snapshot bill must add up head by head and use the heads of the original sale.
CREATE TRIGGER sr_gst_post_check BEFORE UPDATE ON sales_returns
WHEN OLD.status = 'open' AND NEW.status = 'posted' AND EXISTS (SELECT 1 FROM bill_gst WHERE bill_id = NEW.bill_id) AND (
     (SELECT COALESCE(SUM(taxable),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.taxable
  OR (SELECT COALESCE(SUM(cgst),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.cgst
  OR (SELECT COALESCE(SUM(sgst),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.sgst
  OR (SELECT COALESCE(SUM(igst),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.igst
  OR EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id = NEW.bill_id AND (
        (g.supply_type = 'inter' AND (NEW.cgst <> 0 OR NEW.sgst <> 0)) OR (g.supply_type = 'intra' AND NEW.igst <> 0))) )
BEGIN SELECT RAISE(ABORT,'Return tax heads do not match its lines or the original sale'); END;

CREATE TRIGGER items_tax_class_insert BEFORE INSERT ON items
WHEN (NEW.tax_class = 'taxable' AND NEW.gst_rate_bp <= 0) OR (NEW.tax_class IN ('nil_rated','exempt','non_gst') AND NEW.gst_rate_bp <> 0)
BEGIN SELECT RAISE(ABORT,'Item tax class does not agree with its GST rate'); END;
CREATE TRIGGER items_tax_class_update BEFORE UPDATE ON items
WHEN (NEW.tax_class = 'taxable' AND NEW.gst_rate_bp <= 0) OR (NEW.tax_class IN ('nil_rated','exempt','non_gst') AND NEW.gst_rate_bp <> 0)
BEGIN SELECT RAISE(ABORT,'Item tax class does not agree with its GST rate'); END;

-- ============================================================
-- Revision 0003_gst_filing_controls: audited classification of posted 0% lines and the filed-period record (Rev 3 section 9).
-- ============================================================
CREATE TABLE gst_filed_periods (                              -- append-only; a wrong entry is superseded, never edited
  id INTEGER PRIMARY KEY,
  return_type TEXT NOT NULL CHECK (return_type IN ('GSTR-1','GSTR-3B')),
  period_start TEXT NOT NULL, period_end TEXT NOT NULL,
  filed_on TEXT NOT NULL, arn TEXT,
  totals_json TEXT NOT NULL,
  unresolved_at_filing INTEGER NOT NULL CHECK (unresolved_at_filing >= 0),
  recorded_by INTEGER NOT NULL REFERENCES users(id),
  recorded_at TEXT NOT NULL,
  supersedes_id INTEGER REFERENCES gst_filed_periods(id),
  CHECK (period_start <= period_end)
);
CREATE TRIGGER gst_filed_locked BEFORE INSERT ON gst_filed_periods
WHEN COALESCE((SELECT value FROM settings WHERE key = 'period_locked_through'), '') < NEW.period_end
BEGIN SELECT RAISE(ABORT,'Lock the period through its end date before recording it as filed'); END;
CREATE TRIGGER gst_filed_one_live BEFORE INSERT ON gst_filed_periods
WHEN EXISTS (SELECT 1 FROM gst_filed_periods f WHERE f.return_type = NEW.return_type
             AND f.period_start <= NEW.period_end AND f.period_end >= NEW.period_start
             AND f.id IS NOT NEW.supersedes_id
             AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id))
BEGIN SELECT RAISE(ABORT,'This period is already recorded as filed; supersede that record instead'); END;
CREATE TRIGGER gst_filed_supersedes_live BEFORE INSERT ON gst_filed_periods
WHEN NEW.supersedes_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM gst_filed_periods f
                 WHERE f.id = NEW.supersedes_id
                   AND f.return_type = NEW.return_type
                   AND f.period_start = NEW.period_start
                   AND f.period_end = NEW.period_end
                   AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id))
BEGIN SELECT RAISE(ABORT,'A filed period may only be superseded by a live record for the same return type and period'); END;
CREATE TRIGGER gst_filed_no_replace BEFORE INSERT ON gst_filed_periods
WHEN EXISTS (SELECT 1 FROM gst_filed_periods WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Filed records are never replaced'); END;
CREATE TRIGGER gst_filed_no_update BEFORE UPDATE ON gst_filed_periods BEGIN SELECT RAISE(ABORT,'Filed records are never edited'); END;
CREATE TRIGGER gst_filed_no_delete BEFORE DELETE ON gst_filed_periods BEGIN SELECT RAISE(ABORT,'Filed records are never deleted'); END;

CREATE TABLE gst_line_reclass (                               -- append-only corrections; the sale line is never edited
  id INTEGER PRIMARY KEY,
  bill_line_id INTEGER NOT NULL REFERENCES bill_lines(id),
  old_class TEXT CHECK (old_class IS NULL OR old_class IN ('nil_rated','exempt','non_gst')),
  new_class TEXT NOT NULL CHECK (new_class IN ('nil_rated','exempt','non_gst')),
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  user_id INTEGER NOT NULL REFERENCES users(id),
  at TEXT NOT NULL,
  batch_ref TEXT NOT NULL
);
CREATE TRIGGER gst_reclass_eligible BEFORE INSERT ON gst_line_reclass
WHEN NOT EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id AND b.status = 'posted'
                 JOIN bill_gst g ON g.bill_id = b.id
                 WHERE l.id = NEW.bill_line_id AND l.gst_rate_bp = 0 AND COALESCE(l.tax_class, '') <> 'taxable')
BEGIN SELECT RAISE(ABORT,'Only a 0% line of a posted GST bill can be classified'); END;
CREATE TRIGGER gst_reclass_filed BEFORE INSERT ON gst_line_reclass
WHEN EXISTS (
  SELECT 1 FROM gst_filed_periods f
  WHERE NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id)
    AND (EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id
                 WHERE l.id = NEW.bill_line_id AND substr(b.bill_at, 1, 10) BETWEEN f.period_start AND f.period_end)
      OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id AND r.status = 'posted'
                 WHERE rl.bill_line_id = NEW.bill_line_id AND substr(r.return_at, 1, 10) BETWEEN f.period_start AND f.period_end)))
BEGIN SELECT RAISE(ABORT,'The line belongs to a period already recorded as filed'); END;
CREATE TRIGGER gst_reclass_no_replace BEFORE INSERT ON gst_line_reclass
WHEN EXISTS (SELECT 1 FROM gst_line_reclass WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Classification records are never replaced'); END;
CREATE TRIGGER gst_reclass_no_update BEFORE UPDATE ON gst_line_reclass BEGIN SELECT RAISE(ABORT,'Classification records are never edited'); END;
CREATE TRIGGER gst_reclass_no_delete BEFORE DELETE ON gst_line_reclass BEGIN SELECT RAISE(ABORT,'Classification records are never deleted'); END;

-- Reports read the class of a sale line here: the latest correction, else the class saved with the sale.
CREATE VIEW gst_effective_line_class AS
SELECT l.id AS bill_line_id,
       COALESCE((SELECT c.new_class FROM gst_line_reclass c WHERE c.bill_line_id = l.id ORDER BY c.id DESC LIMIT 1),
                l.tax_class) AS tax_class
FROM bill_lines l;

-- ============================================================
-- Revision 0004_gst_draft_corrections: audited draft-only field corrections for the GSTR-1 preview.
-- Posted bills, bill lines, journals and issued documents are never edited: the exporter overlays
-- the latest correction per (bill_line_id, field) at serialization time only.
-- ============================================================
CREATE TABLE gst_draft_corrections (                          -- append-only; a wrong correction is superseded by a newer row
  id INTEGER PRIMARY KEY,
  bill_line_id INTEGER NOT NULL REFERENCES bill_lines(id),
  field_name TEXT NOT NULL CHECK (field_name IN ('hsn', 'uqc_code')),
  old_value TEXT,
  new_value TEXT NOT NULL CHECK (length(trim(new_value)) > 0),
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  user_id INTEGER NOT NULL REFERENCES users(id),
  at TEXT NOT NULL
);
CREATE TRIGGER gst_draft_corr_eligible BEFORE INSERT ON gst_draft_corrections
WHEN NOT EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id AND b.status = 'posted'
                 JOIN bill_gst g ON g.bill_id = b.id
                 WHERE l.id = NEW.bill_line_id)
BEGIN SELECT RAISE(ABORT,'Only a line of a posted GST bill can be draft-corrected'); END;
CREATE TRIGGER gst_draft_corr_filed BEFORE INSERT ON gst_draft_corrections
WHEN EXISTS (
  SELECT 1 FROM gst_filed_periods f
  WHERE f.return_type = 'GSTR-1'
    AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id)
    AND (EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id
                 WHERE l.id = NEW.bill_line_id AND substr(b.bill_at, 1, 10) BETWEEN f.period_start AND f.period_end)
      OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id AND r.status = 'posted'
                 WHERE rl.bill_line_id = NEW.bill_line_id AND substr(r.return_at, 1, 10) BETWEEN f.period_start AND f.period_end)))
BEGIN SELECT RAISE(ABORT,'The line belongs to a period already recorded as filed'); END;
CREATE TRIGGER gst_draft_corr_no_replace BEFORE INSERT ON gst_draft_corrections
WHEN EXISTS (SELECT 1 FROM gst_draft_corrections WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Draft corrections are never replaced'); END;
CREATE TRIGGER gst_draft_corr_no_update BEFORE UPDATE ON gst_draft_corrections BEGIN SELECT RAISE(ABORT,'Draft corrections are never edited'); END;
CREATE TRIGGER gst_draft_corr_no_delete BEFORE DELETE ON gst_draft_corrections BEGIN SELECT RAISE(ABORT,'Draft corrections are never deleted'); END;

-- The exporter reads draft-corrected HSN/UQC here: latest correction per field, else the saved sale-time value.
CREATE VIEW gst_draft_line_values AS
SELECT l.id AS bill_line_id,
       COALESCE((SELECT c.new_value FROM gst_draft_corrections c WHERE c.bill_line_id = l.id AND c.field_name = 'hsn' ORDER BY c.id DESC LIMIT 1),
                l.hsn) AS hsn,
       COALESCE((SELECT c.new_value FROM gst_draft_corrections c WHERE c.bill_line_id = l.id AND c.field_name = 'uqc_code' ORDER BY c.id DESC LIMIT 1),
                l.uqc_code) AS uqc_code
FROM bill_lines l;

-- ============================================================
-- Revision 0005_gst_draft_bill_corrections: audited draft-only bill-level corrections for the GSTR-1 preview.
-- Currently whitelisted: recipient_gstin (buyer GSTIN as serialized into B2B/CDNR). Posted bills, snapshots,
-- journals and issued documents are never edited - the exporter overlays the latest correction at build time.
-- ============================================================
CREATE TABLE gst_draft_bill_corrections (                       -- append-only; a wrong correction is superseded by a newer row
  id INTEGER PRIMARY KEY,
  bill_id INTEGER NOT NULL REFERENCES bills(id),
  field_name TEXT NOT NULL CHECK (field_name IN ('recipient_gstin')),
  old_value TEXT,
  new_value TEXT NOT NULL CHECK (length(trim(new_value)) > 0),
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  user_id INTEGER NOT NULL REFERENCES users(id),
  at TEXT NOT NULL
);
CREATE TRIGGER gst_draft_bill_corr_eligible BEFORE INSERT ON gst_draft_bill_corrections
WHEN NOT EXISTS (SELECT 1 FROM bills b JOIN bill_gst g ON g.bill_id = b.id
                 WHERE b.id = NEW.bill_id AND b.status = 'posted')
BEGIN SELECT RAISE(ABORT,'Only a posted GST bill can be draft-corrected'); END;
CREATE TRIGGER gst_draft_bill_corr_filed BEFORE INSERT ON gst_draft_bill_corrections
WHEN EXISTS (
  SELECT 1 FROM gst_filed_periods f
  WHERE f.return_type = 'GSTR-1'
    AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id)
    AND (EXISTS (SELECT 1 FROM bills b WHERE b.id = NEW.bill_id
                 AND substr(b.bill_at, 1, 10) BETWEEN f.period_start AND f.period_end)
      OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id AND r.status = 'posted'
                 JOIN bill_lines bl ON bl.id = rl.bill_line_id
                 WHERE bl.bill_id = NEW.bill_id AND substr(r.return_at, 1, 10) BETWEEN f.period_start AND f.period_end)))
BEGIN SELECT RAISE(ABORT,'The bill belongs to a period already recorded as filed'); END;
CREATE TRIGGER gst_draft_bill_corr_no_replace BEFORE INSERT ON gst_draft_bill_corrections
WHEN EXISTS (SELECT 1 FROM gst_draft_bill_corrections WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Draft bill corrections are never replaced'); END;
CREATE TRIGGER gst_draft_bill_corr_no_update BEFORE UPDATE ON gst_draft_bill_corrections BEGIN SELECT RAISE(ABORT,'Draft bill corrections are never edited'); END;
CREATE TRIGGER gst_draft_bill_corr_no_delete BEFORE DELETE ON gst_draft_bill_corrections BEGIN SELECT RAISE(ABORT,'Draft bill corrections are never deleted'); END;

-- The exporter reads the draft-effective recipient GSTIN here: latest correction, else the sale-time snapshot.
CREATE VIEW gst_draft_bill_values AS
SELECT b.id AS bill_id,
       COALESCE((SELECT c.new_value FROM gst_draft_bill_corrections c WHERE c.bill_id = b.id ORDER BY c.id DESC LIMIT 1),
                g.recipient_gstin) AS recipient_gstin
FROM bills b JOIN bill_gst g ON g.bill_id = b.id;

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
-- ============================================================
-- Revision 0007_gst_seller_snapshot_category: seller snapshot and supply category on new GST bills.
-- Additive only. Existing bill_gst rows keep NULL in these columns (no backfill from the current profile).
-- New GST bills save the legal shop name, optional trade/display name, shop address and supply_category.
-- ============================================================
ALTER TABLE bill_gst ADD COLUMN shop_name TEXT;
ALTER TABLE bill_gst ADD COLUMN shop_trade_name TEXT;
ALTER TABLE bill_gst ADD COLUMN shop_address TEXT;
ALTER TABLE bill_gst ADD COLUMN supply_category TEXT CHECK (supply_category IS NULL OR supply_category = 'regular_domestic');
