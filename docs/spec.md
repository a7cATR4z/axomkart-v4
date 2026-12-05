# AxomKart V4 Specification (DRAFT 1, for owner review)

Status: draft and not frozen as a business-rules document. schema.sql is a separate frozen SQL baseline; the remaining section 10 items still need review.
Reference system: V3.5.27 (stays live until V4 passes reconciliation).
Priority order: stability, correctness, simplicity, usability, automation, extra features.

How each rule below is marked:
- **[code]** read by Claude in the V3.5.27 Apps Script or workbook.
- **[doc]** taken from the V4 architecture document or V3.5.27 notes; not re-verified in code.
- **[decision]** a V4 choice made now.
- **[assumption]** not found in V3.5.27; needs the owner's confirmation.

## 1. Files and naming

- schema.sql (database), test_schema.py (standalone guard: 173 checks passed on 2026-11-10), this spec.md. The pytest wrapper and current suite are counted separately.
- Table names follow the tested v0_2 file, not the earlier 37-table draft. [decision] Reason: its 46 triggers and tests depend on these names. The API may still use `/api/sales`; the table is `bills`.

| Earlier draft | Schema name |
|---|---|
| sales, sale_items | bills, bill_lines |
| products | items |
| receipts | customer_receipts |

## 2. Number formats (never float)

- Money: integer paise. Rate: integer basis points (5% = 500). Quantity: integer milli-units (1.5 kg = 1500). [decision]
- Dates: ISO text, Asia/Kolkata. Business dates are local dates.
- Python `Decimal` with one explicit rounding function for all calculations. The rounding method must be written once and tested. [doc]

## 3. Sales

1. GST is inclusive or exclusive per bill (`tax_mode`). Tax is calculated per line, rounded to 2 decimals (paise). CGST and SGST split; IGST for inter-state. [code/doc]
2. Bill-level round-off is applied on the invoice and never changes the saved line tax. Settings `round_bills_to_rupee` and `round_noncash_too`. [doc]
3. `net_total = taxable + cgst + sgst + igst + round_off`; `line_total = taxable + tax`. Enforced by the database.
4. A credit payment needs a customer. Enforced by the database.
5. A payment link is not proof of payment. [doc]
6. Cost per line is saved at sale time (`unit_cost`, `cogs`) and never recalculated. [doc]
7. Packs: an item can be a pack of a base item (`base_item_id`, `base_units_milli`). Stock is held on the base item; selling one pack consumes `base_units_milli` of it. A pack cannot be its own base. [code: V3.5.27 FAILs a base that is itself or missing]
   - [assumption] V4 also forbids a pack of a pack. V3.5.27 does not check for chains.

## 4. Discounts and offers (the rule the owner asked for) [decision]

**One final payable amount.** All discounts and offers are applied before payment. The screen shows the final payable total (`net_total`) before the cashier takes payment. Then:

- The default paid amount is `net_total`.
- The receipt, bill record, journal and cash/UPI/credit ledgers all use `net_total`.
- The database refuses to post a bill unless the payment rows add up to exactly `net_total` (tested with the case "paid = full pre-offer amount, net is lower").
- Change is only cash handed over beyond the cash amount: `change = payments.tendered - payments.amount` (cash rows only). It is never a leftover from the pre-discount total.

**Offer matching** (V3.5.27 `applyOffersToPos_`) [code]:

- An offer is active only if Active = Yes and today is within its start and end dates.
- Types: `ITEM_PCT`, `BUY_X_GET_Y`, `BILL_PCT`, `BILL_AMT`.
- Bill offers apply only when the bill's gross total reaches the offer's `min_bill`. `BILL_AMT` is converted to a percent of the gross total, capped at 100%.
- `BUY_X_GET_Y` counts the item's total quantity across all lines: free units = floor(total / (buy + free)) x free, expressed as a percent of that quantity.
- For each line, the best percent among item offers and the best bill offer wins. Offers do not stack with each other.
- An offer replaces the line's manual discount only if it is larger. Otherwise the manual discount stays.
- Percent is capped at 100 and rounded to 2 decimals.

**How V4 stores it:** `bill_lines.discount` is the total discount in paise. If an offer won, `offer_id` is set and `offer_discount = discount`. If the manual discount won, `offer_id` is empty and `offer_discount = 0`. The database refuses stacking.

