# AxomKart V4 — Module 1: project skeleton

This module contains only the backend skeleton, SQLite connection setup, health endpoint, and Alembic schema baseline.

## Requirements
- Python 3.11 or newer
- Windows PowerShell (commands below) or a compatible shell

## Setup (Windows PowerShell)
```powershell
cd axomkart-v4
py -3.11 -m venv .venv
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
