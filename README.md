# AxomKart V4 — Retail and Accounts

FastAPI and SQLite implementation for master data, purchases, stock, opening balances, billing, sales returns and voids,
customer receipts and allocation. The database contract remains the frozen `schema.sql` candidate 6 baseline.

## Public-source status

AxomKart V4 is published here as a source snapshot. This repository does not claim GST filing readiness, production readiness,
or independently validated operational parity. Review and test the snapshot for the intended environment before use.

The source is licensed under the GNU Affero General Public License v3.0; see [`LICENSE`](LICENSE).

## Requirements
- Python 3.13 (3.15 has no PyYAML wheel on Windows yet)
- Windows PowerShell (commands below) or a compatible shell

For a separate synthetic-data test installation, see [`TEST_BUILD_INSTALL.md`](TEST_BUILD_INSTALL.md). This is a source setup guide, not an MSI/EXE installer.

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
uvicorn app.main:app --app-dir backend --host 127.0.0.1 --reload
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

## Read-only reports (prompt-pack M4)
- `GET /api/stock` exposes item quantity and weighted-average value from the stock valuation view.
- `GET /api/receivables/balances` and `GET /api/payables/balances` expose customer and supplier balances from their schema views.
- `GET /api/reports/trial-balance` exposes every account's posted debit, credit and net from the `trial_balance` view, ordered by account code.
- All four routes require a logged-in user and do not write business records. The trial-balance route is read-only SQL over the frozen view; it adds no accounting calculations. These are operational reports, not GST filing reports.

## Expenses and Profit & Loss
- `POST/GET /api/expenses`, `POST /api/expenses/{expense_id}/reversal`, and `GET /api/reports/profit-and-loss` provide journal-backed operating expenses and an inclusive date-range P&L. Owner and manager roles can post expenses and read the expense list/P&L; only the owner can reverse a full expense.
- The immutable journal is the sole source of expense records. The legacy `expenses` table remains unused; do not write to it. P&L is derived from posted journals and excludes `opening` and `fy_close` entries. It is an operational ledger report, not a tax statement.
- An unchanged expense request reuses its pending idempotency key after an uncertain response; confirmed success clears it so a new expense receives a fresh key.

## Verify installed versions (new_pc audit)
```powershell
python -m pip freeze
python --version
```
The direct dependencies in `requirements.txt` are pinned to exact versions. Run the test command above after installing from that file and share the complete terminal output plus the version output for the new_pc audit.

## Module 2: master data API
Read-only users (`pin_hash` is never returned); create/read/update/list/deactivate/reactivate for items, customers and suppliers. Deactivation and reactivation require a logged-in user but are not restricted by role. Reactivation changes only the `active` flag; item packs must be reactivated after their base item. No hard deletes. Money is integer paise, quantities integer milli-units; floats are rejected. Business rules stay in `schema.sql`: a violated UNIQUE rule returns 409, any other database rule returns 400 with the database message, bad input returns 422, a missing record returns 404.

Endpoints: `/api/users`, `/api/items`, `/api/customers`, `/api/suppliers` (`GET` list with optional `?active=1|0`, `POST`, `GET /{id}`, `PUT /{id}`, `POST /{id}/deactivate`, `POST /{id}/reactivate`). Customers also have `GET /api/customers/{id}/locks` (read-only: `has_bills`, `locked_fields`). Deactivation/reactivation return 404 for a missing record. Reactivating an item pack before its inactive base item returns 409; reactivating an already-active record is a no-op and returns the unchanged record. Once a customer has any bill (including a voided one), `PUT` returns 409 for a GSTIN change, and for a customer with a GSTIN also for a name or address change; create a new customer code for a changed GSTIN.

The API reads the database at `backend/data/axomkart.db`. Create it first with the Alembic command above.

## Module 3: purchases, stock, supplier payments
- **Purchases** (`/api/purchases`): create a draft with lines, edit a draft (this clears its review), discard an unposted draft with `DELETE /{id}`, `POST /{id}/review`, `POST /{id}/post`. Discard permanently removes only an unposted draft and its lines; posted purchases return 409 and remain immutable. The server works out line and header amounts (GST exclusive, half-up rounding, paise); the client sends quantity in milli-units and unit cost in paise. Posting runs in one transaction: it adds stock movements (value = taxable amount), creates a batch when a line has an expiry date or batch number (label defaults to the bill number), and posts the journal (Dr Inventory and Input GST; Cr Supplier Payables for a credit purchase, otherwise Cr Cash or Bank/UPI). If anything fails, nothing is saved and the purchase stays a draft.
- **Stock** (`/api/stock`, read-only): quantity, value and weighted-average cost per item; `/api/stock/reconciliation` reports inventory ledger vs stock value and unbalanced journals. It reports only and never blocks.
- **Supplier payments** (`/api/supplier-payments`): one payment, one journal entry (Dr Payables, Cr Cash or Bank/UPI), numbered `SP-1`, `SP-2`, ... Creation requires an `Idempotency-Key`; retrying the same request replays the create-time response snapshot, including allocations made at creation. The browser keeps the pending key in memory, so a page reload loses it; after an unclear response and reload, check the payment list before re-entering. Optional allocations can be made at creation or later with `POST /{id}/allocations`; the allocation endpoint is unchanged and its unique `(payment_id, purchase_id)` constraint rejects duplicate pair allocations. Viewers cannot post payments or allocations.
- **Payables** (`/api/payables`, read-only): supplier balances, outstanding credit purchases with due dates and days overdue, money on account.
- Rules kept in the database: totals must equal lines, review before posting, no duplicate supplier bill, posted purchases immutable, locked periods, stock fractions and negative stock, allocation limits. Error codes: 409 for a UNIQUE clash or "already posted", 400 for any other database rule or bad reference, 422 for bad input, 404 for a missing record.
- App rules added here: a pack item cannot be bought (buy its base item); new purchase drafts cannot use inactive suppliers or items. An item or supplier cannot be deactivated while any draft purchase references it (409); edit, discard with `DELETE /api/purchases/{id}`, or post the draft first. Discarding asks for confirmation in the calling UI before it sends the request. Once posted, deactivation is allowed and stock remains on the inactive item for controlled handling. Reviewers, posters and cashiers must be active users; a non-credit purchase is journalled straight to Cash or Bank/UPI and never touches Supplier Payables.
- Not in this module: opening stock and balances, purchase orders, OCR import, GST set-off. (Purchase returns were added later: see "Purchase returns" below.)

