import sqlite3, sys
db = sqlite3.connect(':memory:')
import os
db.executescript(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),'schema.sql')).read())
x = db.execute
x("INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier')")
x("INSERT INTO suppliers(code,name,state_code) VALUES ('SUP001','Grocery Distributor','18')")
x("INSERT INTO customers(code,name) VALUES ('C001','Rahul Das')")
x("INSERT INTO items(sku,name,unit,cost_price,sell_price,gst_rate_bp,allow_fraction) VALUES ('RICE001','Rice 10kg','Bag',50000,65000,500,0)")
x("INSERT INTO items(sku,name,unit,cost_price,sell_price,gst_rate_bp,allow_fraction) VALUES ('DAL001','Dal loose','kg',9000,12000,0,1)")
passed = failed = 0
def expect_fail(label, sql, *a):
    global passed, failed
    try:
        x(sql, a); failed += 1; print('FAIL (allowed):', label)
    except sqlite3.IntegrityError as e:
        passed += 1; print('ok  blocked:', label, '->', str(e)[:60])
def expect_ok(label, sql, *a):
    global passed, failed
    try:
        x(sql, a); passed += 1; print('ok  allowed:', label)
    except sqlite3.Error as e:
        failed += 1; print('FAIL (blocked):', label, e)

# opening stock + purchase
expect_ok('opening stock', "INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,reason) VALUES (1,'2026-11-01 09:00:00',20000,'opening')")
x("INSERT INTO purchases(id,supplier_id,bill_no,bill_date,supply_type,payment_mode,taxable,cgst,sgst,total) VALUES (1,1,'B1','2026-11-01','intra','credit',100000,2500,2500,105000)")
x("INSERT INTO purchase_lines(purchase_id,item_id,qty_milli,unit_cost,gst_rate_bp,taxable,cgst,sgst,line_total) VALUES (1,1,2000,50000,500,100000,2500,2500,105000)")
expect_fail('post purchase without review', "UPDATE purchases SET status='posted' WHERE id=1")
x("UPDATE purchases SET reviewed_by=1, reviewed_at='x' WHERE id=1")
expect_ok('post reviewed purchase', "UPDATE purchases SET status='posted' WHERE id=1")
expect_fail('edit posted purchase', "UPDATE purchases SET total=1 WHERE id=1")
expect_fail('duplicate supplier bill', "INSERT INTO purchases(supplier_id,bill_no,bill_date,supply_type,payment_mode,total) VALUES (1,'B1','2026-11-01','intra','cash',0)")

# bill: 2 bags @650 incl 5% GST: taxable 123810 (rounded), cgst/sgst 3095 each, total 130000
x("INSERT INTO bills(id,invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,round_off,net_total,credit_due) VALUES (1,'1001','2026-11-01 10:00:00',1,2,'inclusive',123810,3095,3095,0,130000,30000)")
x("INSERT INTO bill_lines(bill_id,line_no,item_id,product,qty_milli,unit_price,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (1,1,1,'Rice 10kg',2000,65000,123810,500,3095,3095,130000,50000,100000)")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (1,'cash',100000)")
expect_fail('post bill when payments short of net_total', "UPDATE bills SET status='posted' WHERE id=1")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (1,'credit',30000)")
expect_ok('post bill (header = lines = payments)', "UPDATE bills SET status='posted' WHERE id=1")
expect_ok('stock out for sale', "INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,reason,ref_table,ref_id) VALUES (1,'2026-11-01 10:00:00',-2000,'sale','bills',1)")
expect_fail('edit posted bill', "UPDATE bills SET net_total=1 WHERE id=1")
expect_fail('delete posted bill', "DELETE FROM bills WHERE id=1")
expect_fail('add line to posted bill', "INSERT INTO bill_lines(bill_id,line_no,item_id,product,qty_milli,unit_price,taxable,gst_rate_bp,line_total,unit_cost,cogs) VALUES (1,2,1,'x',1000,1,1,0,1,1,1)")
expect_fail('credit bill without customer', "INSERT INTO bills(invoice_no,bill_at,cashier_id,tax_mode,taxable,net_total,credit_due) VALUES ('1002','2026-11-01',2,'inclusive',100,100,100)")
expect_fail('bill arithmetic mismatch', "INSERT INTO bills(invoice_no,bill_at,cashier_id,tax_mode,taxable,net_total) VALUES ('1003','2026-11-01',2,'inclusive',100,999)")

