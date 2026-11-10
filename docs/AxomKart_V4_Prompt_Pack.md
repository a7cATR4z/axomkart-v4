# AxomKart V4 Prompt Pack

Purpose: split the V4 build between ChatGPT (routine modules) and Claude (high-stakes modules and audits), with the spec and tests as the referee.

Priority order for every decision: stability, correctness, simplicity, usability, automation, extra features. Any AI output is a proposal to audit, not an instruction to implement.

---

## 0. Before ChatGPT writes anything (Claude's job)

Keep schema.sql frozen. spec.md remains a draft until its open business-rule items are resolved; do not describe the business rules as frozen.

1. **Reconciled schema** (`schema.sql`): the 37-table structure plus the v0_2 trigger layer, one naming set, with the gaps added (offers, void log, purchase orders, aliases, loyalty if used).
2. **Schema tests** (`test_schema.py`): keep the standalone schema guard and its pytest wrapper passing. Report the schema guard count separately from pytest.
3. **Spec** (`spec.md`): the V3.5.27 business rules (GST inclusive/exclusive, round-off, weighted-average cost, returns, expiry, period lock) and the decided discount/offer rule.
4. **Git repository** with the reconciled SQL baseline tagged `schema-v1-frozen` (historical commit f924769; schema-freeze-1 was not created). Keep the business specification's draft status explicit.

Historical owner decisions (resolved and recorded in spec.md):
- Discount/offer ordering uses one final payable figure for payment, change, receipts, journals and ledgers (see spec section 4).
- Loyalty, purchase orders, dues follow-up and supplier-bill aliases remain in the schema; implementation is staged and is not implied by their presence.

---

## 1. Standard header (paste at the top of every ChatGPT chat)

```
You are helping build AxomKart V4, a retail POS and accounting system for one grocery shop in India.

Attached: schema.sql, test_schema.py, spec.md. schema.sql is the frozen SQL baseline; spec.md remains a draft with owner decisions recorded. Follow the schema exactly and flag spec conflicts.

Rules:
1. Do not rename, add or remove any table, column, trigger or view. If you think one is wrong, stop and tell me; do not change it.
2. Money is integer paise. GST rates are integer basis points. Quantities are integer milli-units. Never use float for money or quantity.
3. The backend owns every calculation. The frontend only displays what the API returns.
4. Write the tests first. A module is not finished until its tests pass and you have shown the output.
5. Do one module per reply. Do not build ahead or add features I did not ask for.
6. Every posting operation is one database transaction: all or nothing.
7. Do not use the words "complete", "locked", "production ready" or "fully tested". Report what you built, what you ran, and what you did not test.
8. If something in the spec is unclear, ask one question instead of guessing.

Stack: Python, FastAPI, SQLAlchemy, Alembic, SQLite (WAL, foreign_keys=ON, busy_timeout), pytest, and the current FastAPI-served HTML/CSS/JavaScript interface.
```

---

## 2. Modules for ChatGPT (routine work)

Give each one separately, in this order. After each, run the tests yourself, commit to Git, then send the code and test output to Claude with the handoff template in section 5.

### M1. Project skeleton
```
Module 1: project skeleton only.
Create the backend folder layout, virtual environment instructions, requirements.txt, a SQLAlchemy engine that opens the SQLite file with PRAGMA journal_mode=WAL, foreign_keys=ON and a busy_timeout, a GET /api/system/health endpoint, and an Alembic baseline that runs schema.sql as raw SQL.
Add a pytest that loads schema.sql into a fresh database and runs test_schema.py. Show me the commands and the test output.
No other endpoints.
```

### M2. Master data (products, categories, units, customers, suppliers)
```
Module 2: master data CRUD.
Endpoints to create, read, update and deactivate (never delete) products, categories, units, customers and suppliers, using the table and column names in schema.sql.
Validate: barcode and SKU uniqueness, money and quantity as integers, GST rate between 0 and 10000 basis points, unit precision rules.
Write pytest tests first, including every rejection case. Do not touch stock, sales or accounting.
```

### M3. Users, roles and PIN
```
Module 3: users and roles.
Roles as defined in schema.sql. Store only salted hashes of PINs or passwords. Add a login endpoint, role checks as a reusable dependency, and a lockout after repeated failures.
Tests: wrong PIN, lockout, role denied, role allowed. Do not add any other permissions.
```
(Claude audits this one carefully: it is security-sensitive.)

