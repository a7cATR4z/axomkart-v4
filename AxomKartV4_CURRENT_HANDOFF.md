# AxomKart V4 — Current Handoff (2026-11-20)

## Current released state

- Latest committed HEAD: `f1352b5` — M4 read-only trial-balance report, tag `m4-read-only-reports`.
- The prior verified GST opening release remains `regular-gst-opening` at `ab57293f0cac8a055f628f2ccc3a93db29b807d2`.
- Current portable Git bundle: `AxomKartV4-Regular-GST-Opening.bundle` (verified; SHA-256 `0CC6588FEA893167AECFAF8B69EC7866B05CD19065FB02971ED3E99324DB05C6`). The prior C8 bundle remains `AxomKartV4-C8.bundle`; bundle verification passed and it contains the C8 tag and full Git history. SHA-256: `7B5D67C51A6ABE2D64C1C79846B1CAE0491CDFC52E55B7AFB4E3799A1E8C603D`.
- Pre-M3 safety bundle: `AxomKartV4-C7-pre-M3.bundle`.
- Frozen `schema.sql` SHA-256: `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`. Schema, requirements and Alembic files were unchanged in M3.
- M3 verification from a clean extraction on Python 3.13.17: **655 passed, 0 failed**, one Starlette/AnyIO deprecation warning; standalone schema guard **173 passed, 0 failed**.
- C8 verification from a clean extraction on Windows/Python 3.13.17: **881 passed, 1 skipped, 1 warning**; standalone schema guard **173 passed, 0 failed**. The 3 Windows-only C8 tests passed. The skip is platform-specific; the warning is the existing Starlette/AnyIO deprecation.
- C8 Option B: live replacement refuses before sidecar recovery or rename if the pre-restore archive fails verification; archive is retained, live files remain unchanged. Integrity-verified broken auth pairs remain allowed.
- Frozen schema SHA-256 remains `35E06272409417AF5C5EDFBB6179DA4D148874A937B8A7F0C6911B399D57B4C1`.
- C7 verification: **500 passed, 0 failed**; schema guard **173 passed, 0 failed**.
- Tracked working tree was clean at M3 release. This workspace also contains untracked bundles, ZIPs, handoff notes and audit extraction folders. Do not run `git add -A` without reviewing them.
- Current working tree is a combined test candidate, not a release. The owner-reported Windows full suite is 956 passed, 1 skipped, 1 warning in 228.91s; the result came from the working folder, not a clean clone of the candidate commit.
- A verified safety copy is outside the project at `AxomKartV4 Application_safety_verified_20261120` (with only `.pytest_cache` directories excluded); its Robocopy log is adjacent. Do not remove it until the candidate tag is verified.

## Released modules

- C5 — Stock adjustments, wastage, batches and expiry. Tag `c5-stock-adjustments`.
- C6 — Daily close, period lock, GST set-off/payment, year close, owner drawings and bank deposits. Tag `c6-accounting-close`.
- C7 — V3 workbook migration and opening reconciliation. Tag `c7-migration-reconciliation`.
- M3 — Users, roles, PIN authentication, authenticated session identity and approval step-up. Tag `m3-authentication`.
- C8 — Local database and authentication-key backup and restore. Tag `c8-backup-restore`.

C labels are prompt-pack accounting/core modules; M3 is the prompt-pack authentication module. README “Module 3” refers to purchases and stock.

## M3 operational notes

- First owner setup and emergency recovery are local CLI operations: `tools\m3_auth_admin.py`. No HTTP bootstrap route exists.
- The pepper file is `backend\data\auth.key`. It is gitignored and must be backed up with the database; C8 restore must verify/use the matching key. The app is intended for loopback-only use at `127.0.0.1`; do not expose plain HTTP over the shop LAN.
- The last active owner cannot be deactivated. Normal app runs always enforce the 600,000 PBKDF2 iteration floor.
- Existing role rules are preserved except opening and migration posting, which require an active owner or manager. The session supplies the acting user; caller-supplied actor IDs are rejected. A second approver proves identity with their own PIN.

## GST direction and next work

- The owner is already registered under **Regular GST**; Regular GST is the intended V4 mode. Composition is out of scope for now and may be considered later as a separate version. This supersedes older notes that said the shop expected to start under Composition.
- The owner has setup-material and starting-inventory invoices with GST. Their tax treatment and opening position are not assumed to be zero; the owner will verify the treatment from authoritative guidance and records.
- **Released GST opening support:** code supports verified opening GST balances in the opening journal on accounts 1201–1203, 2100–2102 and 2200, plus explicit unresolved status. The C7 importer reconciles a complete seven-account GST schedule; incomplete nonzero schedules are refused, and absent/incomplete zero schedules remain unresolved. Owner decisions: C6 settlement remains available when no opening exists in a fresh database; an unresolved opening blocks settlement; only owners/managers may post an opening or migration import.
- Claude's independent audit follow-up fixes: unresolved GST is not displayed as zero in reconciliation; blank workbook debit/credit cells cannot attest zero; GST per-head amounts are capped at C6's 100,000,000,000-paise limit; and the settings status must match the opening journal memo marker. C6 remains available with no opening entry in a fresh database, as the owner decided. Opening and migration posting now require an active owner or manager.
- **Released (2026-11-17):** commit `ab57293f0cac8a055f628f2ccc3a93db29b807d2`, tag `regular-gst-opening`. Complete backend suite: **934 passed, 1 skipped, 2 warnings**; standalone frozen-schema guard: **173 passed, 0 failed**; frozen schema hash unchanged. The 2 warnings are the Starlette/AnyIO deprecation and pytest cache write denial in the workspace.
- **M4 release:** committed and tagged `m4-read-only-reports`; Claude's independent audit PASS; the recommended hard-coded non-zero trial-balance assertion was added and focused tests rerun. The current release source includes the authenticated, read-only `/api/reports/trial-balance` route.
- **Combined test candidate (2026-11-20):** includes sales receipts and credit/debit operational notes, company profile, day-close UI, appearance/theme, and stock/purchases UI. The sales-receipt endpoint has an independent PASS re-audit; current local evidence does not establish that the later credit/debit note routes were in that audit scope. Company profile received an independent PASS after FIX. Day close and stock/purchases UI still need independent audits; appearance/theme has not been independently audited. No release tag exists for this combined candidate.
- **Candidate test gate:** owner-reported Windows suite: 956 passed, 1 skipped, 1 warning in 228.91s from the working folder. This is not yet evidence from a clean clone of the candidate commit. Fresh-clone install, Alembic upgrade, full suite, standalone schema guard, and frozen schema hash verification must pass before tagging. See `docs/TEST_CANDIDATE_MANIFEST_2026-11-20.md`.
- **Prior M6 ZIP:** `output/AxomKartV4_M6_Test_Candidate_20261119.zip` is a historical receipt-only test package over the M4 baseline. It is not the current combined candidate and must not be used as its release artifact. The combined candidate is not yet committed, tagged, or packaged.
- **Next work:** complete the explicitly scoped baseline commit, independently audit day close and stock/purchases UI (and confirm note-route audit coverage), then run the clean-clone verification gate before creating a tag and release Git bundle. Expenses/P&L remains design-only. GST invoices/reports remain out of scope for live filing, and Composition remains out of scope unless the owner asks for it.

## Project rules

Stability → correctness → simplicity → usability → automation → extras. Treat AI-produced code as a proposal until independently audited. One module at a time; tests first; no schema change without explicit approval and a new freeze. Create and verify a fresh Git bundle after each module is committed and tagged.
