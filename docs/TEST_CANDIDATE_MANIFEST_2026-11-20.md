# AxomKart V4 combined test candidate — 2026-11-20

This is one combined candidate baseline so the test result applies to the complete tree. It is not a release or approval for live GST billing.

## Test evidence

- Owner-reported Windows run from the working folder: **956 passed, 1 skipped, 1 warning in 228.91s**.
- This is not yet a run from a clean clone of the candidate commit. Fresh-clone installation, Alembic upgrade, full suite, standalone schema guard, and schema hash verification remain required before tagging.
- The frozen `schema.sql` hash is `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`.

## Included pieces and review status

| Piece | Status and limits |
| --- | --- |
| Sales receipts | Independently re-audited **PASS**. Owner confirmed A5 print, partial-return reprint, and void-print refusal. The 80 mm printer remains untested. |
| Credit/debit note routes | Owner supplied operational note samples. The receipt audit note does not establish that the later note endpoints/renderers were included in its audit scope; that coverage remains to be confirmed. These are operational copies, not GST tax documents. |
| Sales-return settlement and supplier-payment retry limits | Store credit on a cash-paid customer bill is allowed and creates a customer advance. Supplier payment creation and allocations have no idempotency key; duplicate-posting risk is documented and awaits the owner's decision. |
| Company profile | Independent **PASS after FIX** cycle. The owner-reported 956-test Windows run includes the two regression tests; exact-commit verification is pending. |
| Day close | Included and covered by the owner-reported suite and manual screen use; **independent audit pending**. |
| Stock and purchases UI | Included and covered by the owner-reported suite and owner walkthroughs; **independent audit pending**. |
| Appearance/theme | Included and visually exercised; **not independently audited**. |

## Candidate boundaries

- The frozen schema, requirements, and Alembic baseline are unchanged.
- This candidate remains single-shop and loopback-only.
- Do not tag until day close and stock/purchases UI audits pass, note-route audit coverage is confirmed or reviewed, and the clean-clone checks above pass.
