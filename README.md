# AxomKart V4 — Modules 1 to 9

FastAPI and SQLite implementation for master data, purchases, stock, opening balances, billing, sales returns and voids,
customer receipts and allocation. The database contract remains the frozen `schema.sql` candidate 6 baseline.

## Requirements
- Python 3.13 (3.15 has no PyYAML wheel on Windows yet)
- Windows PowerShell (commands below) or a compatible shell

## Setup (Windows PowerShell)
```powershell
cd axomkartv4
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## Run the API
```powershell
uvicorn app.main:app --app-dir backend --reload
```
Health check: `GET http://127.0.0.1:8000/api/system/health`.

## Initialize the database with Alembic
The baseline migration executes the supplied root `schema.sql` as raw SQL. It is intentionally not translated into SQLAlchemy table definitions.
```powershell
alembic -c backend\alembic.ini upgrade head
```
The default database file is `backend/data/axomkart.db`. To override it in PowerShell, set `$env:DATABASE_URL = "sqlite:///./backend/data/axomkart.db"` before running the API or Alembic.

## Run tests
```powershell
python -m pytest -q backend/tests -s
```
The frozen schema contract test runs the supplied `test_schema.py` against a fresh temporary SQLite database and requires the exact result `173 passed, 0 failed`. A separate migration test compares all non-Alembic SQLite schema objects produced by the baseline migration against direct application of the frozen `schema.sql`. The standalone `test_schema.py` is deliberately excluded from pytest collection because it is run by the contract test as a script.

## Verify installed versions (new_pc audit)
```powershell
python -m pip freeze
python --version
```
The direct dependencies in `requirements.txt` are pinned to exact versions. Run the test command above after installing from that file and share the complete terminal output plus the version output for the new_pc audit.

## Module 2: master data API
Read-only users (`pin_hash` is never returned); create/read/update/list/deactivate for items, customers and suppliers. No hard deletes. Money is integer paise, quantities integer milli-units; floats are rejected. Business rules stay in `schema.sql`: a violated UNIQUE rule returns 409, any other database rule returns 400 with the database message, bad input returns 422, a missing record returns 404.

Endpoints: `/api/users`, `/api/items`, `/api/customers`, `/api/suppliers` (`GET` list with optional `?active=1|0`, `POST`, `GET /{id}`, `PUT /{id}`, `POST /{id}/deactivate`).

The API reads the database at `backend/data/axomkart.db`. Create it first with the Alembic command above.

## Module 3: purchases, stock, supplier payments
- **Purchases** (`/api/purchases`): create a draft with lines, edit a draft (this clears its review), discard an unposted draft with `DELETE /{id}`, `POST /{id}/review`, `POST /{id}/post`. Discard permanently removes only an unposted draft and its lines; posted purchases return 409 and remain immutable. The server works out line and header amounts (GST exclusive, half-up rounding, paise); the client sends quantity in milli-units and unit cost in paise. Posting runs in one transaction: it adds stock movements (value = taxable amount), creates a batch when a line has an expiry date or batch number (label defaults to the bill number), and posts the journal (Dr Inventory and Input GST; Cr Supplier Payables for a credit purchase, otherwise Cr Cash or Bank/UPI). If anything fails, nothing is saved and the purchase stays a draft.
- **Stock** (`/api/stock`, read-only): quantity, value and weighted-average cost per item; `/api/stock/reconciliation` reports inventory ledger vs stock value and unbalanced journals. It reports only and never blocks.
- **Supplier payments** (`/api/supplier-payments`): one payment, one journal entry (Dr Payables, Cr Cash or Bank/UPI), numbered `SP-1`, `SP-2`, ... Optional allocations to posted credit purchases at creation, or later with `POST /{id}/allocations`.
- **Payables** (`/api/payables`, read-only): supplier balances, outstanding credit purchases with due dates and days overdue, money on account.
- Rules kept in the database: totals must equal lines, review before posting, no duplicate supplier bill, posted purchases immutable, locked periods, stock fractions and negative stock, allocation limits. Error codes: 409 for a UNIQUE clash or "already posted", 400 for any other database rule or bad reference, 422 for bad input, 404 for a missing record.
- App rules added here: a pack item cannot be bought (buy its base item); new purchase drafts cannot use inactive suppliers or items. An item or supplier cannot be deactivated while any draft purchase references it (409); edit, discard with `DELETE /api/purchases/{id}`, or post the draft first. Discarding asks for confirmation in the calling UI before it sends the request. Once posted, deactivation is allowed and stock remains on the inactive item for controlled handling. Reviewers, posters and cashiers must be active users; a non-credit purchase is journalled straight to Cash or Bank/UPI and never touches Supplier Payables.
- Not in this module: opening stock and balances, purchase orders, OCR import, GST set-off. (Purchase returns were added later: see "Purchase returns" below.)

