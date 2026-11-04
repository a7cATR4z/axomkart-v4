# Schema audit against V3.5.34 (first pass, structure only)

Date: 04-11-2026. Compared `schema.sql` (candidate 3) with the V3.5.34 workbook: headers of 19 data sheets, the Settings rows, and the sheet list. Earlier I also read the V3.5.27 to V3.5.29 Apps Script for offers, voids, loyalty and discount order.

**This is a structural audit.** It checks that the data the workbook keeps has a home in the schema. It does not yet check calculations (GST rounding, cost, returns, journal postings) line by line. That is the next pass, and it needs your V3.5.34 test results.

## Mapped, no change needed

| Workbook sheet | Schema |
|---|---|
| Product_Master (incl. Base SKU, pack size, Perishable) | `items` (Perishable = `track_expiry`), `item_barcodes` |
| Suppliers | `suppliers` |
| Sales (24 columns) | `bills`, `bill_lines`, `payments` |
| Sales_Returns (incl. loyalty points) | `sales_returns`, `sales_return_lines` |
| Purchases, Purchase_Returns | `purchases`, `purchase_lines`, `purchase_returns` |
| Customer_Payments, Supplier_Payments, Expenses | `customer_receipts`, `supplier_payments`, `expenses` |
| Stock_Adjustments, Negative_Stock_Log | `stock_movements` (reason, approver) |
| Expiry_Tracking (batch, expiry, qty, status) | `item_batches` plus stock movements per batch (qty and status are derived) |
| Offers, Loyalty | `offers`, `loyalty_ledger` |
| Journal, Opening_Balances, FY_Log | `journal_entries`, `journal_lines`, opening journal entry, `fy_close` |
| Daily_Close | `day_close` |
| Audit_Log | `audit_log` |

## Fixed in this version

1. `customers`: added `created_at` and `notes` (workbook has Created On and Notes).
2. `settings`: added shop identity keys (tagline, address, phone, email, GSTIN, FSSAI), alert email, WhatsApp country code and currency. Two new tests.

## Report sheets: no table, build as views or queries (module M4)

Cash_Book, GST_Summary, GST_Monthly, GST_HSN_Summary, Customer_Ledger, Supplier_Ledger, Customer_Aging, Supplier_Aging, Stock, Reorder_Suggestions, Product_Profit, ABC_Analysis, Revenue_Trends, P&L, P&L_Simple, Trial_Balance, Balance_Sheet, Account_Summary, General_Ledger, Dashboard, Accounting_Dashboard, Khata_Statement, Daily_Closing (the workbook keeps only 92 days; V4 reads `day_close` and `payments`). Seven views exist now; the rest come later.

## Not in the schema yet, decisions for you

| Item | What the workbook does | My suggestion |
|---|---|---|
| `Customers.Status` | A status column; I haven't checked its allowed values | Keep `active` (yes/no) unless you use more than two states |
| WhatsApp_Receipts | Log of messages sent | Add an append-only `whatsapp_log` only if you want a send history in V4 |
| GSTR2B_Recon | Compares purchases with supplier GSTR-2B data | Defer. Needs a table for imported GSTR-2B lines; add it when you start using it |
| Mobile_Bills, Sales_Staging | Queue for bills entered on the phone and posted later | Defer. V4 works over the shop network and has `device_bill_id` for later |
| Units sheet | Unit kinds and rules for typing quantities (such as 750g becoming 0.75 kg) | Input rule for the app, not stored data; goes in the spec |
| Purchase_Staging: Paper Bill Total, Total Override | Checks on the OCR import | Stays inside `staging_json` for now |
| ERPNext_Export, Barcode_Labels | Export and print sheets | Features, not data |

## Security note from the audit

Settings holds the Manager PIN as a plain cell. In V4 PINs live only as salted hashes in `users`, never in `settings`.

## Next audit passes

1. Calculation pass: rebuild the GST, round-off, cost, return and journal examples from your own test results and run them through V4's numbers.
2. Journal posting rules per transaction type (sale, return, purchase, receipt, expense, adjustment, GST payment).
3. Re-check against the final V3.5.x after the workbook freeze.
