# AxomKart V4 build list

Updated: 2026-12-11

This is the working build list for the owner's V4 shop and self-filing goals. V3 reference: `AxomKart_V3_5_66.zip`, including the clean workbook, Apps Script, Excel VBA and changelog. The V3 workbook's sheet names are useful feature references; V4 should implement equivalent workflows where they are needed, not reproduce spreadsheet tabs literally.

Build related work as reviewed groups, with tests first. Keep tax, accounting and security designs separate from implementation. Do not call V4 ready for live GST filing until the filing workflows are implemented, reconciled against sample transactions, and checked against current GST Portal requirements.

## Completed or already present in V4

- Purchase returns screen and retry protection have been implemented and released in the purchase-returns bundle.
- Owner-facing user administration is implemented: create/deactivate users, assign roles, set/reset PINs, and unlock/reactivate users. Master deactivation/reactivation is restricted to owner/manager.
- Checkout sales approvals are implemented for the current discount, stock and place-of-supply checks. The corresponding refusal and audit behavior is covered by the current branch's test work.
- G3 tax-invoice-first print actions and the “NOT A TAX INVOICE” receipt label are implemented.
- A5 landscape and portrait tax invoices, receipt identity, readable A5 receipt pagination, and explicit original/duplicate print choices are implemented. The owner reports the print menu and smoke checks pass. A4 and 80 mm GST invoices remain open.
- Core sales, purchases, sales returns/voids, customer receipts, supplier payments, expenses/P&L, stock/expiry, stock adjustments, company profile and day close screens exist.
- POS product search/category filtering, stock visibility, keyboard navigation, add-product sound, single-tender auto-fill, and automatic earliest-expiry batch selection are present; owner smoke checks passed. Physical scanner/printer checks remain pending hardware.
- Company profile supports optional bank details on A5 GST tax invoices. CLI backup/restore, cash-to-bank, bank-to-cash and owner drawings are present.
- P1G2 GST foundations include UQC mapping, HSN summary and invoice buyer/place-of-supply data. These do not constitute complete GST return filing or IGST support.

## Current release status

- Current tested code checkpoint: commit `6e82e468bd8e1284ce17d5f0b92d445eade62d8f` on `codex/pos-expiry-browsing`; full-history bundle verified as `AxomKartV4-latest-tested-2026-12-11.bundle`.
- Owner-reported smoke checks passed for the current user-facing fixes. Hardware checks for barcode scanner and thermal printer are intentionally deferred until those devices are purchased.
- This checkpoint is not qualified for live GST filing. The GST filing group remains the highest-priority design and implementation track.

## Priority 1: qualify V4 for live shop use and self-filing

Build these as five related groups. If V4 is not ready by opening, keep using the established V3 workflow until these acceptance checks pass.

1. **Sales approvals and user administration — COMPLETE for current scope**
   - Complete: owner-facing user screen supports create/deactivate, role assignment, PIN set/reset, unlock, and reactivation with safeguards and audit history.
   - Complete: checkout exposes owner/manager approval for negative stock, high discounts and buyer GSTIN/place-of-supply checks; server-side refusal and audit behavior are implemented.
   - Resolved: owner/manager-only master deactivation/reactivation policy is applied to both actions.