## Module 4: opening position, barcodes, users, V3 workbook import
- **Users**: `POST /api/users` (name, role) and `POST /api/users/{id}/deactivate`. No PIN or login yet. Create the owner first; every review, posting and payment needs an active user id.
- **Barcodes**: `POST /api/items/{id}/barcodes`, `GET /api/items/{id}/barcodes`, `GET /api/barcodes/{barcode}` (finds the item). Barcodes are text, so leading zeros are kept.
- **Opening entry** (`GET/POST /api/opening`): the one entry that starts the books, posted once and only as the first entry (before any stock movement or journal). It takes the opening date, cash, bank, stock lines (item, quantity in milli-units, optional unit cost in paise, defaulting to the item's purchase price; optional batch number and expiry date) and the equity account (`3000` Owner Capital by default, or `9990` Opening Balance Suspense). Customer and supplier opening balances are read from the customers and suppliers themselves, so enter them in the master data first (positive customer balance = they owe us; positive supplier balance = we owe them). The entry debits cash, bank, inventory and receivables, credits payables, and puts the balancing figure in equity. Afterwards `opening_balance` cannot be changed or set on new customers and suppliers (409); record a normal transaction instead. A pack cannot hold opening stock (use its base item), and inactive items cannot receive stock (deactivate them after the opening).
- **V3 workbook import** (`tools\import_v3_workbook.py`): reads Product_Master, Suppliers, Customers, Expiry_Tracking and Opening_Balances from a V3 workbook and loads them through the API. Since C7 it is all-or-nothing and strict: see "Migration import and reconciliation report (prompt-pack C7)" below. A workbook whose Opening_Balances figures do not tie is rejected before anything is written, and a failure part-way leaves the database exactly as it was.

Day-one routine on a new database:
```powershell
.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend        # leave running
# in a second window:
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/users -ContentType 'application/json' -Body '{"name":"Owner","role":"owner"}'
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user-id 1 --equity-account 3000 --dry-run
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user-id 1 --equity-account 3000
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --equity-account 3000 --reconcile      # read-only report
```
Mapping notes: prices are rupees in the sheet and paise in V4; units Kg, g, L, ml and Dozen accept fractions, other units are whole numbers only; GST % becomes basis points (5 -> 500); Opening Stock is valued at the Purchase Price; items listed in Expiry_Tracking get expiry tracking, and their batches are loaded only when the batch quantities add up to the opening stock (otherwise a warning is printed and the stock is loaded without batches).


## Module 5: sales billing core
Endpoints (see `/docs`): `POST /api/bills/preview` (totals before payment, saves nothing), `POST /api/bills` (creates and posts
the bill in one transaction), `GET /api/bills`, `GET /api/bills/{id}`.

Example (Rs 140.00 per kg Toor Dal, 1.104 kg, paid in cash; amounts are paise, quantity is milli-units):
```json
{"cashier_id": 2, "lines": [{"item_id": 1, "qty_milli": 1104}],
 "payments": [{"mode": "cash", "amount": 15500, "tendered": 20000}]}
```
Call the preview first to get the net total (here 15500). A bill needs payments that add up to exactly the net total.
Not in Module 5: offers, loyalty, returns, voids, inter-state (IGST) sales, customer receipts.


## Module 6: sales returns and voids
Endpoints (see `/docs`): `POST /api/returns/preview` (refund shown before handing money, saves nothing), `POST /api/returns`,
`GET /api/returns?bill_id=`, `GET /api/returns/{id}`, `POST /api/bills/{bill_id}/void`.

Example (return 1 of the first bill line, refund by cash, manager 4 approves; ids come from `GET /api/bills/{id}`):
```json
{"bill_id": 1, "cashier_id": 2, "refund_mode": "cash", "approved_by": 4,
 "lines": [{"bill_line_id": 1, "qty_milli": 1000}]}
```
A return always uses the original bill line's saved price, tax and cost. The piece that brings a line fully back takes the
rounding remainder. A void is a posted return of everything not yet returned, plus a void record (reason required).
Approval (`approved_by`, a manager or owner) is required while the setting `require_pin_returns` is Yes; PIN checks are not built yet.
Not in Module 6: customer receipts, inter-state returns.


## Module 7: customer receipts and allocation
Endpoints (see `/docs`): `POST /api/customer-receipts`, `GET /api/customer-receipts?customer_id=`,
`GET /api/customer-receipts/{id}`, `POST /api/customer-receipts/{id}/allocations`,
`GET /api/customer-receipts/outstanding`, `GET /api/customer-receipts/unallocated`, and
`GET /api/receivables/balances`, `/api/receivables/balances/{customer_id}`.

A receipt records cash, UPI, card or bank money received from a customer and posts Dr Cash/Bank, Cr Customer
Receivables (1200). It may be allocated immediately to posted credit bills or left on account and allocated later.
The frozen schema enforces customer matching and allocation limits. Receipt and allocation rows are immutable.
Receivable readouts compare the `customer_balance` view with the posted 1200 ledger balance; differences are reported,
not used to block a receipt. `GET /api/bills/{id}` includes returned and returnable quantity per bill line.

## Purchase returns (prompt-pack C3, backend only)
Endpoints (see `/docs`): `POST /api/purchase-returns`, `GET /api/purchase-returns?purchase_id=&supplier_id=`,
`GET /api/purchase-returns/{id}`. A return is created already posted, in one transaction. There are no update, delete or
preview routes (PUT/PATCH/DELETE return 405), and no screen yet.

Example (send back 1 unit of the first line of purchase 7; the supplier refunds in cash; ids come from `GET /api/purchases/7`):
```json
{"purchase_id": 7, "cashier_id": 2, "settlement_mode": "cash", "reason": "Damaged",
 "lines": [{"purchase_line_id": 12, "qty_milli": 1000}]}
```
Accepted rules (owner decisions, 2026-11-10; details in `docs/spec.md` section 13):
- Only a posted purchase can be returned. A return uses the purchase line's saved taxable, CGST, SGST and IGST (never the item
  master), in the same proportion as the quantity, rounded half-up to the paisa; the piece that brings a line fully back takes the
  exact remainder, and a line can never be returned more than once over (quantity or amount).
