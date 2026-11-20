# AxomKart V4 test build setup

This is a source setup guide for the combined AxomKart V4 test candidate, not a Windows MSI/EXE installer. It is not approved for live GST sales or GST return filing. The owner-reported Windows full suite is 956 passed, 1 skipped, 1 warning in 228.91s on the working folder; this result has not yet been reproduced from a clean clone of the candidate commit. The candidate remains untagged pending independent audits and clean-clone verification. A5 printing was checked on one Canon MF3010; the 80 mm printer has not been tested.

## Safe test installation

1. Extract this ZIP to a new folder, for example `C:\AxomKartV4-Test`. Do not point it at an existing shop database or copy a shop database/authentication key into it.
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

From the extracted folder, run:

```powershell
& .\.venv\Scripts\python.exe -m pytest -q backend\tests -s
```

The suite includes the frozen-schema contract check. The frozen schema SHA-256 is recorded in `FROZEN_SCHEMA_SHA256.txt`.

## Scope limits

- Receipts are operational copies, not GST tax invoices.
- GST return reports/exports and statutory settlement calculations are not filing-ready.
- Do not use this test package to enter actual customer sales or file GST returns.
- A5 printing was checked on one Canon MF3010. 80 mm printer output still needs a compatible receipt printer and driver check.