# stock rules (on hand now 20 + 2 - 2 = 20 bags)
expect_fail('sell more than on hand', "INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,reason) VALUES (1,'2026-11-01',-25000,'sale')")
expect_fail('negative beyond override limit', "INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,reason,override_by) VALUES (1,'2026-11-01',-30000,'sale',1)")
expect_ok('negative within manager override (5 units)', "INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,reason,override_by) VALUES (1,'2026-11-01',-23000,'sale',1)")
expect_fail('fraction on count item', "INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,reason) VALUES (1,'2026-11-01',1500,'purchase')")
expect_ok('fraction on loose item', "INSERT INTO stock_movements(item_id,moved_at,qty_change_milli,reason) VALUES (2,'2026-11-01',2500,'purchase')")
expect_fail('edit stock movement', "UPDATE stock_movements SET qty_change_milli=1 WHERE id=1")
expect_fail('delete stock movement', "DELETE FROM stock_movements WHERE id=1")

# returns
x("INSERT INTO sales_returns(id,return_no,return_at,bill_id,customer_id,refund_mode,refund_amount,taxable,cgst,sgst,cogs,cashier_id) VALUES (1,'SR1','2026-11-02',1,1,'cash',65000,61905,1548,1547,50000,2)")
expect_fail('return more than sold', "INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable,cgst,sgst) VALUES (1,1,1,3000,1,0,0)")
x("INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable,cgst,sgst,cogs) VALUES (1,1,1,1000,61905,1548,1547,50000)")
expect_ok('post return (header = lines)', "UPDATE sales_returns SET status='posted' WHERE id=1")
x("INSERT INTO sales_returns(id,return_no,return_at,bill_id,refund_mode,refund_amount,taxable,cgst,sgst,cashier_id) VALUES (2,'SR2','2026-11-02',1,'cash',65000,61905,1548,1547,2)")
expect_fail('second return exceeding remaining qty', "INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable) VALUES (2,1,1,1500,1)")

# journal
x("INSERT INTO journal_entries(id,journal_no,entry_date,source_type,source_ref) VALUES (1,'J1','2026-11-01','sale','1001')")
x("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (1,(SELECT id FROM accounts WHERE code='1000'),100000,0)")
x("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (1,(SELECT id FROM accounts WHERE code='4000'),0,90000)")
expect_fail('post unbalanced journal', "UPDATE journal_entries SET status='posted' WHERE id=1")
x("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (1,(SELECT id FROM accounts WHERE code='2100'),0,10000)")
expect_ok('post balanced journal', "UPDATE journal_entries SET status='posted' WHERE id=1")
expect_fail('edit posted journal line', "UPDATE journal_lines SET debit=1 WHERE entry_id=1")
expect_fail('delete posted journal line', "DELETE FROM journal_lines WHERE entry_id=1")
expect_fail('add line to posted journal', "INSERT INTO journal_lines(entry_id,account_id,debit) VALUES (1,1,5)")
expect_fail('edit posted journal header', "UPDATE journal_entries SET entry_date='2026-01-01' WHERE id=1")
expect_fail('double-post same source document', "INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref) VALUES ('J2','2026-11-01','sale','1001')")
expect_ok('reversal of same source allowed', "INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref,reverses_entry_id) VALUES ('J3','2026-11-02','sale','1001',1)")
x("UPDATE settings SET value='2026-11-01' WHERE key='period_locked_through'")
expect_fail('post inside locked period', "INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref) VALUES ('J4','2026-10-31','manual','m1')")
expect_fail('audit log edit', "UPDATE audit_log SET action='x'") if x("INSERT INTO audit_log(action) VALUES ('t')") else None