- Stock leaves at the item's weighted-average cost, from the batch the purchase created. Journal: Dr the settlement account for the
  return total; Cr Inventory (average cost), Cr Input CGST/SGST/IGST; the difference between the saved supplier refund value
  (taxable) and the inventory value goes to 5700 Purchase Price Variance (credit if we get back more than the stock was carried at,
  debit if less).
- Settlement mode is the method the supplier actually uses to settle, not how the purchase was paid. `cash`, `upi` and `bank` are
  allowed on any posted purchase (so a fully paid credit purchase is returned with a cash/UPI/bank refund). `credit_adjust`
  (Dr Supplier Payables) is allowed only on a credit purchase and only up to the amount still outstanding on that same purchase.
- A return that would take item stock or batch stock below zero is refused (HTTP 400); there is no negative-stock override.
- Any active user who is not a viewer may record a return; there is no separate approver.

Known limitations (frozen schema, owner-accepted):
- **Immutability is enforced at the API boundary only.** There are no update/delete routes for posted purchase returns, but the
  schema has no triggers on `purchase_returns` / `purchase_return_lines`, so direct SQLite SQL can still edit or delete those rows.
  The over-return limit and header-equals-lines check are also application-level only. This is not database-level immutability.
- **No supplier credit note against a cash/UPI/bank purchase, and no supplier-level credit beyond a purchase's outstanding amount.**
  The schema has no place to record them. Settle such returns with `cash`, `upi` or `bank`.
- A cash/UPI/bank refund on a credit purchase does not reduce what is still owed on it. If part of the purchase is unpaid, use
  `credit_adjust` for that part.
- **No idempotency key.** Retrying a partial return request can create a second return, bounded by the quantity still left on the line.
- Not in this milestone: stock adjustments, purchase screens, purchase orders.

Status: implemented; full suite passed (213 passed, 0 failed) and schema guard passed (173 passed, 0 failed) on 2026-11-11. Released as `c3-purchase-returns`.

