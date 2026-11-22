# AxomKart V4 combined test candidate — 2026-11-21

This is one combined candidate baseline so the test result applies to the complete tree. It is not a release or approval for live GST billing.

## Test evidence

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

## Candidate boundaries

- The frozen schema, requirements, and Alembic baseline are unchanged.
- This candidate remains single-shop and loopback-only.
- Final code verification was performed at `ffd0c51caef18362a2cbf8bb545f323ebcb3fb65`; the tag names this candidate after the manifest-only commit. The candidate remains single-shop and loopback-only and is not approval for live GST billing.