**Where the discount goes (checked in the V3.5.29 POS sheet formulas)** [code]: the discount is a percent taken off each line before GST is worked out.
- Exclusive mode: line value = qty x price x (1 - discount %); CGST and SGST are then calculated on that reduced value.
- Inclusive mode: the discount comes off the tax-inclusive price, and the tax inside the reduced price is then extracted. Either way GST is charged on the value after discount, not on the original value.
- Bill-level offers (`BILL_PCT`, `BILL_AMT`) are converted to a percent and spread over the lines, so they follow the same order.
- V4 keeps this order. Under the GST law, a discount given at the time of supply and shown on the invoice reduces the taxable value; a discount given later needs separate conditions. Confirm with a CA or accountant before go-live. [not tax advice]

## 4b. Split payments (new in V4) [decision]

V3.5.27 and V3.5.28 take one payment mode and one Amount Paid per bill; a Credit bill must have Amount Paid = 0. [code] V4 allows one bill to be paid in parts.

- A bill has one or more `payments` rows, one per mode (cash, UPI, card, other, credit). The database requires the rows to add up to exactly `net_total` before posting.
- A credit part needs a named customer, and `bills.credit_due` must equal the credit rows. Both are enforced.
- `tendered` is stored only on cash rows. Example: Rs 650 bill, Rs 325 UPI + Rs 325 cash, customer hands Rs 500 for the cash part: change = Rs 175.
- Cash drawer, daily closing and the journal use the payment amounts (not the tendered amount), with Cash and Bank/UPI debited separately.
- Payments cannot be added, edited or deleted after the bill is posted.
- A refund on a split-paid bill uses one refund mode chosen by the cashier, as V3.5.27 does. [assumption] Split refunds are not built.

## 5. Returns, voids, purchases

1. A sales return cannot exceed the quantity sold less earlier returns. Enforced by the database. The final partial return absorbs rounding remainder so returns reconcile to the original line. [doc]
2. A return uses the original line's saved price and tax, never the current product master. [doc]
2a. A return on a customer bill originally paid in cash may use `credit_adjust`; the resulting negative customer balance is a customer advance and must reconcile to the 1200 ledger. [owner decision, 2026-11-21]
3. **A void is a posted return** that brings the bill's returned quantity back to its sold quantity, plus a row in `bill_voids` with who, approver, reason and amount. This matches V3.5.27, which posts `VD-<invoice>-n` returns and a Void_Log row. [code]
   - The database refuses a void whose return is open, belongs to another bill, has the wrong amount, has no reason, or does not cover the full bill.
   - [assumption] Voiding a bill that already had partial returns is allowed, as long as total returned equals total sold.
   - **Retry protection (owner decision, 2026-12-05; recorded in `docs/IGST_SLICE_A_OWNER_DECISION_2026-12-05.md`):** `POST /api/returns` and `POST /api/bills/{bill_id}/void` require an `Idempotency-Key` header of 1–200 characters. The posting, audit response snapshot and key commit atomically without a schema change. An exact retry by the same authenticated actor returns the saved response with HTTP 200 and `Idempotent-Replay: true`; reusing the key with a different request, actor, endpoint or void bill id returns 409. Actor authentication and the existing non-viewer permission rule run before replay. For a new request, the bill must exist before approver standing/PIN checks. Approver status and PIN are checked only for first execution, so a committed retry remains recoverable if the approver later becomes inactive or changes PIN. The browser persists the key and PIN-free request body in the current tab's session storage; only the original authenticated actor may use the saved-action retry. An approver PIN is requested in a masked field only if the retry is refused because the action has not yet been committed. Keep the original tab's recovery data until the outcome is known; closing the tab or clearing session storage removes that recovery copy.
4. Purchases are draft until reviewed and then posted; totals must equal their lines; a supplier bill number cannot repeat for the same supplier. Posted purchases are immutable. A purchase return uses the original purchase line's saved tax. [doc]
5. Cost method: weighted average. New average = (old value + received value) / (old qty + received qty). [doc]

## 6. Stock

- Stock is the sum of `stock_movements`, never a typed number. Movements cannot be edited or deleted.
- Negative stock is blocked, except with manager override up to `max_negative_milli`. [code via v0_2 test]
- Fractions only for items with `allow_fraction`. Expired batches block sales; expiring-soon batches warn. [doc]