# ======================= V1.0-candidate additions =======================
def expect_eq(label, actual, expected):
    global passed, failed
    if actual == expected: passed += 1; print('ok  value:', label, '=', actual)
    else: failed += 1; print('FAIL value:', label, 'got', actual, 'expected', expected)

# --- offers table rules
expect_ok('offer: item % (10%)', "INSERT INTO offers(offer_code,type,item_id,value1) VALUES ('OFF1','ITEM_PCT',1,1000)")
expect_ok('offer: bill amount off', "INSERT INTO offers(offer_code,type,value1,min_bill) VALUES ('OFF2','BILL_AMT',5000,50000)")
expect_ok('offer: buy 2 get 1', "INSERT INTO offers(offer_code,type,item_id,value1,value2) VALUES ('OFF3','BUY_X_GET_Y',2,2,1)")
expect_fail('offer: item % without an item', "INSERT INTO offers(offer_code,type,value1) VALUES ('X1','ITEM_PCT',1000)")
expect_fail('offer: more than 100%', "INSERT INTO offers(offer_code,type,item_id,value1) VALUES ('X2','ITEM_PCT',1,10001)")
expect_fail('offer: buy-x-get-y with no free quantity', "INSERT INTO offers(offer_code,type,item_id,value1,value2) VALUES ('X3','BUY_X_GET_Y',2,2,0)")
expect_fail('offer: start after end', "INSERT INTO offers(offer_code,type,value1,start_date,end_date) VALUES ('X4','BILL_PCT',500,'2026-12-31','2026-12-01')")
expect_fail('offer: duplicate code', "INSERT INTO offers(offer_code,type,value1) VALUES ('OFF2','BILL_PCT',500)")

# --- a bill with an offer discount and cash tendered above the discounted total
x("INSERT INTO bills(id,invoice_no,bill_at,cashier_id,tax_mode,taxable,cgst,sgst,round_off,net_total) VALUES (2,'2001','2026-11-03 11:00:00',2,'inclusive',61905,1548,1547,0,65000)")
expect_fail('line: offer discount larger than line discount', "INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,discount,offer_id,offer_discount,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (90,2,1,1,'Rice 10kg',1000,70000,1000,1,5000,61905,500,1548,1547,65000,50000,50000)")
expect_fail('line: offer stacked on top of a manual discount', "INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,discount,offer_id,offer_discount,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (93,2,1,1,'Rice 10kg',1000,70000,6000,1,5000,61905,500,1548,1547,65000,50000,50000)")
expect_fail('line: offer discount without an offer', "INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,discount,offer_discount,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (91,2,1,1,'Rice 10kg',1000,70000,5000,5000,61905,500,1548,1547,65000,50000,50000)")
expect_fail('line: negative discount', "INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,discount,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (92,2,1,1,'Rice 10kg',1000,70000,-1,61905,500,1548,1547,65000,50000,50000)")
expect_ok('line: Rs 700 item with Rs 50 offer discount', "INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,discount,offer_id,offer_discount,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (2,2,1,1,'Rice 10kg',1000,70000,5000,1,5000,61905,500,1548,1547,65000,50000,50000)")
expect_fail('payment: cash tendered below the amount', "INSERT INTO payments(bill_id,mode,amount,tendered) VALUES (2,'cash',65000,60000)")
expect_fail('payment: tendered on a UPI row', "INSERT INTO payments(bill_id,mode,amount,tendered) VALUES (2,'upi',65000,70000)")
expect_ok('payment: cash 650 final amount, customer handed Rs 1000', "INSERT INTO payments(bill_id,mode,amount,tendered) VALUES (2,'cash',65000,100000)")
expect_ok('post bill with offer (header = lines = payments)', "UPDATE bills SET status='posted' WHERE id=2")
r = x("SELECT net_total,paid_total,cash_tendered,change_due,savings FROM bill_payment_summary WHERE bill_id=2").fetchone()
expect_eq('summary: payable, paid, tendered, change, savings (paise)', r, (65000,65000,100000,35000,5000))

