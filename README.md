# AxomKart V4 — Modules 1 to 3

This module contains only the backend skeleton, SQLite connection setup, health endpoint, and Alembic schema baseline.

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
- **Purchases** (`/api/purchases`): create a draft with lines, edit a draft (this clears its review), `POST /{id}/review`, `POST /{id}/post`. The server works out line and header amounts (GST exclusive, half-up rounding, paise); the client sends quantity in milli-units and unit cost in paise. Posting runs in one transaction: it adds stock movements (value = taxable amount), creates a batch when a line has an expiry date or batch number (label defaults to the bill number), and posts the journal (Dr Inventory and Input GST; Cr Supplier Payables for a credit purchase, otherwise Cr Cash or Bank/UPI). If anything fails, nothing is saved and the purchase stays a draft.
- **Stock** (`/api/stock`, read-only): quantity, value and weighted-average cost per item; `/api/stock/reconciliation` reports inventory ledger vs stock value and unbalanced journals. It reports only and never blocks.
- **Supplier payments** (`/api/supplier-payments`): one payment, one journal entry (Dr Payables, Cr Cash or Bank/UPI), numbered `SP-1`, `SP-2`, ... Optional allocations to posted credit purchases at creation, or later with `POST /{id}/allocations`.
- **Payables** (`/api/payables`, read-only): supplier balances, outstanding credit purchases with due dates and days overdue, money on account.
- Rules kept in the database: totals must equal lines, review before posting, no duplicate supplier bill, posted purchases immutable, locked periods, stock fractions and negative stock, allocation limits. Error codes: 409 for a UNIQUE clash or "already posted", 400 for any other database rule or bad reference, 422 for bad input, 404 for a missing record.
- App rules added here: a pack item cannot be bought (buy its base item); inactive suppliers and items cannot be bought; reviewers, posters and cashiers must be active users; a non-credit purchase is journalled straight to Cash or Bank/UPI and never touches Supplier Payables.
- Not in this module: opening stock and balances, purchase returns, purchase orders, OCR import, GST set-off.