## 7. Accounting

- Chart of accounts is the existing one (v0_2 seed). It should be reviewed with the shop's accountant before go-live. [doc]
- Every posted journal entry balances to the paisa, has two or more lines, and cannot be edited or deleted; corrections are reversals. One journal per source document. Period lock blocks posting on or before the lock date.
- Customer balances must equal account 1200, supplier balances account 2000, inventory valuation account 1100. These are reconciliation checks run by the app. [doc]
- Opening balances are posted as a journal entry with source type `opening`, plus opening stock movements and customer/supplier opening balances. There is no separate opening table. [decision]

## 8. Optional features kept in the schema [decision]

Owner uses these, so the tables exist now; the code is built last.

| Feature | Tables | Note |
|---|---|---|
| Loyalty | `loyalty_ledger`, settings `loyalty_paise_per_point` = 10000, `loyalty_point_value_paise` = 100 | See section 8b. |
| Purchase orders | `purchase_orders`, `purchase_order_lines` | Status list (`open`, `sent`, `received`, `cancelled`) is [assumption]. |
| Dues follow-up | `dues_followups` | Append-only log. |
| Supplier-bill aliases | `purchase_aliases` | Only useful once purchase import exists; V4 starts with manual purchase entry. |

### 8b. Loyalty rules (owner's answer, 03-11-2026) [decision]

- A registered customer earns 1 point per Rs 100 spent (floor of `net_total` / Rs 100), on a posted bill. One earning row per bill. Enforced by the database, including the rate cap and that the bill belongs to that customer.
- Returns take points back. The database allows reversals only up to what the bill earned.
  - **Decided by the owner:** reverse in proportion to the amount returned (Rs 325 returned = 3 of 6 points).
  - A reversal may take the balance below zero if the points were already redeemed; the customer then earns it back.
- Redemption needs a manager or cashier approver recorded on the row, and cannot exceed the balance. Enforced by the database.
- Value of a point: Rs 1 (`loyalty_point_value_paise` = 100). [decision] This makes the scheme 1% back.
- Ledger rows are append-only.
- **Not built:** how redeemed points reduce the bill (as a discount before GST or as a payment after it) and how points are booked in the accounts. This is a tax and accounting question for the accountant, so no code for it yet.
- **Credit sales** [decision]: points are earned only on the part paid at billing; the part left on credit earns none (so a customer cannot earn and redeem points on money they have not paid). Enforced by the database. Revisit when receipt allocations exist.

## 9. Owner's answers (03-11-2026)

1. Purchase order statuses: `open`, `sent`, `received`, `cancelled`. Accepted.
2. Loyalty: see section 8b. Proportional reversal on returns confirmed.
3. Voids after a partial return: allowed if the returns together bring the whole bill back. Accepted.
4. Packs of packs: not allowed. Accepted.
5. Discount rounding: per line to the paisa. Accepted.
6. Chart of accounts: no accountant yet. Use the existing chart as a placeholder during development; review and change it before real transactions go live. Accepted.

## 10. Still to do before a freeze

- The line arithmetic (unit price x quantity - discount = taxable, tax-inclusive and exclusive) is checked by the app and tests, not by the database.
- Candidate 6 includes `customer_receipts`, `receipt_allocations`, `bill_outstanding` and `customer_unallocated`; Module 7 implements their API and posting rules without changing the frozen schema.
- GST set-off figures and journals are recorded, not calculated, by the database.
- Mobile and offline bills: only `device_bill_id` exists.
- V3.5.28 (Perishable flag, expiry batch made from each purchase with the supplier bill number as batch) is not yet mapped: `items.track_expiry` and `item_batches` are the likely homes; confirm after the offers-fix build.
- Daily closing, year-end roll-forward and the migration import need their own rules. (Daily close and year close: section 15. Migration import and reconciliation: section 16.)
- A full V3.5.27 audit against this schema has not been run. Do that before tagging a freeze.

## 11. Git

The SQL baseline is tagged schema-v1-frozen at commit f924769. The planned schema-freeze-1 tag was not created. The business specification remains a draft; keep its open items visible and do not describe it as frozen.


## 12. Current implementation and Module 9 owner decisions (2026-11-10)