# --- the paid amount must equal the DISCOUNTED total (the reported offers bug scenario)
x("INSERT INTO bills(id,invoice_no,bill_at,cashier_id,tax_mode,taxable,cgst,sgst,round_off,net_total) VALUES (3,'2002','2026-11-03 11:30:00',2,'inclusive',61905,1548,1547,0,65000)")
x("INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,discount,offer_id,offer_discount,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (3,3,1,1,'Rice 10kg',1000,70000,5000,1,5000,61905,500,1548,1547,65000,50000,50000)")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (3,'cash',70000)")
expect_fail('post bill when paid = full pre-offer amount (Rs 700) but net is Rs 650', "UPDATE bills SET status='posted' WHERE id=3")

# --- bill 4: normal bill used for void tests
x("INSERT INTO bills(id,invoice_no,bill_at,cashier_id,tax_mode,taxable,cgst,sgst,round_off,net_total) VALUES (4,'2003','2026-11-03 12:00:00',2,'inclusive',61905,1548,1547,0,65000)")
x("INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES (4,4,1,1,'Rice 10kg',1000,65000,61905,500,1548,1547,65000,50000,50000)")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (4,'upi',65000)")
x("UPDATE bills SET status='posted' WHERE id=4")

# --- voids
x("INSERT INTO sales_returns(id,return_no,return_at,bill_id,refund_mode,refund_amount,taxable,cgst,sgst,cogs,cashier_id) VALUES (10,'VD-2001-1','2026-11-03',2,'cash',65000,61905,1548,1547,50000,2)")
x("INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable,cgst,sgst,cogs) VALUES (10,2,1,1000,61905,1548,1547,50000)")
expect_fail('void: its return is still open', "INSERT INTO bill_voids(bill_id,return_id,voided_at,voided_by,reason,amount_reversed) VALUES (2,10,'2026-11-03',1,'wrong item',65000)")
x("UPDATE sales_returns SET status='posted' WHERE id=10")
expect_fail('void: return belongs to another bill', "INSERT INTO bill_voids(bill_id,return_id,voided_at,voided_by,reason,amount_reversed) VALUES (4,10,'2026-11-03',1,'wrong item',65000)")
expect_fail('void: wrong amount', "INSERT INTO bill_voids(bill_id,return_id,voided_at,voided_by,reason,amount_reversed) VALUES (2,10,'2026-11-03',1,'wrong item',1)")
expect_fail('void: empty reason', "INSERT INTO bill_voids(bill_id,return_id,voided_at,voided_by,reason,amount_reversed) VALUES (2,10,'2026-11-03',1,'  ',65000)")
expect_fail('void: partial return only (bill 1 got back 1 of 2 bags)', "INSERT INTO bill_voids(bill_id,return_id,voided_at,voided_by,reason,amount_reversed) VALUES (1,1,'2026-11-03',1,'x',65000)")
expect_ok('void: full posted return of the bill', "INSERT INTO bill_voids(bill_id,return_id,voided_at,voided_by,approved_by,reason,amount_reversed) VALUES (2,10,'2026-11-03',2,1,'wrong item',65000)")
expect_fail('void: same bill twice', "INSERT INTO bill_voids(bill_id,return_id,voided_at,voided_by,reason,amount_reversed) VALUES (2,10,'2026-11-03',1,'again',65000)")
expect_fail('void: edit', "UPDATE bill_voids SET reason='changed' WHERE bill_id=2")
expect_fail('void: delete', "DELETE FROM bill_voids WHERE bill_id=2")
expect_fail('return more of a voided bill', "INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable) VALUES (2,2,1,500,1)")
expect_eq('voided_bills view', x("SELECT invoice_no FROM voided_bills").fetchall(), [('2001',)])


