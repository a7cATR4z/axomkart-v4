# AxomKart V4 tagged test build setup

This is a source setup guide for the verified test candidate tagged `expenses-pnl-2026-11-21`, not a Windows MSI/EXE installer. The annotated tag points to docs-only manifest commit `dfcba1c948099eb1fb3c08bd78a2871a83f17102`; its tested code parent is `e04531645c95afcbbff8217ebd127e8523e025ed`. Use a fresh checkout or source extraction of that tag in an isolated folder. This candidate is not approved for live GST sales or GST return filing. A5 printing was checked on one Canon MF3010; the 80 mm printer has not been tested.

## Safe test installation

1. Check out or extract the tagged source into a new folder, for example `C:\AxomKartV4-Test`. Do not point it at an existing shop database or copy a shop database/authentication key into it.
2. Open PowerShell in the extracted folder and run:

```powershell
py -3.13 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
```

3. Create the first test owner. The PIN is entered at a hidden prompt and is not part of the command:

```powershell
& .\.venv\Scripts\python.exe tools\m3_auth_admin.py setup-owner --name "Test Owner"
```

4. Start the test app on loopback port 8010:

```powershell
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

5. Open `http://127.0.0.1:8010/`, sign in with the test owner, and use clearly labelled dummy products and transactions. Stop the server with Ctrl+C when finished.

The database and authentication key are created under the extracted test folder in `backend\data`. Back them up together if you need to preserve test data. Never expose this plain-HTTP app beyond the local computer.

## Verification

The tagged code was verified from a fresh clone on Python 3.13.17: backend suite **1,001 passed, 1 skipped**; standalone Node tests **7 passed**; standalone frozen-schema guard **173 passed**. The frozen schema SHA-256 remains `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`. The Expenses & P&L browser smoke test passed on disposable data. The tag target differs from the verified code commit only in the manifest documentation.

### Latest master-reactivation candidate verification (2026-12-02)

The untagged `master-reactivation` branch was checked on Windows from a clean clone at `b6c1d92` (code commit `c49fd26`), Python 3.13.17: full backend suite **1,391 passed, 1 skipped**; standalone Node tests **140 passed**. `pypdf`, Playwright and Chromium were installed in the test venv, so the A5 layout tests ran as part of the full backend suite. The Data setup browser check passed: **Show inactive** displayed the inactive product and its Reactivate action. The screenshot confirmed the checkbox and row were visible and readable. This verification includes the master-record reactivation change; it does not create a release tag.

From the extracted folder, run:

```powershell
& .\.venv\Scripts\python.exe -m pytest -q backend\tests -s
```

The suite includes the frozen-schema contract check. The frozen schema SHA-256 is recorded in `FROZEN_SCHEMA_SHA256.txt`.

### Optional: run the A5 layout tests for real

Twelve of the 13 tests in `backend\tests\test_a5_invoice_layout.py` (18 lines on one landscape sheet, the 25- and 40-group HSN cases, a very long HSN summary, 60-line pagination) need a PDF reader and a browser. Without them they are **skipped**, not passed, so a normal run says nothing about the A5 print layout. To run them, install both into the same virtual environment (`requirements.txt` does not change):

```powershell
& .\.venv\Scripts\python.exe -m pip install pypdf playwright
& .\.venv\Scripts\python.exe -m playwright install chromium
& .\.venv\Scripts\python.exe -m pytest -q backend\tests\test_a5_invoice_layout.py -rs
```

The Chromium download is about 150 MB. Expected result: **13 passed, none skipped** (checked on Windows, Python 3.13, on 2 Dec 2026). A new virtual environment needs the same two installs again.

## Scope limits

- Receipts are operational copies, not GST tax invoices.
- GST return reports/exports and statutory settlement calculations are not filing-ready.
- Do not use this test package to enter actual customer sales or file GST returns.
- A5 printing was checked on one Canon MF3010. 80 mm printer output still needs a compatible receipt printer and driver check.