## Browser app (first cashier screen)
Start the API with the command above and open http://127.0.0.1:8000/. The browser screen supports product search, bill preview and confirmation, cash/UPI/card/credit/other payments, customer receipts, optional allocation to one open bill, and customer balance readouts. The cashier is selected from active users. The screen does not add login/PIN security; use it only on a trusted shop computer while authentication is pending.
The Data setup screen adds and deactivates products, customers and suppliers. Pack items require a base item and pack quantity; changing a pack size uses a new SKU.

The setup forms now match the everyday Product_Master, Customers and Suppliers fields. Customer IDs are generated as C001-style codes and supplier IDs as SUP001-style codes when left blank; caller-supplied codes remain supported for workbook imports. Product SKUs are suggested from the product name, checked against existing SKUs, and remain editable. Opening stock and opening receivable/payable balances belong to the initial opening/import workflow. The UI supports deactivation but not reactivation yet.


## Module status

- Module 8: cashier and receipts UI, introduced at commit 8e8f5d4; it has no release tag.
- Module 9: workbook-aligned item, customer and supplier setup UI/API, tagged `module-9` at 602f56f after independent review.
- Module 9.1: draft purchase discard, post/discard race protection, and stronger concurrency coverage; follow-up release tag.
- Purchase returns (prompt-pack C3): backend only, no UI; accounting rules accepted by the owner 2026-11-10; 213 tests and 173 schema checks passed; tagged `c3-purchase-returns`.
- C5 stock adjustments, wastage, batches and expiry: backend and Stock & expiry UI; 269 tests and 173 schema checks passed; tagged `c5-stock-adjustments`.
- C6 daily close, period lock, GST set-off/payment, year close and cash movements: backend only; 353 tests and 173 schema checks passed; tagged `c6-accounting-close`.
- C7 migration import and reconciliation report: backend and tool only; independently verified on Python 3.13.17 with 500 tests passed and 173 schema checks passed; tagged `c7-migration-reconciliation`.

The frozen SQL baseline is schema.sql, SHA256 35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1, at tag schema-v1-frozen (commit f924769). The planned schema-freeze-1 tag was not created. The business specification remains a draft; the SQL baseline's freeze does not mean all business rules are frozen.

## Stock adjustments, wastage, batches and expiry (prompt-pack C5, owner-approved 2026-11-12)
Endpoints (see `/docs`): `POST /api/stock-adjustments` (header `Idempotency-Key` required), `GET /api/stock-adjustments`,
`GET /api/stock-adjustments/{id}`, `GET /api/batches?item_id=&include_empty=0|1`, `GET /api/batches/expiry?days=30`.
There are no update or delete routes; the stock movements and journal are immutable in the schema. UI: **Stock & expiry**
(expiry list, "Write off" shortcut, adjustment/wastage form) and a batch picker on the sales bill.

- One request is one document (`SA-n`): all lines, their stock movements and one journal entry are posted in a single
  transaction. Any failure saves nothing, not even the document number or the idempotency key.
- Only an active **owner or manager** can post (`user_id`); cashier and viewer get 403, unknown or inactive users 400.
  There is no PIN yet (`require_pin_stock_adj` is not enforced) and no negative-stock override.
- A reduction below zero is refused, at item level and, when a batch is named, at batch level. For an item that tracks expiry,
  an increase must name a batch, and a reduction with no batch can only take stock that is not in any batch.
  A batch must belong to the adjusted item. Packs are adjusted through their base item. Inactive items can be reduced, not increased.
- Quantities are integer milli-units (signed; zero is refused); items without `allow_fraction` take whole units only.
- **Batches from adjustments.** A line may carry `new_batch: {batch_no, expiry_date}` to create the batch that receives added stock
  (not together with `batch_id`; not on a reduction). Kind `batch_assign` moves stock that is in no batch into a batch (an existing
  `batch_id` or a `new_batch`): one movement out of the unbatched stock and one into the batch, same quantity and a proportional
  share of the item's value, so item quantity and value are unchanged and no journal is posted. This is the recovery path for
  opening stock of an item that tracks expiry, and it needs no schema change. Packs are moved through their base item.
- Accounting (owner-accepted): decrease or wastage Dr 5600 / Cr 1100 at weighted-average cost; increase Dr 1100 / Cr 5600 at
  the current weighted-average cost, or the master `cost_price` only when there is no stock to average (stock on hand that carries
  zero value is added at zero value; a negative carrying value is refused, 409); no journal when the value is zero;
  taking an item to zero removes the exact remaining value. Wastage and shrinkage share account 5600 (the only suitable account);
  they differ in the movement `reason` (`wastage` / `adjustment`) and `adjustment_reason`.
