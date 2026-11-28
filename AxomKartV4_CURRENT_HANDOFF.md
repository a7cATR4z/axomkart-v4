# AxomKart V4 — Current Handoff (2026-11-28)

## Current verified state

- **Latest code: customer tax-identity lock (GST invoice step 1), branch `v4/customer-lock`, commits `7b74f1d`, `4f7935f`, `5b46750` on top of docs commit `bdd7e16`.** Once any bill references a customer (open, posted or later voided), `PUT /api/customers/{id}` refuses (409) a GSTIN change, including adding or clearing one; for a customer with a GSTIN, name and address are locked too. Phone and notes stay editable. A changed GSTIN means a new customer code. New read-only `GET /api/customers/{id}/locks` drives read-only inputs on the Data setup screen. No schema, migration or dependency change.
- Verification: full Windows run at `4f7935f` (2026-11-27): backend **1,131 passed, 1 skipped**, 1 non-failing Starlette deprecation warning; schema contract check **173 passed, 0 failed**; frozen schema hash unchanged. Independent Claude audit of `7b74f1d` and re-audit of `4f7935f`: **accept**; the auditor's Linux run gave 1,129 passed, 3 skipped (the extra skips are Windows file-locking tests in `test_c8_backup_restore.py`). `5b46750` changes only a frontend test and the `masters.js` cache token: frontend suite **99 passed**. Rerun the full suite on the branch tip before tagging.
- Owner notes from the audit (by design under the approved rule): a customer with only receipts or an opening balance and no bills can still change GSTIN; the customer code is not locked. The same stale-fetch race on the main record fetch in `openMasterEdit` (products, customers, suppliers) predates this work and is left for a separate fix.
- **Previous verified code: commit `b0943c29c63c4e27e99e2080e0a2c5d7473773fc` (`b0943c2`), branch `gst-screen-backlog`, annotated tag `gst-screen-backlog-2026-11-27`.** Local full-suite run on 2026-11-27 at that commit: frontend suite **92 passed**; backend suite **1,110 passed, 1 skipped, 1 deprecation warning**; schema contract check **173 passed, 0 failed**; frozen schema SHA-256 unchanged at `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`. This was a local checkout run, not a fresh-clone run. It superseded the 2026-11-21 figures below. Earlier summaries written before this run described an older snapshot.
- Work added since the 2026-11-21 Expenses & P&L candidate, all included at `b0943c2`: supplier-payment idempotency (tag `supplier-payment-idempotency-2026-11-22`), idempotent sale retries (P0, tag `sale-idempotency-p0-2026-11-22`), P1a discounts and split tender (tag `till-p1a-2026-11-24`), bank withdrawal cash movement `BW-` (`5cd92c2`), POS barcode scan on Enter (`f895bc7`), GST workings report Slice A backend with fixed IST offset (`0730c48`, `de716fc`), Cash & bank screen (`edaf64e`), GST screen for workings, set-off, correction and payment (tag `gst-screen-2026-11-27`, audited PASS), and the GST screen backlog fixes (`b0943c2`, audited PASS). `master` still points at the M4 commit and does not contain this work.
- The 2026-11-27 verification is a test result for the tree, not approval for live GST billing or filing. V4 receipts remain operational copies, not GST tax invoices.

- Historical (2026-11-21): the Expenses & P&L tag is `expenses-pnl-2026-11-21`. It points to docs-only manifest commit `dfcba1c948099eb1fb3c08bd78a2871a83f17102`, whose verified code parent is `e04531645c95afcbbff8217ebd127e8523e025ed`. The diff from the code commit to the tag changes only `docs/TEST_CANDIDATE_MANIFEST_2026-11-20.md`.
- Fresh-clone verification at code commit `e04531645c95afcbbff8217ebd127e8523e025ed`: **1,001 passed, 1 skipped**; standalone Node tests **7 passed**; frozen-schema guard **173 passed**; frozen schema SHA-256 unchanged at `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`.
- The owner confirmed the Expenses & P&L browser smoke test passed on disposable data, including the cash floor, owner reversal, manager API refusal, parser behavior, P&L reconciliation, and single-post double-click check.
- Earlier tagged modules remain in history: C5 `c5-stock-adjustments`, C6 `c6-accounting-close`, C7 `c7-migration-reconciliation`, M3 `m3-authentication`, C8 `c8-backup-restore`, GST opening `regular-gst-opening`, M4 `m4-read-only-reports`, and combined candidate `combined-test-candidate-2026-11-21`.
- The frozen schema hash remains `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`; the Expenses & P&L feature adds no schema, migration, or dependency change.
- Supplier-payment creation now requires an idempotency key (`ba4be56`, `23f6f38`; tag `supplier-payment-idempotency-2026-11-22`). Allocations are unchanged and remain bounded by the unique payment/purchase pair constraint. Purchase-return retries remain a documented idempotency limitation.
- The pre-tag safety copy was removed after the tag was verified. This checkout still has untracked historical handoffs, audit notes, and GST draft material. Review paths explicitly; never stage them wholesale.
- The app remains a single-shop, loopback-only system. The tag is a verified test candidate, not approval for live GST billing or filing. No new portable bundle for this tag is recorded here.