# --- pack items (Base SKU + base units in 1 pack)
expect_ok('pack item: 5 kg pack of rice-bag base', "INSERT INTO items(sku,name,unit,cost_price,sell_price,gst_rate_bp,base_item_id,base_units_milli) VALUES ('RICE005','Rice 5kg','Bag',26000,33000,500,1,500)")
expect_fail('pack item: base is itself', "INSERT INTO items(id,sku,name,unit,sell_price,base_item_id,base_units_milli) VALUES (50,'SELF','x','Pc',1,50,1000)")
expect_fail('pack item: base given without pack size', "INSERT INTO items(sku,name,unit,sell_price,base_item_id) VALUES ('NOF','x','Pc',1,1)")
expect_fail('pack item: pack size given without base', "INSERT INTO items(sku,name,unit,sell_price,base_units_milli) VALUES ('NOB','x','Pc',1,500)")
expect_fail('pack item: pack size zero', "INSERT INTO items(sku,name,unit,sell_price,base_item_id,base_units_milli) VALUES ('ZER','x','Pc',1,1,0)")
expect_fail('pack item: base item does not exist', "INSERT INTO items(sku,name,unit,sell_price,base_item_id,base_units_milli) VALUES ('GHO','x','Pc',1,999,1000)")
expect_fail('pack item: base is itself a pack (no chains)', "INSERT INTO items(sku,name,unit,sell_price,base_item_id,base_units_milli) VALUES ('CHN','x','Pc',1,(SELECT id FROM items WHERE sku='RICE005'),2000)")
expect_fail('pack item: turn a base item into a pack (no chains)', "UPDATE items SET base_item_id=2, base_units_milli=1000 WHERE id=1")

# --- purchase orders, aliases, follow-up log
expect_ok('purchase order', "INSERT INTO purchase_orders(id,po_no,po_date,supplier_id,est_amount) VALUES (1,'PO1','2026-11-03',1,100000)")
expect_ok('purchase order line', "INSERT INTO purchase_order_lines(po_id,line_no,item_id,order_qty_milli,est_rate,est_amount) VALUES (1,1,1,2000,50000,100000)")
expect_fail('PO line: zero quantity', "INSERT INTO purchase_order_lines(po_id,line_no,item_id,order_qty_milli) VALUES (1,2,1,0)")
expect_fail('PO line: duplicate line number', "INSERT INTO purchase_order_lines(po_id,line_no,item_id,order_qty_milli) VALUES (1,1,2,1000)")
expect_fail('PO: duplicate number', "INSERT INTO purchase_orders(po_no,po_date,supplier_id) VALUES ('PO1','2026-11-03',1)")
expect_fail('PO: bad status', "INSERT INTO purchase_orders(po_no,po_date,supplier_id,status) VALUES ('PO2','2026-11-03',1,'done')")
expect_ok('alias for a supplier', "INSERT INTO purchase_aliases(alias_name,item_id,supplier_id) VALUES ('rice 10 kg bag',1,1)")
expect_fail('alias: duplicate for the same supplier', "INSERT INTO purchase_aliases(alias_name,item_id,supplier_id) VALUES ('rice 10 kg bag',2,1)")
expect_ok('alias with no supplier', "INSERT INTO purchase_aliases(alias_name,item_id) VALUES ('dal loose',2)")
expect_fail('alias: duplicate with no supplier', "INSERT INTO purchase_aliases(alias_name,item_id) VALUES ('dal loose',1)")
expect_ok('dues follow-up', "INSERT INTO dues_followups(followup_date,customer_id,channel,outcome,promised_date,promised_amount) VALUES ('2026-11-03',1,'call','promised to pay','2026-11-10',30000)")
expect_fail('follow-up: negative promised amount', "INSERT INTO dues_followups(followup_date,customer_id,channel,outcome,promised_amount) VALUES ('2026-11-03',1,'call','x',-5)")
expect_fail('follow-up: edit', "UPDATE dues_followups SET outcome='x'")
expect_fail('follow-up: delete', "DELETE FROM dues_followups")

