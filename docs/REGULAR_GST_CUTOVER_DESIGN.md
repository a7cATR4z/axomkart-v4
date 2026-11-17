# Regular GST cutover and migration design

**Status:** owner-approved code-only proposal. Follow-up audit fixes were verified on 2026-11-17: the full suite returned 934 passed, 1 skipped, 2 warnings; the standalone schema guard returned 173 passed, 0 failed; and `schema.sql` retains the frozen SHA-256. The changes remain uncommitted and untagged. No schema or migration change is made or authorized; the schema freeze remains in force. Tax eligibility and treatment are not determined here.

## Approved approach

Follow the established ERP migration pattern: keep the cutover ledger balances separate from detailed supplier invoices, stock and party balances. V4 supports aggregate opening GST amounts without a schema change because its frozen schema already has GST ledger accounts and general journal lines. This code-only extension is authorized; it does not establish tax treatment or invoice eligibility.

Use two mutually exclusive ways to represent each part of the pre-launch position:

1. **Opening ledger balance:** for a verified tax balance at the cutover date that needs to carry forward, such as available ITC by head. It is an opening accounting amount, not an invoice and not a claim that every invoice is eligible.
2. **Detailed purchase transaction:** for an invoice that must remain in V4 with its supplier invoice number, date, item lines, tax snapshot, stock and payable/payment details. Any amount already represented by this purchase must be excluded from the opening GST, stock and supplier balances.

The owner must choose the route from the invoice, filing and GST Portal records. A single invoice amount must never be entered through both routes.

## V4 source findings

- Frozen baseline in this workspace: C8 `da8ca8e`; schema SHA-256 `35e06272409417af5c5edfbb6179da4d148874a937b8a7f0c6911b399d57b4c1`.
- `schema.sql` already defines Input CGST/SGST/IGST accounts `1201–1203`, Output CGST/SGST/IGST `2100–2102`, and GST Payable `2200`. `journal_lines` can post to any of those existing accounts. No table or column is obviously required for a per-head opening journal.
- `/api/opening` accepts cash, bank, stock lines, GST opening balances or an explicit unresolved status, and an equity account. `opening._post_locked` also reads customer and supplier opening balances. It creates one balanced opening journal, and refuses if any stock movement or journal already exists. Only an active owner or manager may post.
- C7's workbook importer compares account rows with the balances V4 would post, including a complete seven-head GST schedule, and rejects a mismatch before writing. Blank GST debit/credit cells are refused rather than treated as zero. Complete and correctly sided nonzero schedules are accepted; partial nonzero schedules and wrong-side balances are rejected before writing.
- C6 reads ITC availability from `1201–1203`, output liability from `2100–2102`, and payment liability from `2200`. Posting verified opening amounts to those accounts would make those balances visible to C6. C6 records accountant-entered set-off figures; it does not calculate the statutory allocation order.
- A normal purchase posts invoice tax and supplier balance and adds stock. The purchase journal date is the supplier `bill_date`. Opening must be posted first, so purchase-first migration is not available. The correct way to import a pre-launch invoice after opening, especially if its invoice date is before the opening date or its return period is already filed, still needs a focused design check.
- Supplier opening balances are currently totals per supplier, not bill-by-bill outstanding invoices. The invoice-level purchase route is needed if bill aging/payment allocation must be preserved.

## Code-only opening extension (verified; uncommitted)

The existing one-time opening request and importer now post verified balances through the existing accounts, in the same atomic opening journal:

- Input-credit balances by head: debit `1201`, `1202`, `1203`.
- Un-set-off output balances by head, if any at cutover: credit `2100`, `2101`, `2102`.
- GST already set off but unpaid at cutover: credit `2200`.
- Existing cash, bank, inventory, customer/supplier balances and equity remain handled by their current paths.

The V3 importer recognizes a verified GST position only when the workbook explicitly includes all seven GST account rows, including zero rows, and both debit and credit cells contain explicit numeric values. A blank cell cannot attest zero. A partial nonzero GST position is rejected before any write. If the workbook has no GST rows or an incomplete all-zero set, it records the position as unresolved and warns; missing accounts are not treated as verified zero. Each head is capped at 100,000,000,000 paise, matching C6's per-head limit.

The opening API accepts an explicit cutover choice: **verified balances entered** or **position unresolved**. There is no opening form in the frontend; the V3 import tool is the available guided workflow. An omitted field is recorded as unresolved, never verified zero. The opening journal memo and a `settings` row record the status, and C6 accepts the status only when both markers agree. C6 set-off, correction and payment are blocked when an opening is unresolved. With no opening entry in a fresh database, existing C6 behavior remains available, per the owner's decision. Once an unresolved opening is posted, resolution currently requires restoring a pre-opening backup and posting/importing verified balances. Verified zero requires explicit zero amounts for every GST head. Amounts use strict integer paise; no floats or arbitrary account codes are accepted. Only an active owner or manager may post an opening or migration import.