The business specification remains a draft. The SQL schema is a separate frozen baseline: tag schema-v1-frozen, commit f924769, SHA256 35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1. The planned schema-freeze-1 tag does not exist. Module 8 has no release tag. Module 9 is tagged `module-9` at 602f56f.

- Module 8: cashier and receipts interface.
- Module 9: workbook-aligned item, customer and supplier setup. Customer and supplier codes are suggested automatically when blank; product SKU suggestions remain editable.
- After any operational history, API updates reject changes to sku, unit, allow_fraction, track_expiry, base_item_id and base_units_milli with HTTP 409. History includes stock movements (including opening stock), sales and purchase lines, sales and purchase return lines, and batches. A base item's history check also includes its pack SKUs. A pack-size or unit change after history requires a new SKU.
- A base item cannot be deactivated while it has active packs. An item may be deactivated with stock remaining; the stock ledger is preserved and /api/stock continues to report quantity and value.
- Inactive customers cannot be used for new bills, but can receive payments against their balance. Inactive suppliers with payables can still be paid.
- Purchase deactivation rule [decision]: an item or supplier cannot be deactivated while any draft purchase references it (HTTP 409). Edit, discard an unposted draft, or post it first; after posting, deactivation is allowed, and the ledger/stock remain available for controlled handling. `DELETE /api/purchases/{id}` physically removes only a draft and its lines; posted purchases are refused with HTTP 409. The calling UI must ask for confirmation before discard.

These decisions do not change schema.sql.

## 13. Purchase returns (prompt-pack C3): accepted rules and frozen-schema limitations (2026-11-10)

Built (backend only; schema unchanged, hash unchanged): `POST/GET /api/purchase-returns`. There are no update or delete routes.

Rules accepted by the owner [decision]:

1. **Cost at which stock leaves.** Weighted-average cost (value on hand x qty out / qty on hand; the last unit out takes exactly what
   is left). The difference between the saved supplier refund value (the return's taxable amount) and the inventory value taken out
   is posted to account 5700 Purchase Price Variance: credit when the supplier refunds more than the stock was carried at, debit when less.
2. **Settlement mode** is the method the supplier actually uses to refund or settle. `cash`, `upi` and `bank` are permitted on any posted
   purchase regardless of its original payment mode; a fully paid credit purchase may be returned with a cash/UPI/bank refund.
   (`card` is not a settlement mode in the schema.) `credit_adjust` is permitted only on a credit purchase.
3. **Credit adjust limit.** `credit_adjust` is capped at the amount still outstanding on that same purchase (total - allocated payments -
   earlier credit adjusts). This keeps the schema's allocation limit true.
4. **Approval.** No separate approver for now: any active user who is not a viewer may record a return (the table has no approver column).
5. **Tax and amounts.** The saved purchase-line taxable, CGST, SGST and IGST are used (never the item master). A partial return is the saved
   amount x qty / purchased qty, rounded half-up per component; the return that brings the line fully back takes the exact remainder.
6. **Negative stock.** A return that would take item stock or batch stock below zero is refused. No negative-stock override applies to returns.
7. **Date.** A return is dated now (IST), cannot be backdated, and is blocked by the period lock.
8. **Reason** is optional (the column allows null).

Known limitations under the frozen schema (owner-accepted; no schema workaround is invented):

- **Immutability is enforced at the API boundary only.** No API route updates or deletes a posted purchase return, but `purchase_returns` and
  `purchase_return_lines` have no triggers, so direct SQLite SQL can still edit or delete their rows. The over-return limit and
  header-equals-lines check are likewise application-level. This is not database-level immutability.
- **Supplier credit note against a cash/UPI/bank purchase, and excess supplier-level credit, are not supported.** `credit_adjust` only reduces
  the outstanding amount of one credit purchase, and `purchase_outstanding` lists credit purchases only. Settle those returns by cash, UPI or bank.
- A cash/UPI/bank refund on a credit purchase does not change its outstanding payable (Supplier Payables is not touched). That is correct for a
  fully paid purchase; for a partly unpaid one, use `credit_adjust` for the unpaid part.
- **Purchase-return retry protection:** creation requires an `Idempotency-Key` and stores it atomically with the posted return using the existing `idempotency_keys` and audit-log tables; no schema change is needed. Repeating the same key, authenticated user and request replays the saved response without another stock or journal posting (HTTP 200 with `Idempotent-Replay: true`). Reusing a key for a different request or user returns HTTP 409. A distinct key is a distinct return action and is still bounded by the remaining quantity. The browser retains pending keys in the current tab's session storage so an unchanged request can be retried after a reload. If that storage is cleared or unavailable, the operator must check Posted purchase returns before re-entering a request with an unclear outcome.
- **Supplier payment retry limits:** creation requires an idempotency key and replays the response snapshot saved at creation. If allocations are added later, a replay still returns that original snapshot; fetch the payment detail for current allocations. The browser keeps a pending key in memory only, so a page reload loses it. After an unclear response followed by a reload, check the supplier payment list before re-entering the payment; a new key cannot deduplicate against the earlier request.

## 14. Stock adjustments, wastage, batches and expiry (prompt-pack C5): owner decisions and limits (2026-11-12)
Owner-approved 2026-11-12 after audit. Implemented and verified against the frozen schema; authentication was a go-live prerequisite and is addressed by M3 (section 17, awaiting audit).

1. Only an active owner or manager can approve and post a stock adjustment. 2. A reduction below zero is refused; C5 has no
negative-stock override. 3. Sales from expired batches are blocked on the server. 4. Accounting: decrease and wastage Dr 5600 / Cr 1100 at
weighted-average cost; increase Dr 1100 / Cr 5600 at current weighted-average cost (master cost price when no stock); no journal at
zero value; the exact remaining value leaves when stock reaches zero. 5. For an expiry-tracked item a sale must name a valid batch or ask for earliest-expiry-first (`auto_batch`), which the server turns into
one line per batch. An item that does not track expiry may not be sold without a batch while a batch of it holds expired stock.
6. Duplicate posting is prevented with `idempotency_keys`, inside the posting transaction.

Limits with the frozen schema:
- There is no adjustment header table, so a document is the set of stock movements sharing `ref_table='stock_adjustment'` and `ref_id`.
  Who approved is the posting user on the movements and journal; there is no separate approver field.
- Wastage and shrinkage share account 5600; they are told apart only by `reason` and `adjustment_reason`.
- An adjustment line can create a batch (`new_batch`), and kind `batch_assign` moves unbatched stock into a batch at the item's
  average value with no journal (no schema change).
- An increase is valued at the average cost; the master price only when no stock is on hand; zero carrying value stays zero and a
  negative carrying value is refused.
- Since M3 the acting user is the logged-in user and a second approver is verified by their own PIN (section 17); before M3 the owner/manager check trusted a `user_id` in the request.
- Immutability of movements and journals is enforced by the schema triggers; idempotency rows are not protected from edits by a trigger.
- Tracked items whose stock has no batch (for example loaded in the opening entry without batch numbers) cannot be sold until the
  stock is moved into a batch with a `batch_assign` adjustment.
- The sales screen keeps one line per item; with automatic batch choice the server splits it across batches. A cashier who picks one
  batch by hand cannot split that line by hand.

## 15. Daily close, period lock, GST set-off/payment, year close, drawings/deposits (prompt-pack C6): owner decisions and limits (2026-11-12)

Owner rules: (1) expected cash = posted Cash 1000 ledger through the business date; counted cash and the difference go through Cash Over/Short 5800 (over = Dr 1000 Cr 5800, short = reverse; zero posts nothing). (2) GST set-off figures are entered from the accountant's approved figures; no allocation order is coded. (3) Year close moves net income/expense to Retained Earnings 3100; balance-sheet balances carry forward.

Decisions A-F below were confirmed by the owner in chat and are recorded as owner-approved on 2026-11-12.

- A: the period lock only moves forward, to a date before today; there is no reopen route (M3 now provides authenticated approval, but no reopen was added); advancing is refused while a draft purchase is dated inside the range, and past the end of a financial year that has not been closed.
- B: a successful year close also locks through that year's last day, in the same transaction.
- C: owner/manager approval is required only when the absolute cash variance is strictly greater than settings.cash_variance_pin_threshold (matching the V3 workbook), and for every repeat close of a date; since M3 the approver is verified (the logged-in owner or manager approving as themselves, or another person's own PIN) and it is recorded as `verified_by_login_or_pin`.
- D: roles are owner/manager/cashier for day close, owner/manager for GST set-off, correction and payment and for lock advance, owner only for year close.
- E: financial years run 1 April to 31 March (label 2026-27) and close in order; net_sales = 4000 + 4100, cogs = 5000, expenses = every other Expense account, net_profit = all income less all expense (it includes 4900 round-off).
- F: an earlier date cannot be closed once a later date has been closed.
- Cash movements: owner drawings are owner only; bank deposits and bank withdrawals are owner or manager. Bank withdrawals post Dr 1000 Cash / Cr 1010 Bank and have no bank-balance floor; owner drawings and deposits retain the cash floor.

GST set-off journal: Dr 2100/2101/2102 (ledger output through period_end, cleared in full), Cr 1201/1202/1203 (credit used), Cr 2200 (sum of payable). Refused unless output = credit used + payable, credit used <= input balance, payable per head <= that head's output. The credit-to-liability matrix is not stored. Correction (latest set-off only, period unlocked, reason required): reverse journal + replacement journal + in-place update of the single gst_setoffs row + audit_log row (old and new figures); refused if GST Payable would fall below payments already made. Owner drawings (Dr 3200 Cr 1000, owner only) and bank deposits (Dr 1010 Cr 1000, owner/manager) are dated today and cannot exceed ledger cash. Bank withdrawals (Dr 1000 Cr 1010, owner/manager) are dated today and have no bank-balance floor; owner capital contributions are not built.

Operational rule: a day close records the counted cash and variance but does not advance the period lock. After reconciling the close, an owner or manager must advance the lock separately to prevent later backdated postings. The lock advances only forward, to a date before today; there is no reopen route.

Known limits: no reopen; no manual-journal route, so a ledger/accountant difference cannot be reconciled in the app; the gst_setoffs row keeps no history of its own (journal chain + audit_log); the trial_balance view is cumulative, so a P&L for a closed year must exclude source_type 'fy_close'; no C6 screen.

## 16. Migration import and reconciliation (prompt-pack C7): owner decisions and limits (2026-11-13)

Requirement: opening stock and balances must tie to the ledger. V3.5.27 remains the live system until V4 passes reconciliation and acceptance tests.

1. **What is compared.** The workbook's opening figures are compared with the posted `opening` journal entry (not with current balances), by account and by side: cash 1000, bank 1010, inventory 1100, customer receivables 1200, supplier payables 2000, GST accounts 1201–1203, 2100–2102 and 2200, and the selected equity account (3000 or 9990). Current ledger balances are shown separately as information only and are never compared with opening figures after trading has started. [owner decision]
2. **Equity.** The equity account is an explicit choice for the import and is never inferred from the workbook. The workbook's figure for that account is compared with what was posted; any difference is reported and no adjustment is created. [owner decision]
3. **Mismatch blocks.** A mismatch between the Opening_Balances sheet and what V4 would post blocks the import before any write (HTTP 422), with an explanation of what to correct and no override. [owner decision] This includes the equity row, a credit on cash or bank, a figure on the non-selected equity account, and a figure on any account the opening entry does not post. Opening GST balances use only the fixed account fields; arbitrary account codes are not accepted as GST balances.
4. **All-or-nothing.** Masters and the opening entry are loaded in one transaction and the posted ledger is reconciled with the workbook before commit; a failure at any point rolls everything back. [owner decision]
5. **Signs.** Customer advance (credit on 1200) and supplier debit balance (debit on 2000) keep the opening-entry sign handling and are reported per party. [owner decision]
6. **Arithmetic.** Money is integer paise and quantities are integer milli-units. A stock line is valued at quantity x purchase price / 1000, rounded half-up to the paisa per line (the opening entry's rule). A workbook that ignores that rounding shows as a difference and is not absorbed.
7. **Reuse.** The report reuses the inventory reconciliation (ledger 1100 against stock value, unbalanced entries) and the customer receivables ledger check; it adds the supplier payables ledger check and the opening-entry checks.
8. **Target.** The import requires a database with no master data, no stock movements and no journal entries.
9. **Absent account row.** A workbook with no row for an account counts as zero for account comparison; if V4 would post a non-zero amount there, the difference is reported and blocks the import. For GST verification specifically, all seven GST account rows must be present (including explicit zero rows); a missing GST row cannot attest a zero opening GST position. [owner decision]
10. **Batch totals.** Batch quantities that do not add up to the opening stock keep the Module 4 behaviour: a warning, and the stock loads without batches. Required follow-up: move that stock into batches with a C5 `batch_assign` adjustment before it is sold or expires. [owner decision]
11. **Maintenance risk.** The atomic import repeats the master-data insert columns and defaults instead of calling the row-by-row endpoints; changes to those columns must be mirrored in `migration_import.py`. Accepted; covered by the C7 importer and Module 4 regression tests. [owner decision]

12. **Opening GST position.** `POST /api/opening` accepts `gst_opening.status` as `verified` or `unresolved`. Posting an opening or migration import requires an active owner or manager. A verified position requires strict integer paise for all seven fields, including explicit zeros: input CGST/SGST/IGST (debit to 1201–1203), output CGST/SGST/IGST (credit to 2100–2102), and combined GST payable (credit to 2200). Each amount is capped at 100,000,000,000 paise, matching the per-head maximum accepted by C6. An omitted status is recorded as unresolved, never as verified zero. GST balances are in the same atomic opening journal and equity remains the balancing line; the V3 importer treats a complete set of seven GST account rows as verified, including a complete set of explicit zeros. Both debit and credit cells must be explicit numbers for every GST row (use zero for zero). If any GST row is nonzero but the set is incomplete, the import is refused. If the set is absent or an incomplete set contains only zero rows, the opening remains unresolved and the importer warns. [owner decision]
13. **GST settlement gate.** If an opening entry exists but its GST status is unresolved or missing (including a legacy opening predating this field), C6 set-off, correction and payment return 409 before posting. The settings status must agree with the status marker in the opening journal memo; an absent or inconsistent marker fails closed as unresolved. To correct an unresolved opening, restore a pre-opening backup and post/import a verified position. When no opening entry exists, C6 set-off and payment remain available in a fresh database. Opening reconciliation must show unresolved GST as not compared, never as zero or as a complete tie; its API response has `complete=false`, and clients must check `complete` as well as `ok`. The CLI exits 4 for such an incomplete comparison. This does not block an otherwise valid unresolved migration import. [owner decision]
14. **Opening and migration authority.** Only an active owner or manager may post the opening entry or run the V3 migration import. [owner decision]
15. **Limits.** Account 2200 is combined, so its opening balance does not preserve a payable split by GST head. Opening ledger balances do not recreate invoice-level tax history or establish ITC eligibility, tax treatment, unpaid-invoice rules or return-period treatment. Do not enter the same invoice through both a detailed purchase and opening balances. [owner decision]

Known limits: no screen; no manual-journal route, so a difference can only be fixed by correcting the workbook (or, after trading, by normal transactions); batch totals that do not match opening stock load without batches and are a warning; an equity figure that is not the balancing figure is a mismatch and blocks the import (owner-confirmed, decisions 2 and 3). Module status: PASS, independently verified from a clean extraction on Python 3.13.17 on 2026-11-13: full suite 500 passed, 0 failed (one Starlette/AnyIO deprecation warning); standalone frozen-schema guard 173 passed, 0 failed; schema hash unchanged. Released as `c7-migration-reconciliation`.

## 17. Users, roles and PIN authentication (prompt-pack M3): owner decisions and limits (2026-11-13)

Status: PASS; independently audited from a clean extraction on Python 3.13.17 (655 passed, 0 failed; one Starlette/AnyIO deprecation warning; standalone schema guard 173 passed, 0 failed). Released as `m3-authentication`. Schema remains frozen at SHA-256 `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`.

1. **First owner and reset.** Local command-line tool only; no HTTP bootstrap endpoint exists. It may create the first owner or set an existing owner's PIN while no user has a PIN, then refuses. A separate explicit emergency reset/unlock needs local machine access. [owner decision]
2. **PIN.** Six digits per user; obvious sequences and repeated digits are refused. Only a versioned, salted hash is stored (PBKDF2-HMAC-SHA256, 600,000 iterations, over an HMAC with a secret key kept outside the database). The 600,000-iteration floor is unconditional in a normal app run: no environment variable, setting or request can lower it, a weaker stored hash never verifies, and only the test suite can lower it (in-process, only while pytest is loaded). [owner decision]
3. **Lockout.** Five consecutive failures lock the user for 15 minutes; applies to login and approver PIN checks; a correct PIN resets the count; sessions stay active during a lock. Successful logins, lockouts, PIN changes or resets and logouts are audited; each failed attempt is not. [owner decision]
4. **Auth state.** Namespaced `auth:` rows in `settings` hold sessions (hash of the token only) and lockouts; no API exposes them. The key file is gitignored and is required backup material for C8: restoring the database without it must not be presented as a successful restore, and the system says so (503, health `auth` field). [owner decision]
5. **Sessions.** 30 minutes idle, 12 hours absolute; logout, deactivation, PIN reset or change and owner "sign everyone out" revoke sessions. Sessions and lockouts survive a restart. [owner decision]
6. **Network.** Loopback only (`127.0.0.1`); plain HTTP; LAN access would need HTTPS as separate work. Cookie: `HttpOnly`, `SameSite=Strict`, no `Secure`. CSRF: required `X-AxomKart-Request` header plus an Origin check; only loopback host names are served. [owner decision]
7. **Approvals.** Existing approval rules are preserved. A logged-in owner or manager approves as themselves; a different approver is verified by their own PIN (`approver_pin`) and must match `approved_by` / `override_by`. [owner decision]
8. **Request identity.** `cashier_id`, `user_id`, `closed_by`, `voided_by` and similar fields are removed from requests and rejected with 422; persisted actors come from the authenticated principal. Approval ids remain only where required. [owner decision]
9. **Roles.** Authentication is required on protected APIs; existing role rules are preserved except opening and migration posting, which require an active owner or manager. User creation, deactivation, PIN reset and unlock are owner-only. Any other role change needs a separate decision. [owner decision]
10. **Login screen.** A name picker showing active names only; no ids or roles before login. Cashier identity comes from the session. [owner decision]
11. **Last owner.** The server refuses (409) to deactivate the last active owner, whoever asks; the local emergency reset remains the recovery path for a forgotten or locked owner PIN. [owner decision, 2026-11-14]

Known limits: 6-digit PINs are weak against an attacker who holds both the database and the key file; a per-user lock can be triggered by anyone who can reach the server; no forced PIN change at first login (no column); no HTTPS/LAN support; no per-address rate limiting; sessions live in `settings` rows rather than a dedicated table.

## 18. Read-only reports (prompt-pack M4)

`GET /api/stock`, `GET /api/receivables/balances`, and `GET /api/payables/balances` expose the existing stock valuation, customer balance and supplier balance views. `GET /api/reports/trial-balance` exposes `code`, `name`, `type`, `debit`, `credit` and `net` directly from the frozen `trial_balance` view, ordered by account code. All require authentication; existing read access is not narrowed by role. They are GET-only and do not write business data. The trial-balance route adds no Python-side account math. These operational views are not GST filing reports.

## 19. Printable sales copies (prompt-pack M6)

`GET /api/bills/{id}/print?format=80mm|a5` returns printable HTML for an 80 mm slip or A5 sales copy and requires the existing authenticated session. It renders only the saved bill response fields: invoice number/date, customer ID or walk-in label, cashier ID, product and HSN, quantity and returned item unit, saved unit price/discount/taxable/tax/line totals, saved header totals, and saved payment/tender/change values. `GET /api/bills/{id}` adds the item's unit as a display field and a `voided` boolean derived from `bill_voids`; the latter adds one read query per bill response. Neither changes saved sale data. The item unit is protected from edits through the application after item history exists, but it is not snapshotted on the bill line or protected against direct SQL edits. A voided bill cannot be printed; a returned bill shows either a full-return or return-recorded notice, each affected product line shows its returned quantity, and the total is labelled as the original bill total. Print requests are read-only. The UI offers both formats after a successful sale.

The footer identifies AxomKart and includes “E. & O.E.” as a courtesy phrase; it is not asserted to be legally required. These are operational sales copies, not a claim of a GST-compliant tax invoice. The current saved-bill API does not provide customer name/address or a shop legal profile, and no statutory invoice compliance review is included. The 80 mm page rule uses the printer driver's paper size; A5 content is constrained to the page's 128 mm printable width. On 2026-11-19, the owner confirmed the A5 copy printed on a Canon MF3010, a partial-return A5 reprint displayed the correct return quantity and original total, and a voided-bill print request showed the readable refusal page. The 80 mm printer remains untested. See `M6_RECEIPTS_VERIFICATION_2026-11-18.md` for audit and verification status.