# --- GST set-off / payment, idempotency, document numbers
x("INSERT INTO journal_entries(id,journal_no,entry_date,source_type,source_ref) VALUES (10,'J10','2026-11-30','gst_setoff','2026-11')")
x("INSERT INTO journal_entries(id,journal_no,entry_date,source_type,source_ref) VALUES (11,'J11','2026-12-05','gst_payment','GP1')")
expect_ok('GST set-off', "INSERT INTO gst_setoffs(period_end,payable_cgst,payable_sgst,journal_entry_id,created_by) VALUES ('2026-11-30',3000,3000,10,1)")
expect_fail('GST set-off: same period twice', "INSERT INTO gst_setoffs(period_end,journal_entry_id,created_by) VALUES ('2026-11-30',11,1)")
expect_fail('GST set-off: journal entry reused', "INSERT INTO gst_setoffs(period_end,journal_entry_id,created_by) VALUES ('2026-12-31',10,1)")
expect_fail('GST payment: zero amount', "INSERT INTO gst_payments(payment_no,payment_date,amount,mode,journal_entry_id,created_by) VALUES ('GP1','2026-12-05',0,'upi',11,1)")
expect_ok('GST payment', "INSERT INTO gst_payments(payment_no,payment_date,amount,mode,journal_entry_id,created_by) VALUES ('GP1','2026-12-05',6000,'upi',11,1)")
expect_ok('idempotency key stored once', "INSERT INTO idempotency_keys(idempotency_key,endpoint,request_hash,created_at) VALUES ('k-1','/api/sales','h1','2026-11-03 12:00:00')")
expect_fail('idempotency key reused (a retry must not create a second record)', "INSERT INTO idempotency_keys(idempotency_key,endpoint,request_hash,created_at) VALUES ('k-1','/api/sales','h1','2026-11-03 12:00:05')")
expect_fail('document sequence must start above zero', "INSERT INTO document_sequences(document_type,prefix,next_number) VALUES ('SR','SR-',0)")
expect_ok('document sequence', "INSERT INTO document_sequences(document_type,prefix,next_number) VALUES ('SR','SR-',1)")
expect_eq('settings seeded: default payment mode', x("SELECT value FROM settings WHERE key='default_payment_mode'").fetchone()[0], 'cash')
# ========================================================================


# --- split payments (V4 feature; V3.5.27/28 take one mode and one Amount Paid per bill)
def mk_bill(bid, inv, credit_due=0, cust='NULL'):
    x(f"INSERT INTO bills(id,invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,round_off,net_total,credit_due) VALUES ({bid},'{inv}','2026-11-03 13:00:00',{cust},2,'inclusive',61905,1548,1547,0,65000,{credit_due})")
    x(f"INSERT INTO bill_lines(id,bill_id,line_no,item_id,product,qty_milli,unit_price,taxable,gst_rate_bp,cgst,sgst,line_total,unit_cost,cogs) VALUES ({bid+10},{bid},1,1,'Rice 10kg',1000,65000,61905,500,1548,1547,65000,50000,50000)")
mk_bill(5,'2004')
x("INSERT INTO payments(bill_id,mode,amount,ref) VALUES (5,'upi',32500,'UPI-REF-1')")
x("INSERT INTO payments(bill_id,mode,amount,tendered) VALUES (5,'cash',32500,50000)")
expect_ok('split: half UPI + half cash, customer hands Rs 500 for the cash half', "UPDATE bills SET status='posted' WHERE id=5")
expect_eq('split summary: net, paid, tendered, change (paise)', x("SELECT net_total,paid_total,cash_tendered,change_due FROM bill_payment_summary WHERE bill_id=5").fetchone(), (65000,65000,50000,17500))
mk_bill(6,'2005',credit_due=25000,cust='1')
x("INSERT INTO payments(bill_id,mode,amount) VALUES (6,'cash',20000)")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (6,'upi',20000)")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (6,'credit',25000)")
expect_ok('split: cash + UPI + part on credit (customer named)', "UPDATE bills SET status='posted' WHERE id=6")
mk_bill(7,'2006')
x("INSERT INTO payments(bill_id,mode,amount) VALUES (7,'upi',30000)")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (7,'cash',30000)")
expect_fail('split: parts add up to Rs 600, bill is Rs 650', "UPDATE bills SET status='posted' WHERE id=7")
mk_bill(8,'2007',credit_due=0)
x("INSERT INTO payments(bill_id,mode,amount) VALUES (8,'cash',40000)")
x("INSERT INTO payments(bill_id,mode,amount) VALUES (8,'credit',25000)")
expect_fail('split: credit part not declared in credit_due', "UPDATE bills SET status='posted' WHERE id=8")
expect_fail('split: add a payment after the bill is posted', "INSERT INTO payments(bill_id,mode,amount) VALUES (5,'cash',100)")