2. **GST data readiness and GST reporting — IN PROGRESS / NOT READY FOR FILING**
   - Partially implemented: customer GSTIN/state/address and invoice-time buyer/place-of-supply snapshots, HSN/UQC mapping, HSN summary, tax invoice output, and legacy-bill handling foundations exist. Reconcile these against the latest V3 workbook and the owner's self-filing workflow.
   - Owner decisions recorded: support shop pickup and domestic delivery within/outside Assam; allow registered and unregistered buyers; snapshot per-bill delivery details (prefill from customer master and optionally update it); refuse GSTIN-state/delivery-state mismatch pending review; defer export, SEZ and other special supplies. Use taxable-with-rate, nil-rated, exempt and non-GST item categories; allow legacy numeric 0% sales but block filing readiness/export until classified.
   - Before tax coding, complete the calculation/accounting proposal and obtain separate approval for the needed schema migration. Implement IGST on V4 sales and returns with immutable transaction snapshots, tax calculation/rounding, ledger postings, voids/returns and invoice effects.
   - Separately continue the owner's planned IGST work on V3 as a parallel/reference path. Keep calculations and test examples comparable between V3 and V4.
   - Build the GST reporting group: GSTR-1 B2B, B2CS/B2CL, credit/debit notes, nil-rated/exempt/non-GST summary and reconciliation; GSTR-3B; GSTR-2B matching and “not in 2B”; GST monthly/summary reports; and HSN summary/export. The current portal guide classifies ordinary taxable interstate B2C invoices over ₹1,00,000 as B2CL from August 2024; recheck threshold/rules before release. Reuse V4 GST workings where correct, but do not treat that backend report as a complete filing export.
   - Current portal requirements to include in the design: GSTR-1 Table 12 separates B2B and B2C HSN summaries, and Table 13 document details are mandatory from the May 2025 return period. Recheck portal instructions at implementation/release time: [GSTR-1 portal guide](https://tutorial.gst.gov.in/userguide/returns/Creation_of_Outward_Supplies_Return_in_GSTR-1.htm), [Table 12 advisory](https://tutorial.gst.gov.in/downloads/news/updated_advisory_hsn_table12_25042025.pdf).
   - Validate intra-state, inter-state, returns, credit notes, rounding, periods and totals against synthetic cases and owner-provided sample bills. Confirm current portal fields and filing rules before release.

3. **Owner dashboard and close-of-day reporting — NOT STARTED / DAY CLOSE EXISTS**
   - Create a consolidated owner dashboard comparable to V3 Dashboard and Owner_Summary: sales/bills and payment modes, returns, cash expected, customer/supplier balances, stock value/reorder/negative-stock warnings, GST position and profit indicators.
   - Extend the existing Day close only where needed to summarize sales, returns, receipts, supplier payments, expenses, cash movements and counted-versus-expected drawer cash.
   - Add date-range/month comparison and revenue trends. Clearly distinguish ledger-backed figures from estimates and avoid double counting.

4. **Accounting reports and party ledgers — PARTIAL FOUNDATIONS**
   - Printable customer and supplier statements: opening balance, dated source vouchers and references, debit/credit, running balance and closing balance; read-only PDF/print output.
   - Customer overpayment refunds and supplier advance refunds: provide owner-authorized, auditable cash/bank payout workflows for unallocated party credits, with vouchers, balanced journal entries and party-ledger updates. Validate available credit/advance and prevent duplicate or excess refunds.
   - Add customer and supplier aging, follow-up history, and optional WhatsApp reminder links (manual launch only; no automatic sending).
   - Complete the owner-facing accounting reports: cash book, general ledger, account summary, trial balance, P&L, balance sheet, and financial-year close/history. Provide period filters and reconciliation checks.
   - The journal and trial-balance backend foundations exist; build/review the required screens and report coverage. Add controlled journal vouchers for adjustments with balanced-entry validation, permissions, period locks, audit history and reversal/correction behavior.

5. **Inventory, purchasing and margin control — IN PROGRESS**
   - Reorder suggestions and supplier-grouped draft purchase orders with review before issue/receipt.
   - Stocktake with counted-versus-book quantities and approved, ledger-posted adjustments.
   - Low-stock, expiry, slow-stock and price-change alerts; include product profitability and ABC analysis with clearly stated cost/margin methods.
   - Cash-to-bank, bank-to-cash and owner drawings are present. Reorder suggestions, draft purchase orders, stocktake, slow-stock alerts, price-change alerts, profitability and ABC analysis remain open.

## Priority 2: V3 workflow parity and operational resilience

6. **Customer offers and communications — NOT STARTED**
   - Offers and loyalty earn/redeem rules in checkout, with reviewable calculations and return handling.
   - WhatsApp receipt/share and UPI payment links, launched by the user and protected against accidental duplicate sends.
   - Review customer khata lookup/statement flow against V3 and connect it to the printable ledger group above.

7. **Product tools and data exchange — IN PROGRESS**
   - POS barcode lookup is implemented for Enter-based input; verify scanner behavior on the shop device when the scanner is purchased. Printable barcode labels remain open.
   - Manage product units as a master list where needed, while retaining safe custom entry behavior.
   - ERPNext export and controlled CSV/Excel export of masters and transactions.
   - Sales/purchase staging and mobile-bill import/export workflows only if the owner still uses those V3 paths; define validation and duplicate protection first.

8. **Backup, recovery and daily operation — PARTIAL (CLI SUPPORT EXISTS)**
   - Rehearse backup and restore on a disposable database, including the matching authentication key, and record recovery steps before launch.
   - Add an in-app backup/restore flow after the CLI procedure is tested. Make restore reviewable and recoverable; retain the tested CLI path until the UI is verified.
   - Add restore-verification reminders and a system-status/audit view for the owner, including negative-stock override history.
   - Provide a Windows first-run installer/launcher, desktop shortcut, safe update procedure and clear database location.

## Priority 3: print, phone and optional interface features

9. **Print-format choices — PARTIAL (A5 VERIFIED; MORE FORMATS/HARDWARE OPEN)**
   - Keep the verified A5 landscape and portrait tax invoices and existing A5/80 mm sales receipts.
   - Add A4 GST tax invoice and 80 mm GST tax invoice formats, plus a default-format setting and clear per-print choices. Review orientation, pagination, copies and printer output for each format.

10. **Secure phone access and product images**
   - If phone access is part of the shop workflow, design and audit HTTPS, host/cookie/security settings and shop-network restrictions before enabling LAN access.
   - Product images on the POS are optional: support an image per product with a compact fallback, and review storage, backup and performance.

11. **Fixed assets and other accounting extensions**
   - If required by the shop, design a fixed-asset register, capitalization, depreciation and disposal workflow, including account and schema review.

## Priority 4: optional interface customization

12. **Theme and element customization — LOWEST PRIORITY / OPTIONAL**
   - Add a manageable theme editor for light/dark mode and user-selected accent/element colors, including a separately configurable POS price color so prices can stay green without changing with the global accent.
   - Offer a small, safe set of text-size and emphasis controls (normal/bold/italic) for selected interface elements; keep legibility, contrast, and layout limits built in rather than allowing arbitrary CSS.
   - Persist preferences per user or device only after deciding which behavior is wanted; retain named presets and a one-click reset. This is worthwhile but should follow core accounting, GST, inventory, and operational work.

## Conditional and release checks

- The 80 mm printer check is required only if the shop will use that printer; it has not been verified on the shop printer.
- Complete the shop's backup/restore rehearsal and verify the real Windows startup path before live use.
- A passing test suite or printed invoice alone does not establish GST filing readiness. Complete the GST group and reconcile it to sample transactions and current portal requirements.
- Refresh this list after each release; older V3/V4 parity audits used V3.5.57-1 and are historical evidence, not the current baseline.

## Recommended next sequence

1. Finish the GST design gate: review the IGST design and its owner decisions, confirm data requirements from the V3 workbook, and verify current GST Portal reporting fields before implementation.
2. Implement and reconcile IGST sales/returns plus the GST reporting group as separately reviewed slices; do not enable filing claims until sample cases tie out.
3. Build the owner dashboard and complete day-close summaries.
4. Complete printable customer/supplier statements and owner-facing accounting reports.
5. Add reorder and stocktake workflows, then complete operational recovery/installer work.
6. Defer scanner and physical printer checks until hardware is available; treat A4/80 mm GST printing and optional features as later slices.
7. Consider the theme editor only after the operational and compliance groups are complete.