All opening lines and stock/party balances post atomically. The existing equity/suspense balancing rule must still reconcile to the source trial balance; the software must not use equity or suspense to conceal an unexplained difference. The importer must show the account-by-account comparison and leave the database unchanged on mismatch.

### Limits and remaining verification

- Account `2200` is a combined payable account. It does not preserve an opening CGST/SGST/IGST payable split. The opening API accepts separate output balances on 2100–2102; no allocation is guessed into 2200.
- Tax-head balances are ledger summaries, not invoice-level tax history. Reports must distinguish opening/carry-forward amounts from current-period purchase tax where the applicable report requires that distinction.
- Whether a pre-launch purchase belongs in V4 as a detailed purchase transaction depends on its invoice date, whether its tax was already included in a filed return, the cutover date, and whether the corresponding stock/payable is included in opening balances. These facts are not yet known.
- Do not enter the same invoice's tax as both a purchase line and an opening ITC balance. Likewise, do not count its stock or supplier payable both in the purchase and in opening balances.
- This design does not establish ITC eligibility, treatment of unpaid invoices, or the correct return period. The owner will verify those from authoritative guidance and records.

Opening reconciliation marks an unresolved GST position `complete=false`; its `ok` flag only means no mismatch was found among compared figures. Consumers must check both. The importer CLI exits 4 when the comparison is incomplete. For a verified opening without a workbook, reconciliation displays the posted GST amounts rather than dashes.

## Detailed pre-launch invoice path

Before adding any invoice import, decide which invoices need transaction-level history in V4. For each such invoice, preserve supplier, supplier invoice number/date, items, quantities, taxable value, tax rate and tax heads, total, payment/outstanding, stock batches and any return. Reconcile imported purchase journals, stock and supplier balance to the opening schedule.

The first implementation review should check:

1. Whether `bill_date` can be earlier than the opening date and how period locks treat that case.
2. Whether already-filed periods can be represented without causing a report to count their GST again.
3. How to distinguish migrated historical purchases from purchases reported by V4 in a new filing period, without adding a schema field.
4. Whether the atomic C7 importer can post the opening entry first, then any approved historical purchase documents, and still reconcile/rollback as one operation.

Until those checks are completed, do not bulk-post pre-launch invoices into V4 or invent a date adjustment.

## Acceptance test plan (verified on 2026-11-17)

1. **Input validation:** GST fields require an explicit status; unresolved is not treated as zero; verified zero is explicit; amounts reject negatives where prohibited, floats, booleans and unknown account codes.
2. **Opening journal:** each supported head posts to its existing account with the correct side; the single journal balances; existing cash, bank, inventory, customer and supplier behavior remains intact.
3. **Atomicity:** an invalid line or account/trial-balance mismatch leaves no journal, stock movement, master or partial opening GST amount.
4. **C6 integration:** opening ITC is included in each tax-head availability; opening output is visible by head if supported; `2200` opening payable is visible to payment limits; excess-credit set-off and excess payment remain refused.
5. **C7 importer:** nonzero supported GST rows import and reconcile; unsupported rows give a clear preflight error; zero rows do not imply that an unresolved position is confirmed zero; failures leave the empty target unchanged and retryable.
6. **No double-counting:** a detailed purchase contributes its stock, input tax and supplier balance once; the same values cannot also be counted in opening figures. Include paid and unpaid invoice cases and a return if the transaction route is approved.
7. **Migration report:** cutover trial balance, per-party payables, stock quantity/value, GST tax-head balances and C6 position reconcile to the accepted source schedule.
8. **Release gate:** run the full backend suite and frozen-schema guard from a clean extraction; verify the frozen schema hash is unchanged. No tag until tests pass and the change is audited.

## Future ERPNext migration

No V4-to-ERPNext export exists today. Preserve stable party/item codes, supplier invoice references and dates, line tax snapshots, payment allocations, returns, batch data, opening trial balance and the cutover source schedule. A later export can map masters and transaction CSVs to ERPNext's Data Import templates, while opening stock, residual ledger balances and unpaid invoices use their appropriate opening tools. ERPNext's opening-invoice tool does not recreate original tax/item history, so use detailed transaction imports where that history must be retained. Validate totals in a disposable ERPNext company before any live import.