# --- loyalty: 1 point per Rs 100 paid at billing by a registered customer; reversed in proportion on returns; redeemed only with approval
mk_bill(9,'2008',cust='1')
x("INSERT INTO payments(bill_id,mode,amount) VALUES (9,'cash',65000)")
x("UPDATE bills SET status='posted' WHERE id=9")
x("INSERT INTO sales_returns(id,return_no,return_at,bill_id,refund_mode,refund_amount,taxable,cgst,sgst,cogs,cashier_id) VALUES (11,'SR11','2026-11-04',9,'cash',32500,30952,774,774,25000,2)")
expect_fail('loyalty: more points than Rs 650 earns (7 > 6)', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-03',7,'earned','bills',9)")
expect_fail('loyalty: earned on a bill with no customer', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-03',1,'earned','bills',5)")
expect_fail('loyalty: earned points must be positive', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-03',-1,'earned','bills',9)")
expect_ok('loyalty: 6 points earned on the Rs 650 cash bill', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-03',6,'earned','bills',9)")
expect_fail('loyalty: earned twice for one bill', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-03',1,'earned','bills',9)")
expect_fail('loyalty: Rs 250 of the bill was left on credit, so 5 points is too many', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-03',5,'earned','bills',6)")
expect_ok('loyalty: 4 points on the Rs 400 paid at billing (credit part earns none)', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-03',4,'earned','bills',6)")
expect_fail('loyalty: redeem without approval', "INSERT INTO loyalty_ledger(customer_id,at,points,reason) VALUES (1,'2026-11-04',-3,'redeemed')")
expect_fail('loyalty: redeem more than the balance (11 > 10)', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,approved_by) VALUES (1,'2026-11-04',-11,'redeemed',1)")
expect_ok('loyalty: redeem all 10 points with approval', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id,approved_by) VALUES (1,'2026-11-04',-10,'redeemed','bills',9,1)")
expect_fail('loyalty: reversal must point at a return, not a bill', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-04',-1,'return_reversal','bills',9)")
expect_ok('loyalty: Rs 325 of the Rs 650 bill returned, take back 3 of its 6 points', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-04',-3,'return_reversal','sales_returns',11)")
expect_fail('loyalty: reverse more than the bill earned (4 more, total 7 > 6)', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-04',-4,'return_reversal','sales_returns',11)")
expect_ok('loyalty: reversal may take the balance below zero (points already redeemed)', "INSERT INTO loyalty_ledger(customer_id,at,points,reason,ref_table,ref_id) VALUES (1,'2026-11-04',-3,'return_reversal','sales_returns',11)")
expect_eq('loyalty balance: earned 10, redeemed 10, reversed 6', x("SELECT SUM(points) FROM loyalty_ledger WHERE customer_id=1").fetchone()[0], -6)
expect_fail('loyalty: edit a ledger row', "UPDATE loyalty_ledger SET points=99")
expect_fail('loyalty: delete a ledger row', "DELETE FROM loyalty_ledger")

# --- audit fixes: customer created date and notes, shop identity settings
expect_ok('customer with created date and notes', "INSERT INTO customers(code,name,created_at,notes) VALUES ('C777','Test Cust','2026-11-04','prefers UPI')")
expect_eq('settings: shop identity keys seeded', x("SELECT COUNT(*) FROM settings WHERE key IN ('shop_gstin','shop_address','shop_phone','shop_email','shop_fssai','shop_tagline','alert_email','whatsapp_country_code','currency')").fetchone()[0], 9)

# views
print('unbalanced_entries rows (posted):', x("SELECT COUNT(*) FROM unbalanced_entries WHERE entry_id=1").fetchone()[0])
print('trial balance:', x("SELECT code,debit,credit FROM trial_balance WHERE debit+credit>0").fetchall())
print('stock RICE001 milli:', x("SELECT qty_milli FROM stock_on_hand WHERE sku='RICE001'").fetchone()[0])
print('customer C001 balance (paise):', x("SELECT balance FROM customer_balance").fetchone()[0])
print(f'\n{passed} passed, {failed} failed'); sys.exit(1 if failed else 0)