### M4. Read-only reports from views
```
Module 4: read-only endpoints.
Expose stock on hand, customer balance, supplier balance and trial balance by reading the views and tables in schema.sql. No writes, no new calculations in Python if a view already does it.
Tests: seed a small dataset and compare each endpoint to the expected figure.
```

### M5. Frontend skeleton
```
Module 5: React + TypeScript PWA skeleton.
Login screen, product search by name, SKU and barcode, and a cart that sends the cart to a preview endpoint and displays the totals it returns. The frontend must not calculate tax, discount, round-off or totals.
Keyboard-first layout for a billing PC, usable on a phone. No styling work beyond readable layout.
```

### M6. Receipt layouts
```
Module 6: receipt rendering.
Given a saved sale returned by the API, render an 80 mm slip and an A5 invoice as printable HTML/CSS. Use only fields the API returns. Match the field list in spec.md.
No calculations. Include a test that renders a sample sale and checks every required field appears.
```

---

## 3. Modules for Claude only (do not give these to ChatGPT)

| # | Module | Why it stays with Claude |
|---|---|---|
| C1 | Sale posting | GST inclusive/exclusive, round-off, discount and offer rule, payments, stock, cost, journal, idempotency in one transaction |
| C2 | Sales returns and voids | Partial returns, reversal entries, void log |
| C3 | Purchases and purchase returns | Weighted-average cost, supplier balances, saved line GST |
| C4 | Receipts and payments | Allocations, khata, supplier payments |
| C5 | Stock adjustments, batches, expiry | Negative-stock approval, expiry blocks |
| C6 | Daily closing, period lock, financial-year close | Accounting integrity |
| C7 | Migration import and reconciliation report | Opening stock and balances must tie to the ledger |
| C8 | Backup and restore | Data recovery |

---

## 4. Audit checklist (Claude runs this on every returned module)

1. Does the code touch only the tables and columns in `schema.sql`? Anything renamed, added or dropped is a fail.
2. Any float, `round()` on money, or `Decimal` without an explicit rounding rule?
3. Is every posting operation a single transaction, with a rollback test?
4. Is there a duplicate-request test (same idempotency key twice gives one record)?
5. Does a journal entry always balance, and is there a test that proves it?
6. Can posted records be edited or deleted? Triggers must still block it.
7. Do the tests cover the failure cases, not just the happy path?
8. Does the frontend calculate anything it should receive from the API?
9. Are there new dependencies, features or endpoints nobody asked for?
10. Did the author report what it did not test, honestly?
11. Does the standalone schema guard pass, and is its count reported separately from pytest?
12. Does the discount, paid amount, change and receipt total always show one payable figure?

Result for each module: PASS, FIX (with a list), or REJECT.

---

## 5. Handoff template (paste to Claude with the code)

```
Module: <name and number>
Git commit: <id>
Files attached: <list>
Test command and full output: <paste>
What ChatGPT said it did not test: <paste>
Anything ChatGPT changed in the spec or schema: <none / describe>
Please audit against the checklist and return PASS / FIX / REJECT.
```

---

## 6. Working rules

- Rehearse on a copy. V3.5.27 stays the live system until V4 passes reconciliation and acceptance tests.
- Commit after every passing module. Never ask ChatGPT to "fix everything"; send one failing test at a time.
- If ChatGPT proposes a schema change, bring it to Claude. Do not accept it inside the ChatGPT chat.
- Keep the Manager PIN, GSTIN, phone numbers and any real customer data out of prompts. Use dummy data in tests.


## 7. Current repository status (2026-11-10)

- Frozen SQL baseline: schema-v1-frozen tag at f924769; SHA256 35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1.
- The intended schema-freeze-1 tag was not created.
- Module 8 is the cashier and receipts UI; Module 9 is workbook-aligned master-data setup. Neither has a release tag pending independent review.
- The current business spec remains a draft. Do not describe the spec itself as frozen.
- test_schema.py is a standalone guard invoked by test_schema_contract.py; report its internal assertion count separately from pytest's collected/passed test count.
