# AxomKart V4 combined test candidate — 2026-11-21 (evidence updated 2026-11-27)

This is one combined candidate baseline so the test result applies to the complete tree. It is not a release or approval for live GST billing.

## Test evidence

- **Current (2026-11-29), out-of-state buyer GSTIN warning, commit `1c25195`, tag `out-of-state-gstin-2026-11-29`:** Codex Windows full run: frontend suite **105 passed, 0 failed**; backend suite **1,168 passed, 1 skipped**; schema contract check **173 passed, 0 failed**; frozen `schema.sql` hash unchanged. Independent audit: PASS, no defects (Linux run 1,166 passed, 3 skipped).
- **Previous (2026-11-28), customer tax-identity lock, branch `v4/customer-lock`:** full Windows run at `4f7935f`: backend suite **1,131 passed, 1 skipped**, 1 non-failing deprecation warning; schema contract check **173 passed, 0 failed**; frozen `schema.sql` hash unchanged. Follow-up `5b46750` (frontend test and cache token only): frontend suite **99 passed**. Independent audit of `7b74f1d` and `4f7935f`: accept. Rerun the full suite on the branch tip before tagging.
- **Previous (2026-11-27), commit `b0943c29c63c4e27e99e2080e0a2c5d7473773fc`, tag `gst-screen-backlog-2026-11-27`:** local full-suite run: frontend suite **92 passed**; backend suite **1,110 passed, 1 skipped, 1 deprecation warning**; schema contract check **173 passed, 0 failed**; frozen `schema.sql` hash unchanged at `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`. Local checkout run, not a fresh clone. The entries further below are the earlier 2026-11-21 evidence and are kept as history.
- Fresh-clone verification at code commit `ffd0c51caef18362a2cbf8bb545f323ebcb3fb65`, Python 3.13.17: pinned requirements installed successfully; Alembic upgrade reached `0001_schema_baseline`; backend suite **966 passed, 1 skipped, 2 warnings in 315.63s**; standalone Node money-parser suite **5 passed**; standalone frozen-schema guard **173 passed, 0 failed**.
- Warnings: existing Starlette/AnyIO `BlockingPortal` deprecation and pytest cache permission warning outside the clone. The fresh clone was clean after removing its temporary Alembic database.
- The frozen `schema.sql` hash is `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`.
- Earlier candidate tag: `combined-test-candidate-2026-11-21`.
- Expenses & P&L fresh-clone verification at code commit `e04531645c95afcbbff8217ebd127e8523e025ed`: backend suite **1,001 passed, 1 skipped**; standalone Node tests **7 passed**; frozen-schema guard **173 passed**; schema hash unchanged at `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`. The owner confirmed the browser smoke test passed on disposable data. The annotated tag `expenses-pnl-2026-11-21` will identify the following docs-only manifest commit.

## Included pieces and review status

| Piece | Status and limits |
| --- | --- |
| Sales receipts | Independently re-audited **PASS**. Owner confirmed A5 print, partial-return reprint, and void-print refusal. The 80 mm printer remains untested. |
| Credit/debit note routes | Independently audited **FIX**, with rendering, escaping, totals, authorization and no-write regression tests added in `08ab1bd` and verified in the clean clone. These are operational copies, not GST tax documents. |
| Sales-return settlement and supplier-payment retry limits | Store credit on a cash-paid customer bill is allowed and creates a customer advance. Supplier-payment creation requires an `Idempotency-Key`, checks the accounting-period lock before a first post, and stores the create-time response snapshot for replay in existing idempotency/audit records; allocations remain unchanged, and their unique `(payment_id, purchase_id)` constraint rejects duplicate pair allocations. The browser key is in-memory only and is lost on reload, so after an unclear response the payment list should be checked before re-entry. Purchase-return retries remain a documented limitation. |
| Company profile | Independent **PASS after FIX** cycle; included in the fresh-clone verification above. |
| Day close | Independent audit **PASS**; the same-day sale followed by an approved repeat-close regression test is included and passed in the fresh-clone verification above. |
| Stock and purchases UI | Independently audited **FIX**; viewer authorization, cash floor, future-date guard, parser validation and a competing cash-payment regression were applied in `08ab1bd`, `597a670` and `ffd0c51`, then passed in the fresh-clone verification above. |
| Appearance/theme | Included and visually exercised; **not independently audited**. |
| Expenses & P&L | Independently reviewed in two patch rounds with no remaining findings. Fresh-clone suite, Node tests, and schema guard passed as recorded above; browser smoke test passed on disposable data. No schema hash change. |
| Supplier-payment idempotency (2026-11-22) | Creation requires an `Idempotency-Key`; fresh-clone backend suite 1,014 passed, 1 skipped at tag `supplier-payment-idempotency-2026-11-22`. Covered by the 2026-11-27 run. |
| Sale idempotency P0, P1a discounts and split tender, bank withdrawal `BW-`, barcode scan | Tags `sale-idempotency-p0-2026-11-22`, `till-p1a-2026-11-24`, `till-bank-withdrawal-2026-11-24`, `till-barcode-scan-2026-11-24`. Covered by the 2026-11-27 run; independent audit status is not recorded in this manifest. |
| GST workings report, Slice A (backend) and Cash & bank screen | `0730c48`, `de716fc` (tag `till-gst-slice-a-2026-11-25`) and `edaf64e` (tag `till-cash-bank-2026-11-26`). Covered by the 2026-11-27 run; independent audit status is not recorded in this manifest. |
| GST screen and backlog fixes (frontend) | Tag `gst-screen-2026-11-27`: audited **PASS**, browser smoke tests passed on an isolated scratch database. Backlog fixes at `b0943c2` (tag `gst-screen-backlog-2026-11-27`): audited **PASS**, frontend suite 92 passed. Frontend only; backend and `schema.sql` unchanged. Not approval for GST filing. |
| Customer tax-identity lock (GST invoice step 1) | Commits `7b74f1d`, `4f7935f`, `5b46750` on branch `v4/customer-lock`. Independent audit: accept (findings fixed: voided-bill test, stale `/locks` response guard and tests, legacy-data comment, cache token). Windows full run at `4f7935f`: 1,131 passed, 1 skipped; schema contract 173/0. No schema change. Not approval for GST filing. |
| Out-of-state buyer GSTIN warning (GST invoice step 2) | Commit `1c25195`, tag `out-of-state-gstin-2026-11-29`. Independent audit: PASS, no defects. Windows full run: frontend 105, backend 1,168 passed / 1 skipped, schema contract 173/0. Warning and approval only; tax unchanged (no IGST). No schema change. Not approval for GST filing. |

## Candidate boundaries

- The frozen schema, requirements, and Alembic baseline are unchanged.
- This candidate remains single-shop and loopback-only.
- Final code verification was performed at `ffd0c51caef18362a2cbf8bb545f323ebcb3fb65`; the tag names this candidate after the manifest-only commit. The candidate remains single-shop and loopback-only and is not approval for live GST billing.