- The accounting period lock is checked for every adjustment, including zero-value ones that post no journal.
- Duplicates: the same `Idempotency-Key` with the same request returns the first result (HTTP 200, header
  `Idempotent-Replay: true`) and posts nothing; the same key with a different request is rejected (409). The key is stored in
  `idempotency_keys` in the same transaction as the posting.
- Expiry reporting is derived from `batch_stock`: expired = expiry date before today (IST); a batch expiring today can still be sold.
  `GET /api/batches/expiry?days=0` lists only expired batches; `days=N` also lists batches expiring within N days, including today.
- **Selling expiry-tracked items requires a batch** (bills and previews): either named (`batch_id`) or chosen by the server with
  `auto_batch: true` on the line (earliest expiry first, expired and empty batches skipped, one bill line per batch used, never
  stock that is in no batch). A line with neither, or with both, is refused; so is an unknown, wrong-item or expired batch or one
  that holds less than the bill needs (counting all lines of the bill, also for a manager override). A pack of a tracked base item
  is sold from the base item's batches, in whole packs. The cashier screen makes no default: the cashier must choose a batch or earliest-expiry-first before the bill can be reviewed.
  A line that is split is priced once and its amounts are shared out by quantity, so the split lines add up exactly to the unsplit line.
- An item that does **not** track expiry still sells without a batch, but not while one of its batches holds expired stock: write
  that stock off first, or sell from a named unexpired batch.
- **Approval is not authenticated.** `user_id` is trusted; until login and PIN (M3) exist the owner/manager check is a control for a
  trusted local setup, not real approval. Treat M3 as a prerequisite for go-live.

C5 verification: 269 tests passed; the standalone frozen-schema guard passed 173 checks. The schema hash remains unchanged.

## Daily close, period lock, GST, year close, drawings and deposits (prompt-pack C6, backend only, owner-approved 2026-11-12)

Endpoints (posting ones need an `Idempotency-Key` header): `POST/GET /api/day-close`, `POST/GET /api/cash-movements` (owner_drawing, bank_deposit), `GET /api/period-lock` and `POST /api/period-lock/advance` (forward only, no reopen), `POST/GET /api/gst/setoffs`, `POST /api/gst/setoffs/{period_end}/corrections`, `POST/GET /api/gst/payments`, `POST/GET /api/fy-close`. There is no login or PIN until M3: user ids are unverified claims. See spec section 15.


C6 operating note: day close records the counted cash and variance but does not advance the period lock. Reconcile the close, then advance the lock separately to prevent later backdated postings. The lock advances only forward to a date before today; there is no reopen route until M3.

C6 verification on the complete source package: 353 tests passed, 0 failed (one Starlette/AnyIO deprecation warning) on Python 3.13.17; the standalone frozen-schema guard passed 173 checks. `schema.sql` remains unchanged at SHA-256 `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`.

## Migration import and reconciliation report (prompt-pack C7)

Prompt-pack requirement: "Opening stock and balances must tie to the ledger." V3.5.27 stays the live system until V4 passes this reconciliation and the acceptance tests. Use dummy data only when testing; keep real customer, supplier, GSTIN, phone, PIN and workbook data out of prompts.

**Status: PASS — independently audited and verified from a clean extraction on 2026-11-13.** See "C7 verification".

### What was added (no schema, migration, dependency or accepted-rule change)
| Piece | What it does |
|---|---|
| `POST /api/migration/import` | Loads suppliers, customers, items, barcodes and the opening entry in **one** `BEGIN IMMEDIATE` transaction, reconciles the posted ledger with the workbook figures, and commits only if everything ties. |
| `GET /api/reconciliation/opening` | Read-only report of the posted opening entry per account, current ledger balances (information only) and integrity checks. |
| `POST /api/reconciliation/opening` | Same report plus a comparison of workbook figures sent in the body. `POST` only carries the figures; nothing is written. |
| `tools\import_v3_workbook.py` | Strict parsing, one atomic request, `--equity-account` always explicit, `--reconcile` for the read-only report. |

Existing checks are reused, not duplicated: `/api/stock/reconciliation` (inventory ledger against stock value) and `/api/receivables/balances` logic (`customer_balance` against the 1200 ledger) are called by the report. The one new ledger check is per-supplier 2000 ledger against `supplier_balance`.

