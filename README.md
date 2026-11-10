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
- Not in this module: opening stock and balances, purchase returns, purchase orders, OCR import, GST set-off.

## Module 4: opening position, barcodes, users, V3 workbook import
- **Users**: `POST /api/users` (name, role) and `POST /api/users/{id}/deactivate`. No PIN or login yet. Create the owner first; every review, posting and payment needs an active user id.
- **Barcodes**: `POST /api/items/{id}/barcodes`, `GET /api/items/{id}/barcodes`, `GET /api/barcodes/{barcode}` (finds the item). Barcodes are text, so leading zeros are kept.
- **Opening entry** (`GET/POST /api/opening`): the one entry that starts the books, posted once and only as the first entry (before any stock movement or journal). It takes the opening date, cash, bank, stock lines (item, quantity in milli-units, optional unit cost in paise, defaulting to the item's purchase price; optional batch number and expiry date) and the equity account (`3000` Owner Capital by default, or `9990` Opening Balance Suspense). Customer and supplier opening balances are read from the customers and suppliers themselves, so enter them in the master data first (positive customer balance = they owe us; positive supplier balance = we owe them). The entry debits cash, bank, inventory and receivables, credits payables, and puts the balancing figure in equity. Afterwards `opening_balance` cannot be changed or set on new customers and suppliers (409); record a normal transaction instead. A pack cannot hold opening stock (use its base item), and inactive items cannot receive stock (deactivate them after the opening).
- **V3 workbook import** (`tools\import_v3_workbook.py`): reads Product_Master, Suppliers, Customers, Expiry_Tracking and Opening_Balances from a V3 workbook and loads them through the API. It checks the workbook first and loads nothing if there are errors; stock, receivables and payables are worked out from the sheets and compared with the Opening_Balances sheet. It is not atomic: if it stops half way, delete `backend\data\axomkart.db*`, run the Alembic upgrade and start again.

Day-one routine on a new database:
```powershell
.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend        # leave running
# in a second window:
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/users -ContentType 'application/json' -Body '{"name":"Owner","role":"owner"}'
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user-id 1 --dry-run
.\.venv\Scripts\python.exe tools\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user-id 1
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

## Browser app (first cashier screen)
Start the API with the command above and open http://127.0.0.1:8000/. The browser screen supports product search, bill preview and confirmation, cash/UPI/card/credit/other payments, customer receipts, optional allocation to one open bill, and customer balance readouts. The cashier is selected from active users. The screen does not add login/PIN security; use it only on a trusted shop computer while authentication is pending.
The Data setup screen adds and deactivates products, customers and suppliers. Pack items require a base item and pack quantity; changing a pack size uses a new SKU.

The setup forms now match the everyday Product_Master, Customers and Suppliers fields. Customer IDs are generated as C001-style codes and supplier IDs as SUP001-style codes when left blank; caller-supplied codes remain supported for workbook imports. Product SKUs are suggested from the product name, checked against existing SKUs, and remain editable. Opening stock and opening receivable/payable balances belong to the initial opening/import workflow. The UI supports deactivation but not reactivation yet.


## Module status

- Module 8: cashier and receipts UI, introduced at commit 8e8f5d4; it has no release tag.
- Module 9: workbook-aligned item, customer and supplier setup UI/API, tagged `module-9` at 602f56f after independent review.
- Module 9.1: draft purchase discard, post/discard race protection, and stronger concurrency coverage; follow-up release tag.

The frozen SQL baseline is schema.sql, SHA256 35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1, at tag schema-v1-frozen (commit f924769). The planned schema-freeze-1 tag was not created. The business specification remains a draft; the SQL baseline's freeze does not mean all business rules are frozen.