## Module 4: opening position, barcodes, users, V3 workbook import
- **Users**: owner-only `POST /api/users` (name, role, optional 6-digit PIN), `POST /api/users/{id}/deactivate`, `POST /api/users/{id}/pin` and `POST /api/users/{id}/unlock`; any logged-in user may list users. Since M3 every `/api` route except the health check and the login routes needs a login (see "Authentication (M3)" below). The first owner is created with the local tool, not over HTTP.
- **Barcodes**: `POST /api/items/{id}/barcodes`, `GET /api/items/{id}/barcodes`, `GET /api/barcodes/{barcode}` (finds the item). Barcodes are text, so leading zeros are kept.
- **Opening entry** (`GET/POST /api/opening`): the one entry that starts the books, posted once and only as the first entry (before any stock movement or journal). Posting the opening or running a migration import requires an active owner or manager. It takes the opening date, cash, bank, stock lines (item, quantity in milli-units, optional unit cost in paise, defaulting to the item's purchase price; optional batch number and expiry date) and the equity account (`3000` Owner Capital by default, or `9990` Opening Balance Suspense). Customer and supplier opening balances are read from the customers and suppliers themselves, so enter them in the master data first (positive customer balance = they owe us; positive supplier balance = we owe them). Optional `gst_opening` records a verified opening position in paise by existing accounts 1201–1203, 2100–2102 and 2200; a verified position must provide every head, including explicit zeros, and each head is capped at 1,000,000,000 rupees (100,000,000,000 paise). If omitted, the opening is recorded as GST-unresolved, not zero. Reconciliation reports unresolved GST as **not compared**, with no implied zero; non-GST figures may still tie. An unresolved opening blocks C6 GST set-off, correction and payment; restore a pre-opening backup and repost/import a verified position to resolve it. With no opening entry (a fresh database), C6 settlement remains available as before. Account 2200 is combined and does not preserve payable-by-head detail. The status setting must agree with the opening journal memo marker before C6 trusts it. The entry posts all supplied balances in one journal and puts the balancing figure in equity. Afterwards `opening_balance` cannot be changed or set on new customers and suppliers (409); record a normal transaction instead. A pack cannot hold opening stock (use its base item), and inactive items cannot receive stock (deactivate them after the opening).
- **V3 workbook import** (`tools\import_v3_workbook.py`): reads Product_Master, Suppliers, Customers, Expiry_Tracking and Opening_Balances from a V3 workbook and loads them through the API. Since C7 it is all-or-nothing and strict: see "Migration import and reconciliation report (prompt-pack C7)" below. A workbook whose Opening_Balances figures do not tie is rejected before anything is written, and a failure part-way leaves the database exactly as it was.

Day-one routine on a new database:
```powershell
.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head
.\.venv\Scripts\python.exe tools\m3_auth_admin.py setup-owner --name Owner     # once: first owner and PIN (hidden prompt)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1        # leave running
# in a second window:
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --equity-account 3000 --dry-run
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user Owner --equity-account 3000     # asks for the PIN
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --equity-account 3000 --reconcile      # read-only report
```
Mapping notes: prices are rupees in the sheet and paise in V4; units Kg, g, L, ml and Dozen accept fractions, other units are whole numbers only; GST % becomes basis points (5 -> 500); Opening Stock is valued at the Purchase Price; items listed in Expiry_Tracking get expiry tracking, and their batches are loaded only when the batch quantities add up to the opening stock (otherwise a warning is printed and the stock is loaded without batches).


## Module 5: sales billing core
Endpoints (see `/docs`): `POST /api/bills/preview` (totals before payment, saves nothing), `POST /api/bills` (creates and posts
the bill in one transaction), `GET /api/bills`, `GET /api/bills/{id}`.

Example (Rs 140.00 per kg Toor Dal, 1.104 kg, paid in cash; amounts are paise, quantity is milli-units):
```json
{"lines": [{"item_id": 1, "qty_milli": 1104}],
 "payments": [{"mode": "cash", "amount": 15500, "tendered": 20000}]}
```
Call the preview first to get the net total (here 15500). A bill needs payments that add up to exactly the net total.
A bill whose customer GSTIN is from another state (prefix not equal to setting `shop_gst_state_code`, default 18) or cannot be read is refused (400) unless an active owner or manager approves through `place_of_supply_approved_by` (with `approver_pin` when the approver is not the person billing; an owner or manager billing approves as themselves; use one approver when a discount approval is also needed). The preview returns `place_of_supply_check`. Approved bills write one `bill_gstin_other_state_approved` audit row. Tax stays CGST + SGST; V4 never calculates IGST by itself.

`POST /api/bills` requires an `Idempotency-Key`. Repeating the same sale payload with that key returns the original saved bill snapshot; a changed payload with the same key returns 409. The cashier screen keeps the key for retries until success, but a page reload loses it, so check Bill history before re-entering after an unclear response.
Each first-post sale also writes one `audit_log` row (`action='sale'`) containing the saved response snapshot; an idempotent replay returns that snapshot without adding another audit row.
Not in Module 5: offers, loyalty, returns, voids, inter-state (IGST) sales, customer receipts.


## Module 6: sales returns and voids
Endpoints (see `/docs`): `POST /api/returns/preview` (refund shown before handing money, saves nothing), `POST /api/returns`,
`GET /api/returns?bill_id=`, `GET /api/returns/{id}`, `POST /api/bills/{bill_id}/void`.

Example (return 1 of the first bill line, refund by cash, manager 4 approves; ids come from `GET /api/bills/{id}`):
```json
{"bill_id": 1, "refund_mode": "cash", "approved_by": 4, "approver_pin": "<their own PIN>",
 "lines": [{"bill_line_id": 1, "qty_milli": 1000}]}
```
A return always uses the original bill line's saved price, tax and cost. The piece that brings a line fully back takes the
rounding remainder. A void is a posted return of everything not yet returned, plus a void record (reason required).
Approval (`approved_by`, a manager or owner) is required while the setting `require_pin_returns` is Yes. Since M3 the approver is verified: the logged-in manager or owner approves as themselves, or another manager or owner supplies their own PIN as `approver_pin`.
Not in Module 6: customer receipts, inter-state returns.


## Module 7: customer receipts and allocation
Endpoints (see `/docs`): `POST /api/customer-receipts`, `GET /api/customer-receipts?customer_id=`,
`GET /api/customer-receipts/{id}`, `POST /api/customer-receipts/{id}/allocations`,
`GET /api/customer-receipts/outstanding`, `GET /api/customer-receipts/unallocated`, and
`GET /api/receivables/balances`, `/api/receivables/balances/{customer_id}`.

A receipt records cash, UPI, card or bank money received from a customer and posts Dr Cash/Bank, Cr Customer
Receivables (1200). At a new credit sale, available on-account receipts are automatically allocated oldest first,
up to that bill's credit due. Older open bills can be settled from Receipts & khata → Recent receipts → View / allocate.
Allocations are settlement records only; they do not create another receipt or move cash/bank. The frozen schema
enforces customer matching and allocation limits. Receipt and allocation rows are immutable.
Receivable readouts compare the `customer_balance` view with the posted 1200 ledger balance; differences are reported,
not used to block a receipt. `GET /api/bills/{id}` includes returned and returnable quantity per bill line.

## Purchase returns (prompt-pack C3; screen added later)
Endpoints (see `/docs`): `POST /api/purchase-returns` (requires `Idempotency-Key`), `GET /api/purchase-returns?purchase_id=&supplier_id=`,
`GET /api/purchase-returns/{id}`. A return is created already posted, in one transaction. There are no update, delete or
preview routes (PUT/PATCH/DELETE return 405). `GET /api/purchase-returns/{id}/debit-note` returns a printable debit note for a posted
return. The create request requires a unique `Idempotency-Key` of 1–200 characters. Reuse it only for an exact retry of the same
request and authenticated user; the saved response replays with HTTP 200 and `Idempotent-Replay: true`. A different request or user
with that key gets HTTP 409. The browser screen is described under "Screen" below.

Example (send back 1 unit of the first line of purchase 7; the supplier refunds in cash; ids come from `GET /api/purchases/7`;
send the JSON body with a unique `Idempotency-Key` header, such as `purchase-return-7-001`):
```json
{"purchase_id": 7, "settlement_mode": "cash", "reason": "Damaged",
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

Screen (Purchases > Purchase returns tab). It lists posted returns, newest first, with a **Print debit note** button per row (opens
the server-rendered note in a new tab), and has a **Record purchase return** form:
- Pick a posted supplier bill. Each line shows purchased, already returned (read from the earlier returns' details) and available
  quantity, and a fully returned line cannot be entered. Whole-unit items accept whole numbers only.
- The browser sends only line ids and quantities, a settlement mode and an optional reason. It does no tax, total or stock arithmetic;
  the server calculates every amount from the saved bill and shows the posted total afterwards.
- **Settlement must be chosen**; nothing is preselected, because cash, UPI and bank post a real cash or bank movement. Credit adjust
  is offered only for a credit bill that still has a balance, and the hint says a cash/UPI/bank refund does not reduce what is owed.
- **Retry-safe posting:** the screen sends an idempotency key and keeps it in this tab's session storage for the same request. If a
  response is lost, resubmitting the unchanged details replays the first result instead of posting a second return. A changed body
  with the same key is refused (HTTP 409); a new return requires a new submission/key.
- The server's refusal (over-return, insufficient stock, period lock, viewer role) is shown as "not posted". If the connection is lost
  after submit, the screen says it could not confirm, refreshes the list and retains the key so the same request can be retried safely. The
  reason and settlement are cleared after a successful post.
- The screen does not hide the form from viewers; the server refuses them.
- Tests: `frontend/tests/purchase-returns-ui.test.cjs`. A manual browser check on disposable data is still recommended.

Known limitations (frozen schema, owner-accepted):
- **Immutability is enforced at the API boundary only.** There are no update/delete routes for posted purchase returns, but the
  schema has no triggers on `purchase_returns` / `purchase_return_lines`, so direct SQLite SQL can still edit or delete those rows.
  The over-return limit and header-equals-lines check are also application-level only. This is not database-level immutability.
- **No supplier credit note against a cash/UPI/bank purchase, and no supplier-level credit beyond a purchase's outstanding amount.**
  The schema has no place to record them. Settle such returns with `cash`, `upi` or `bank`.
- A cash/UPI/bank refund on a credit purchase does not reduce what is still owed on it. If part of the purchase is unpaid, use
  `credit_adjust` for that part.
- **The server can only deduplicate requests that reuse the same idempotency key.** The browser retains pending return keys in the
  current tab's session storage. If that storage is cleared or the operator moves to a different browser/tab session, inspect Posted
  purchase returns before re-entering a return whose outcome was unclear.
- Not part of the C3 backend milestone: stock adjustments, purchase screens (added later, see "Screen"), purchase orders.

Status: implemented; full suite passed (213 passed, 0 failed) and schema guard passed (173 passed, 0 failed) on 2026-11-11. Released as `c3-purchase-returns`.

## Browser app (first cashier screen)
Start the API with the command above and open http://127.0.0.1:8000/. The browser screen supports product search, bill preview and confirmation, cash/UPI/card/credit/other payments, customer receipts, optional allocation to one open bill, and customer balance readouts. Since M3 the screen opens with a login (pick your name, type your 6-digit PIN), shows who is logged in, has a Log out button, and records every sale, receipt and stock adjustment against the logged-in user; the cashier is no longer chosen on the screen. Use it only on the shop computer, on 127.0.0.1.
The Data setup screen adds, deactivates and reactivates products, customers and suppliers. Pack items require a base item and pack quantity; changing a pack size uses a new SKU.

**Sales receipts and return notes (prompt-pack M6):** after a sale is saved, the screen offers an 80 mm print slip and an A5 print copy. Receipts use saved bill values; the browser does no tax or total calculation. A voided bill is refused. Full and partial returns are labelled distinctly. Credit and debit notes render from saved return records. All are operational copies, not GST tax invoices. The receipt endpoint passed independent re-audit; credit/debit note routes were independently reviewed, fixes and rendering/content regression tests were applied, and verification is recorded in the candidate manifest. Owner-confirmed Till-PC checks include A5 printing on a Canon MF3010, partial-return reprint, and readable void-print refusal. The 80 mm printer remains untested.

**Sales return and void retry safety:** `POST /api/returns` and `POST /api/bills/{bill_id}/void` require an `Idempotency-Key` header (1–200 characters). The key is stored atomically with the posting. An exact retry by the same signed-in user returns the original response with HTTP 200 and `Idempotent-Replay: true`; a different request, actor or bill using the key returns HTTP 409. The browser saves the pending key and PIN-free request in the current tab's session storage. If the response is unclear, open bill history and check the return/void status first. If the action is absent, only the signed-in user who started it can use the saved-action retry shown in bill detail. An approver PIN is requested in a masked field only if an uncommitted retry needs approval. Keep the original tab/session data until the outcome is known; closing the tab or clearing session storage removes this recovery copy.

The setup forms now match the everyday Product_Master, Customers and Suppliers fields. Customer IDs are generated as C001-style codes and supplier IDs as SUP001-style codes when left blank; caller-supplied codes remain supported for workbook imports. Product SKUs are suggested from the product name, checked against existing SKUs, and remain editable. Opening stock and opening receivable/payable balances belong to the initial opening/import workflow. The UI supports deactivation and reactivation; use **Show inactive** to find archived records. Inactive rows offer Reactivate, and items that are packs must be restored after their base item.


## Module status

- Module 8: cashier and receipts UI; included in the combined candidate tag `combined-test-candidate-2026-11-21`.
- Module 9: workbook-aligned item, customer and supplier setup UI/API, tagged `module-9` at `602f56f` after independent review.
- Module 9.1: draft purchase discard and post/discard race protection; see the later combined candidate history for the current version.
- Prompt-pack M4 operational reports: authenticated trial-balance endpoint over the frozen view; independently audited PASS.
- Combined candidate (`combined-test-candidate-2026-11-21`): receipts and return notes, company profile, day-close UI, appearance/theme, and stock/purchases UI. Day close independently passed; stock/purchases and credit/debit note routes were audited with fixes applied; appearance/theme is not independently audited.
- **Out-of-state buyer GSTIN warning (2026-11-29): commit `1c25195`, tag `out-of-state-gstin-2026-11-29`.** GST invoice step 2. Codex Windows run: frontend **105 passed**; backend **1,168 passed, 1 skipped**; schema contract **173 passed, 0 failed**; schema hash unchanged. Independent audit: PASS.
- **Customer tax-identity lock (2026-11-28): branch `v4/customer-lock`, commits `7b74f1d`, `4f7935f`, `5b46750`.** GST invoice step 1. Full Windows run at `4f7935f`: backend **1,131 passed, 1 skipped**; schema contract **173 passed, 0 failed**; schema hash unchanged; frontend **99 passed** at `5b46750`. Independent audit: accept.
- **Previous verified code (2026-11-27): commit `b0943c2`, tag `gst-screen-backlog-2026-11-27`, branch `gst-screen-backlog`.** Local full-suite run: frontend **92 passed**; backend **1,110 passed, 1 skipped, 1 deprecation warning**; schema contract check **173 passed, 0 failed**; frozen schema hash unchanged. Adds, since the 2026-11-21 candidate: supplier-payment and sale idempotency, P1a discounts and split tender, bank withdrawal, barcode scan, GST workings Slice A, Cash & bank screen and the GST screen. See `AxomKartV4_CURRENT_HANDOFF.md` and `docs/TEST_CANDIDATE_MANIFEST_2026-11-20.md`.
- Earlier tagged candidate: `expenses-pnl-2026-11-21`, with tested code at `e04531645c95afcbbff8217ebd127e8523e025ed`. Fresh-clone results: **1,001 passed, 1 skipped**, 7 standalone Node tests passed, and 173 schema-guard checks passed. Browser smoke testing passed on disposable data. See `docs/TEST_CANDIDATE_MANIFEST_2026-11-20.md`.
- Expenses & P&L uses the immutable journal as its source of truth; the legacy `expenses` table remains unused. Supplier-payment creation requires an idempotency key; the reload limitation and create-time replay snapshot are described under Module 3. Allocations remain unchanged and are bounded by the unique payment/purchase pair constraint. Purchase-return retries use idempotency keys retained in the current tab's session storage; see "Purchase returns" above.
- Purchase returns (prompt-pack C3): backend accounting rules accepted by the owner 2026-11-10; 213 tests and 173 schema checks passed; tagged `c3-purchase-returns`. The Purchases > Purchase returns screen (list, entry form, debit note print) was added later on the untagged `master-reactivation` branch; it changes no schema or accounting rule.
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
- Only a logged-in **owner or manager** can post (the poster is the logged-in user); cashier and viewer get 403, and an unknown or inactive user cannot log in (401).
  The `require_pin_stock_adj` setting is not enforced separately and there is no negative-stock override.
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
- **Approval is authenticated since M3.** The poster is the logged-in user; see "Authentication (M3)".

C5 verification: 269 tests passed; the standalone frozen-schema guard passed 173 checks. The schema hash remains unchanged.

## Daily close, period lock, GST, year close, drawings and deposits (prompt-pack C6, backend only, owner-approved 2026-11-12)

Endpoints (posting ones need an `Idempotency-Key` header): `POST/GET /api/day-close`, `POST/GET /api/cash-movements` (owner_drawing, bank_deposit, bank_withdrawal), `GET /api/period-lock` and `POST /api/period-lock/advance` (forward only, no reopen), `POST/GET /api/gst/setoffs`, `POST /api/gst/setoffs/{period_end}/corrections`, `POST/GET /api/gst/payments`, `POST/GET /api/fy-close`. Since M3 these routes need a login: the acting user is the logged-in user, and an approver (`approved_by`) other than the logged-in user is verified by their own PIN (`approver_pin`); responses report `approval_status: verified_by_login_or_pin`. See spec sections 15 and 17.


C6 operating note: day close records the counted cash and variance but does not advance the period lock. Reconcile the close, then advance the lock separately to prevent later backdated postings. The lock advances only forward to a date before today; there is no reopen route.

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
- **Workbook against the `opening` journal entry**, per account and per side (debit and credit separately): cash 1000, bank 1010, inventory 1100, customer receivables 1200, supplier payables 2000, GST heads 1201–1203, 2100–2102 and 2200, and the equity account selected for the import (3000 Owner Capital or 9990 Opening Balance Suspense). Optional per-customer, per-supplier and per-item (quantity in milli-units and value in paise) lists are compared one by one. A nonzero GST import requires explicit rows for every GST account, including zero balances; if the workbook omits the complete set, the opening is recorded unresolved and C6 GST settlement is blocked.
- **Current ledger balances** are shown separately as information only. They move with every sale, so they are never compared with opening figures.
- **Integrity checks** that need no workbook: inventory ledger against stock value and unbalanced entries; customer balances against the 1200 ledger; supplier balances against the 2000 ledger; the opening entry balanced, each party's master opening balance equal to its opening journal line, and opening stock movements equal to the 1100 line.
- A difference is **reported, never corrected**. V4 posts no adjustment entry to force a tie. Each differing row says what to correct.

### Import rules and safety limits
1. **All-or-nothing.** The import is one transaction. Any failure, including a mismatch found after posting, rolls back masters, stock movements, batches and journal together. The normal recovery is to fix the cause and run the import again; deleting the database is not needed.
2. **Blocked before any write on a mismatch.** The workbook's Opening_Balances rows are compared with what V4 would post (cash and bank from the debit column, inventory as quantity x purchase price rounded half-up to the paisa per line, receivables and payables from the Customers and Suppliers sheets, the balancing figure in the chosen equity account). Any difference returns HTTP 422 with the problems and the account-by-account report. There is no override. Do not "fix" it by editing the figure V4 computes; correct the workbook.
3. **Equity account is explicit.** `--equity-account 3000` or `9990`; it is never inferred from the workbook. The workbook's row for the selected account must equal the balancing figure. A figure on the other equity account, or on an unsupported account (for example 8888), is a mismatch, as is a credit on cash or bank. GST accounts are supported only under rule 9.
4. **Target must be empty.** The database must have no items, customers, suppliers, barcodes, batches, stock movements or journal entries, and the opening entry must not be posted (409 otherwise, nothing changed).
5. **Strict parsing.** Rows are referenced by sheet and row number. Errors (nothing loaded): non-numeric cells, NaN or absurdly large values, negative prices, stock, reorder levels or balances on the Opening_Balances sheet, GST outside 0-100, more than 3 decimals in a quantity, fractional stock on a whole-number unit, duplicate account rows, a missing Opening_Balances sheet, batches for an unknown SKU, duplicate batches, missing or invalid batch numbers and expiry dates, non-positive batch quantities, and data hidden below a blank row. Fractions of a paisa are rounded half-up with a warning, and the sheet figures must then match the rounded result.
6. **Batch totals** that do not add up to the opening stock stay a warning: the stock is loaded without batches (as before). The report does not treat this as a money difference.
7. **Money and quantities** are integer paise and integer milli-units end to end; the import request contains no floats.
8. **Master data duplication.** The import inserts masters with the same columns and database rules as the existing endpoints but does not call them (they commit one row at a time). The existing master-data endpoints are unchanged. This duplication is an accepted maintenance risk (owner-confirmed): a future change to master-data insert columns or defaults must be mirrored in `migration_import.py`; the C7 importer tests and the Module 4 regression tests cover it.
9. **GST opening.** The V3 workbook must include all seven rows for 1201–1203, 2100–2102 and 2200, with both Debit and Credit cells explicitly filled (enter `0` for zero), to attest a verified GST position; a complete seven-row schedule of explicit zeros is verified zero. GST amounts must be on the correct side (input heads debit; output and payable heads credit), never both sides, and each amount is limited to 100,000,000,000 paise per account. Blank cells are refused, not read as zero. A partial nonzero set is refused before writing. A missing or incomplete all-zero set is imported as unresolved with a warning; it is never treated as confirmed zero. Reports carry `complete=false` when GST is unverified, even if the compared accounts have no differences; consumers must check both `ok` and `complete`. The V3 `--reconcile` command exits 4 for an incomplete comparison. C6 GST settlement is blocked only when an opening exists and is unresolved; a fresh database with no opening retains existing C6 behavior.

### Interpretations decided by the owner (2026-11-13)
Workbook figures are compared with the opening entry, not with current balances; the equity account is never inferred; a mismatch blocks the import with no override; the import is all-or-nothing; customer-advance (credit 1200) and supplier-debit (debit 2000) balances keep the existing sign handling and are tested in both directions.

### Known limits
Authentication: see "Authentication (M3)". The report and import are API and tool only; there is no screen. The mismatch block also applies to the equity row: a workbook whose equity figure is not the balancing figure is rejected (owner-confirmed 2026-11-13). A workbook with no row for an account is treated as zero for that account, so it is reported as a mismatch if V4 would post a non-zero amount there (owner-confirmed). Batch totals that do not match opening stock keep the Module 4 behaviour: a warning, with the stock loaded unbatched. Follow-up: move that tracked stock into batches with a C5 `batch_assign` stock adjustment before it is sold or expires.

### C7 verification
The first package had one test expectation failure (HTTP 405 expected where the static mount at `/` returns 404); delivery2 corrected this by checking route methods directly. Independently run from a clean extraction on Python 3.13.17: `python -m pytest -q backend/tests -s` — 500 passed, 0 failed, one Starlette/AnyIO deprecation warning. Standalone frozen-schema guard: 173 passed, 0 failed. `schema.sql` SHA-256 remains `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`.

## Authentication (prompt-pack M3: users, roles, PIN login)

Not to be confused with README "Module 3" above (purchases and stock). Release tag to use: `m3-authentication`.

**Status: PASS; released as `m3-authentication`.** Independently audited from a clean extraction on Python 3.13.17: 655 passed, 0 failed, one Starlette/AnyIO deprecation warning; standalone frozen-schema guard 173 passed, 0 failed. The schema hash is unchanged. The audit confirmed the last active owner cannot be deactivated, the 600,000-iteration floor is unconditional in a normal app run, the identity migration tests pass, and the authentication documentation is consistent.

### What changed
- Every `/api` route needs a logged-in user, except `GET /api/system/health`, `GET /api/auth/names`, `POST /api/auth/login` and `POST /api/auth/logout`. The check runs before the request body is read, and `test_m3_api.py` sweeps the whole route table so a future unprotected route is caught.
- **The actor is always the logged-in user.** `cashier_id`, `user_id`, `closed_by`, `voided_by` and `reviewed_by` are no longer accepted in any request: sending one is a 422 and nothing is written. The persisted actor columns (bills, receipts, stock movements, journal `posted_by`, audit rows and so on) take the logged-in user. Existing role rules are unchanged except opening and migration posting, which require an active owner or manager; role checks now use the real session user.
- **Approval by a second person** (`approved_by`, `override_by`) keeps its id but now needs proof: the logged-in owner or manager may approve as themselves; if someone else approves, the request must carry that person's own PIN in `approver_pin`, which must match the id. A wrong PIN is 403, five wrong PINs lock that user (below). An id that is missing or inactive is refused by the business rule with its usual error. The C6 notes (`authentication_note`, `approval_status`) now say "verified_by_login_or_pin".
- User administration is **owner-only**: create, deactivate, set or reset a PIN, unlock, and "sign everyone out". Any logged-in user may list users (`id`, `name`, `role`, `active`; never any PIN data) and change their own PIN. Opening and migration posting require an active owner or manager; every other existing role rule is preserved.

### First run and recovery (local machine only)
There is no HTTP way to create an owner or to reset the owner's PIN.
1. `python tools\m3_auth_admin.py setup-owner --name Owner` asks for a 6-digit PIN twice (hidden). It creates the first owner, or sets the PIN of an existing owner when **no** user has a PIN yet, creates the key file and then refuses to run again.
2. Start the API with `--host 127.0.0.1` and open http://127.0.0.1:8000/. Never use `--host 0.0.0.0` or put the app on the LAN: it is plain HTTP, and LAN or internet access needs HTTPS (separate work).
3. Owner forgot the PIN or is locked out: `python tools\m3_auth_admin.py emergency-reset --name Owner`. `unlock --name <user>` clears a lockout early. `status` shows the authentication state without secrets.
4. Key file lost or wrong: `emergency-reset --name Owner --new-key` starts a new key and **discards every user's PIN** (the owner then sets each one again). Without `--new-key` it refuses.
5. Existing databases whose users have no PIN yet: run step 1 with the owner's existing name.

### The key file is part of the database
PINs are stored as PBKDF2-HMAC-SHA256 hashes (600,000 iterations, per-user salt, versioned format; the floor is fixed in code: no environment variable, setting or request can lower it, a weaker stored hash never verifies, and only the test suite can lower it, in-process and only while pytest is loaded) over an HMAC with a secret key kept **outside** the database in `backend\data\auth.key` (gitignored). A stolen database file alone therefore cannot be brute-forced, which matters because a 6-digit PIN has only a million possibilities. The consequence: **back up `auth.key` together with every backup of the database**, and the C8 backup and restore package must carry it. A database restored without its key (or with a different one) cannot sign anybody in: every API call answers 503 with an explicit message, `GET /api/system/health` reports `auth: key_missing` or `key_mismatch`, and the login screen says so. That is deliberate, so a restore without the key is never mistaken for a successful one.

### PIN, login, sessions, lockout
- PIN: exactly 6 digits; refused if all digits are the same, a run (123456, 654321) or a repeated block (121212, 123123).
- Login by name (the login screen lists active names only, no ids or roles). All login failures return the same 401 text; unknown and inactive names take the same time as a wrong PIN.
- Session: a random token in an `HttpOnly`, `SameSite=Strict` cookie; no `Secure` flag because the app is plain HTTP on 127.0.0.1. Only the token's SHA-256 is stored, as `settings` row `auth:session:<hash>`. Ends after **30 minutes idle** or **12 hours** in total, on logout, on deactivation, when that user's PIN is changed or reset, and on owner "sign everyone out". Sessions survive a server restart. The user and role are re-read on every request, so deactivation takes effect at once.
- Lockout: **5 consecutive wrong PINs** (login, `approver_pin` or the current PIN when changing your own) lock that user for **15 minutes**; a correct PIN resets the count; existing sessions keep working. The lock is the `settings` row `auth:lock:<id>`, so it survives restarts. The owner can unlock early (`POST /api/users/{id}/unlock` or the local tool). Because the lock is per user, someone who can reach the server can lock a named user out; the 15-minute expiry and the owner's unlock are the mitigation.
- Audit: `audit_log` records successful logins, lockouts, logouts, PIN set/changed/reset, unlock, deactivation and sign-everyone-out. Failed attempts are not logged one by one, so they cannot flood the append-only log. No PIN, hash or token is ever returned, logged or audited.
- CSRF and host: state-changing `/api` requests need the header `X-AxomKart-Request: 1` (a browser cannot add it to a cross-site form, and a cross-origin script is stopped by CORS) and any `Origin` header must match the host; only the host names `127.0.0.1` and `localhost` are served (blocks DNS-rebinding). The browser UI sends the header automatically.
- Browser UI: a login screen, a "Log out" button and the logged-in name in the header. The cashier and approver pickers are gone; the screens act as the logged-in user. Role rules are enforced by the server; the UI only explains them.

### Tool change
`tools\import_v3_workbook.py` logs in (`--user NAME`, PIN at a hidden prompt) instead of taking `--user-id`; `--dry-run` still needs neither.

### Known limits
- A 6-digit PIN is weak against anyone who has both the database and the key file. Keep both private and backed up.
- State is kept in `settings` rows (owner-approved); a separate store would be cleaner but needs its own schema decision.
- No "must change PIN at first login" (there is no column for it): the owner sets PINs and tells people to change them.
- The last active owner cannot be deactivated (409), by themselves or by anyone else; the local emergency reset remains the recovery path for a locked-out or forgotten owner PIN.
- The per-user lock can be triggered by anyone who can reach the server (see above).
- The `require_pin_stock_adj` and `require_pin_returns` settings keep their existing meaning; M3 does not add new PIN prompts beyond second-person approval.
- Not covered: HTTPS, LAN access, password-style policies, multi-process deployments, rate limiting by address.

### M3 verification
Independent audit, clean extraction, Python 3.13.17: `python -m pytest -q backend/tests -s` — **655 passed, 0 failed**, one existing Starlette/AnyIO deprecation warning. Standalone frozen-schema guard — **173 passed, 0 failed**. `schema.sql` SHA-256: `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`. The audit included the M3 API tests and all migrated module tests. The author's service-level SQLite stand-in checks are supplementary, not a substitute for this full run.


## Backup and restore (prompt-pack C8, command line only)
`tools\c8_backup_admin.py` backs up the database **together with its authentication key** (`auth.key`): they only work as a pair, and a database restored without its matching key cannot sign anybody in. There is no web route for any of this.

```powershell
python tools\c8_backup_admin.py backup --dest <absolute-backup-folder>                   # safe while the API is running
python tools\c8_backup_admin.py verify <absolute-backup-folder>\axomkart-backup-<UTC>.zip
python tools\c8_backup_admin.py restore <absolute-backup-folder>\axomkart-backup-<UTC>.zip # into a NEW folder; live files untouched
python tools\c8_backup_admin.py restore <archive> --replace-live --dest <absolute-backup-folder> # replaces the live database and key
```
- **Destination:** a full path outside the project folder, and not inside the folder that holds the live database or key. The archive holds customer data and the key together and is **not encrypted**: keep it on a protected drive (for example BitLocker). Nothing is scheduled and nothing is deleted automatically; remove old archives yourself.
- **What a backup contains:** `axomkart.db` (a consistent snapshot, including committed data that is still in the WAL), `auth.key` when the database has PINs, and `manifest.json`. A backup is refused if the live key is missing or does not match the live database.
- **Checksums** in the manifest detect accidental corruption only. They do not protect against deliberate changes to an archive.
- **Restore into a new folder** (the default) never touches the live files. Look at it by starting a separate API with `DATABASE_URL` and `AXOMKART_AUTH_KEY_FILE` pointing at the new folder.
- **`--replace-live`:** **stop the API first** (close the uvicorn window; with `--reload` both processes). The tool cannot prove the API is stopped: it only looks for a listener on `127.0.0.1:8000` (`--api-port`) and a held write lock. It makes a *pre-restore* archive of the current database and key first (never deleted by the tool; it is the recovery copy) and runs the tool's own verification on it: if that fails (for example the live database has an extra table or another schema revision) the replacement is refused with the live files untouched, the archive is kept and the message says to move the live files aside by hand. Archives of a broken live pair (key missing, key mismatch, key only) still pass, because that is when a restore is needed. Then it swaps the files by renaming, and puts everything back if any step fails. Stale `-wal`/`-shm` files are never applied to the restored database. The old key never stays at the active key path.
- **Exit codes:** 0 done · 1 refused or failed, live files unchanged · 2 usage · 3 archive valid but not restorable (for example key only) · 4 rollback failed, follow the printed steps · 5 done, but an old file could not be cleaned up (the path is printed).
- **Key-only or mismatched archives** (made as a pre-restore copy when the live pair was already broken) cannot be restored by this tool; unzip `auth.key` or `axomkart.db` from them by hand.
- If a replacement fails half-way it can leave files named `*.replaced-*`, `*.stray-*` or a `.axomkart-restore-*` folder beside the live files. They may contain the database or the key, so `.gitignore` excludes them everywhere in the project (a test checks the patterns against the real filenames and that `git add -A` stages none of them). Delete them yourself once the pre-restore archive is confirmed.

## GST: domestic IGST (revisions 0002_gst_supply, 0003_gst_filing_controls)
Upgrade order: stop the API, take a verified backup with the CURRENT code (`tools/c8_backup_admin.py`; the new code only backs
up an upgraded database), update the code, then run
`alembic -c backend\alembic.ini upgrade head`. The new code does not run on an older database. There is no downgrade: recovery is
the pre-upgrade backup and the previous code.

Nothing changes for billing until the owner switches the GST rules on with `python tools/gst_cutover.py set --by <owner id>`.
That step is written once and cannot be undone. Do not run it until the release checks are signed off: GST filing readiness
stays disabled and there is no portal JSON export. An unresolved 0% line on a saved bill is classified by an owner or manager
through `POST /api/gst/reclassifications` (there is no screen for it yet); the pending list is on the GST workings screen.
SEZ buyers, exports, reverse charge and bill-to/ship-to sales are not supported and must not be billed here.


## Frontend screenshots

The following screenshots were supplied from the AxomKart V4 application. They show the actual frontend screens, not redesigned concepts. The sample workspace contains smoke-test/demo data; values are illustrative and should not be treated as live business records.

![AxomKart V4 — Sales, Purchases, Day close, Stock and Receipts](docs/mockups/axomkart-v4-screens.webp)

Individual screens: [Sales & billing](docs/mockups/sales-billing.webp) · [Purchases](docs/mockups/purchases.webp) · [Day close](docs/mockups/day-close.webp) · [Stock & expiry](docs/mockups/stock-expiry.webp) · [Receipts & khata](docs/mockups/receipts-khata.webp)

## Licensing and contribution

- [Contributor guidance](CONTRIBUTING.md)
- [Contributor License Agreement draft](CLA.md) — proposed draft; legal review and formal adoption required.
- [Commercial licensing framework](COMMERCIAL-LICENSING.md) — discussion draft, subject to rights and dependency review.
- [Trademark guidance](TRADEMARKS.md) — does not assert registration or ownership.

The repository's existing [AGPL-3.0 licence](LICENSE) is unchanged by these draft documents. The presence of a CLA draft does not itself grant the project rights to commercially relicense contributions.