### What the report compares
- **Workbook against the `opening` journal entry**, per account and per side (debit and credit separately): cash 1000, bank 1010, inventory 1100, customer receivables 1200, supplier payables 2000, and the equity account selected for the import (3000 Owner Capital or 9990 Opening Balance Suspense). Optional per-customer, per-supplier and per-item (quantity in milli-units and value in paise) lists are compared one by one.
- **Current ledger balances** are shown separately as information only. They move with every sale, so they are never compared with opening figures.
- **Integrity checks** that need no workbook: inventory ledger against stock value and unbalanced entries; customer balances against the 1200 ledger; supplier balances against the 2000 ledger; the opening entry balanced, each party's master opening balance equal to its opening journal line, and opening stock movements equal to the 1100 line.
- A difference is **reported, never corrected**. V4 posts no adjustment entry to force a tie. Each differing row says what to correct.

### Import rules and safety limits
1. **All-or-nothing.** The import is one transaction. Any failure, including a mismatch found after posting, rolls back masters, stock movements, batches and journal together. The normal recovery is to fix the cause and run the import again; deleting the database is not needed.
2. **Blocked before any write on a mismatch.** The workbook's Opening_Balances rows are compared with what V4 would post (cash and bank from the debit column, inventory as quantity x purchase price rounded half-up to the paisa per line, receivables and payables from the Customers and Suppliers sheets, the balancing figure in the chosen equity account). Any difference returns HTTP 422 with the problems and the account-by-account report. There is no override. Do not "fix" it by editing the figure V4 computes; correct the workbook.
3. **Equity account is explicit.** `--equity-account 3000` or `9990`; it is never inferred from the workbook. The workbook's row for the selected account must equal the balancing figure. A figure on the other equity account, or on any account V4's opening entry does not post (for example 1201), is a mismatch, as is a credit on cash or bank.
4. **Target must be empty.** The database must have no items, customers, suppliers, barcodes, batches, stock movements or journal entries, and the opening entry must not be posted (409 otherwise, nothing changed).
5. **Strict parsing.** Rows are referenced by sheet and row number. Errors (nothing loaded): non-numeric cells, NaN or absurdly large values, negative prices, stock, reorder levels or balances on the Opening_Balances sheet, GST outside 0-100, more than 3 decimals in a quantity, fractional stock on a whole-number unit, duplicate account rows, a missing Opening_Balances sheet, batches for an unknown SKU, duplicate batches, missing or invalid batch numbers and expiry dates, non-positive batch quantities, and data hidden below a blank row. Fractions of a paisa are rounded half-up with a warning, and the sheet figures must then match the rounded result.
6. **Batch totals** that do not add up to the opening stock stay a warning: the stock is loaded without batches (as before). The report does not treat this as a money difference.
7. **Money and quantities** are integer paise and integer milli-units end to end; the import request contains no floats.
8. **Master data duplication.** The import inserts masters with the same columns and database rules as the existing endpoints but does not call them (they commit one row at a time). The existing master-data endpoints are unchanged. This duplication is an accepted maintenance risk (owner-confirmed): a future change to master-data insert columns or defaults must be mirrored in `migration_import.py`; the C7 importer tests and the Module 4 regression tests cover it.

### Interpretations decided by the owner (2026-11-13)
Workbook figures are compared with the opening entry, not with current balances; the equity account is never inferred; a mismatch blocks the import with no override; the import is all-or-nothing; customer-advance (credit 1200) and supplier-debit (debit 2000) balances keep the existing sign handling and are tested in both directions.

### Known limits
No authentication yet (M3). The report and import are API and tool only; there is no screen. The mismatch block also applies to the equity row: a workbook whose equity figure is not the balancing figure is rejected (owner-confirmed 2026-11-13). A workbook with no row for an account is treated as zero for that account, so it is reported as a mismatch if V4 would post a non-zero amount there (owner-confirmed). Batch totals that do not match opening stock keep the Module 4 behaviour: a warning, with the stock loaded unbatched. Follow-up: move that tracked stock into batches with a C5 `batch_assign` stock adjustment before it is sold or expires.

### C7 verification
The first package had one test expectation failure (HTTP 405 expected where the static mount at `/` returns 404); delivery2 corrected this by checking route methods directly. Independently run from a clean extraction on Python 3.13.17: `python -m pytest -q backend/tests -s` — 500 passed, 0 failed, one Starlette/AnyIO deprecation warning. Standalone frozen-schema guard: 173 passed, 0 failed. `schema.sql` SHA-256 remains `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`.