## Released modules

- C5 — Stock adjustments, wastage, batches and expiry. Tag `c5-stock-adjustments`.
- C6 — Daily close, period lock, GST set-off/payment, year close, owner drawings and bank deposits. Tag `c6-accounting-close`.
- C7 — V3 workbook migration and opening reconciliation. Tag `c7-migration-reconciliation`.
- M3 — Users, roles, PIN authentication, authenticated session identity and approval step-up. Tag `m3-authentication`.
- C8 — Local database and authentication-key backup and restore. Tag `c8-backup-restore`.
- Expenses & P&L — Journal-backed expense posting/reversal and ledger-based date-range report. Tag `expenses-pnl-2026-11-21`.

C labels are prompt-pack accounting/core modules; M3 is the prompt-pack authentication module. README “Module 3” refers to purchases and stock.

## M3 operational notes

- First owner setup and emergency recovery are local CLI operations: `tools\m3_auth_admin.py`. No HTTP bootstrap route exists.
- The pepper file is `backend\data\auth.key`. It is gitignored and must be backed up with the database; C8 restore must verify/use the matching key. The app is intended for loopback-only use at `127.0.0.1`; do not expose plain HTTP over the shop LAN.
- The last active owner cannot be deactivated. Normal app runs always enforce the 600,000 PBKDF2 iteration floor.
- Existing role rules are preserved except opening and migration posting, which require an active owner or manager. The session supplies the acting user; caller-supplied actor IDs are rejected. A second approver proves identity with their own PIN.

## GST direction and current boundaries

- The owner is already registered under **Regular GST**; Regular GST is the intended V4 mode. Composition is out of scope for now and may be considered later as a separate version. This supersedes older notes that said the shop expected to start under Composition.
- The owner has setup-material and starting-inventory invoices with GST. Their tax treatment and opening position are not assumed to be zero; the owner will verify the treatment from authoritative guidance and records.
- **Released GST opening support:** code supports verified opening GST balances in the opening journal on accounts 1201–1203, 2100–2102 and 2200, plus explicit unresolved status. The C7 importer reconciles a complete seven-account GST schedule; incomplete nonzero schedules are refused, and absent/incomplete zero schedules remain unresolved. Owner decisions: C6 settlement remains available when no opening exists in a fresh database; an unresolved opening blocks settlement; only owners/managers may post an opening or migration import.
- Claude's independent audit follow-up fixes: unresolved GST is not displayed as zero in reconciliation; blank workbook debit/credit cells cannot attest zero; GST per-head amounts are capped at C6's 100,000,000,000-paise limit; and the settings status must match the opening journal memo marker. C6 remains available with no opening entry in a fresh database, as the owner decided. Opening and migration posting now require an active owner or manager.
- **Released (2026-11-17):** commit `ab57293f0cac8a055f628f2ccc3a93db29b807d2`, tag `regular-gst-opening`. Complete backend suite: **934 passed, 1 skipped, 2 warnings**; standalone frozen-schema guard: **173 passed, 0 failed**; frozen schema hash unchanged. The 2 warnings are the Starlette/AnyIO deprecation and pytest cache write denial in the workspace.
- **M4 release:** committed and tagged `m4-read-only-reports`; Claude's independent audit PASS; the recommended hard-coded non-zero trial-balance assertion was added and focused tests rerun. The current release source includes the authenticated, read-only `/api/reports/trial-balance` route.
- **Combined candidate and follow-up audits:** the combined candidate is tagged `combined-test-candidate-2026-11-21`. Its audit statuses and test evidence are recorded in `docs/TEST_CANDIDATE_MANIFEST_2026-11-20.md`; day close passed independent audit, and stock/purchases plus credit/debit notes received fixes and regression tests. Appearance/theme remains not independently audited.
- **Expenses & P&L:** implemented and tagged as above; the feature is ledger-based and is not a tax statement. Its verification details are in the manifest and `output/expenses-pnl-2026-11-21-verification.md` in this checkout.
- GST invoices, statutory reports, and settlement calculations remain out of scope for live filing until separately designed, reviewed, implemented, and verified. Composition remains out of scope under the current Regular-GST direction.
- **Next work:** start from the tagged code only after checking out the intended branch/tag and reviewing `git status`. Treat old handoffs and untracked GST/expense proposals as historical or review-only unless reconciled against this handoff and an explicit owner decision. Continue stability → correctness → simplicity → usability → automation → extras; no schema change without a reviewed proposal and explicit approval.

## Project rules

Stability → correctness → simplicity → usability → automation → extras. Treat AI-produced code as a proposal until independently audited. One module at a time; tests first; no schema change without explicit approval and a new freeze. Create and verify a fresh Git bundle after each module is committed and tagged.
