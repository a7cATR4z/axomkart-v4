# Regular GST Workings Report — Slice A Test Plan

**Status: FROZEN — 2026-11-22.** The owner-approved response shape and decisions are recorded below. This plan turns the Slice A design and approved owner choices into deterministic, synthetic API acceptance cases. It does not use the launch-review workbook or V3.5.43 source data. No schema, migration, dependency, or existing-screen change is assumed. Freezing this plan does not authorize writing or running tests, implementation, or screen changes; those require separate approval.

## Test approach

- Every test case starts from a freshly built copy of the base fixture; additions, master edits, and deliberately corrupted rows are local to that test's database. Shared expected totals below describe only the untouched base fixture. Prefer existing service/API helpers to create posted documents and journals. Use direct controlled fixtures only for unreachable corruption cases. Before report assertions run, independently sum saved source rows and journal lines and confirm every declared fixture total balances.
- Tests are API-only. Assert the proposed endpoint `GET /api/reports/gst-workings`; the report page is not part of this design slice and needs its own proposal before UI tests.
- Freeze the clock explicitly. Code evidence: sales use `billing.now_ist()` both for `bill_at` and journal `entry_date`; sales and purchase returns use their service `now_ist()` for return timestamp and journal `entry_date`; purchases use caller-supplied `bill_date` as journal `entry_date` while `purchasing.now_ist()` timestamps stock movement; opening uses `as_of`; GST set-off and its reversal/replacement use `period_end`; GST payment uses `support.today_ist()`. Patch those imported call sites where needed and assert journal `entry_date == document business date` for every base document. The report service must expose a small IST-today function tests can patch for current/future period validation. For boundary tests, freeze to `2026-11-30 19:00:00 UTC` / `2026-12-01 00:30:00 IST`.
- All table values below are integer paise; quantities are milli-units; rates are basis points. HSN labels are deliberately synthetic (`TEST-HSN-A`, `TEST-HSN-B`), not tariff classifications.
- Never compare against the workbook or a V3 golden until it has been confirmed safe, sanitized, and authoritative. Use synthetic expected values only.

## Shared synthetic fixture

Use this base fixture for grouping, filtering, tax bridge, and access tests. The report reads saved line amounts; it must not recalculate them from current product data.

### Sales and returns

| Ref | Business date | Classification | Taxable | Rate | CGST | SGST | IGST | HSN | Notes |
|---|---|---|---:|---:|---:|---:|---:|---|---|
| S-101 | 2026-05-15 | B2C | 100,000 | 1,800 bp | 9,000 | 9,000 | 0 | TEST-HSN-A | 5 units × ₹236 inclusive; one line |
| S-102 | 2026-05-20 | B2C | 20,000 | 500 bp | 500 | 500 | 0 | TEST-HSN-B | 1 unit × ₹210 inclusive; different rate |
| S-103 | 2026-06-30 | GSTIN exception | 10,000 | 1,800 bp | 900 | 900 | 0 | TEST-HSN-A | 2 units × ₹59 inclusive; current GSTIN value is `SYNTHETIC-NONBLANK` |
| SR-201 | 2026-05-25 | Inherits S-101 B2C | 20,000 | from saved line | 1,800 | 1,800 | 0 | inherited | 1 of 5 units returned in original month |
| SR-202 | 2026-07-02 | Inherits S-103 exception | 5,000 | from saved line | 450 | 450 | 0 | inherited | 1 of 2 units returned in later quarter |
| SR-203 | 2026-07-03 | Inherits S-102 B2C | 20,000 | from saved line | 500 | 500 | 0 | inherited | Full return in later quarter; produces a negative B2C rate row |
| S-104 | 2026-06-10 | B2C | 10,000 | 500 bp | 250 | 250 | 0 | TEST-HSN-B | 1 unit × ₹105 inclusive; voided in-period |
| S-105 | readiness-only case | B2C | 3,000 | 0 bp | 0 | 0 | 0 | TEST-HSN-A | 1 × ₹30.00, synthetic saved 0% line; separate database |
| S-106 | 2026-06-15 | B2C | 10,000 | 500 bp | 250 | 250 | 0 | TEST-HSN-B | 1 unit × ₹105 inclusive; fully returned without a void |
| SR-204 | 2026-06-16 | Inherits S-106 B2C | 10,000 | from saved line | 250 | 250 | 0 | inherited | Full return; no `bill_voids` row |

S-101 construction: 5 units at ₹236.00 inclusive and 18% yield taxable 100,000 paise and 9,000 paise CGST/SGST under the current `sales_math.py` inclusive formula. S-102 and S-103 quantities/prices are specified in the table. For S-104 void it on 2026-06-12 by calling the real void path; it must create one posted full sales return and one `bill_voids` row. The void service has no same-day-only rule; with default `require_pin_returns=Yes`, seed authenticated owner/manager users and make the owner self-approve or provide the manager's own test PIN through the API. S-106/SR-204 is a separate full return with no void row. A void counts once among all return postings and as a subset in the void count. Do not attempt a sales return on a pure-IGST sale: current V4 rejects it, and that behavior is outside this report fixture.

Do not insert a real-looking GSTIN. The customer service/schema accept a nonblank text marker; the report's test is about nonblank classification only. Do not use any GSTIN value from the V3.5.43 note.

### Stock and actor setup for fixture construction

Create synthetic items `TEST-A` (unit kg, HSN `TEST-HSN-A`) and `TEST-B` (unit kg, HSN `TEST-HSN-B`). Before the first sale, post a verified opening dated 2026-04-30 with stock 10,000 milli-units of TEST-A at 10,000 paise per unit (inventory value 100,000 paise); explicitly set all seven GST opening balances to zero. This opening stock is not a GST movement. Post P-301 on 2026-05-03 before sales to provide 5,000 milli-units of TEST-B; S-102, S-104 and S-106 each use one unit from that five-unit receipt. S-101 uses five units of TEST-A; S-103 uses two. Post P-302 before S-103 on 2026-06-30 in fixture order; the larger opening TEST-A balance independently covers S-103 and T04 without relying on a prior return. Returns restore the original lines' stock normally. T02 and other separately isolated sale fixtures must post opening stock for each fixture item before sale (at least 1,000 milli-units per one-unit line, at a stated unit cost, with all GST opening heads explicitly zero).

Seed four synthetic active users for role tests: owner, manager, cashier, viewer. Use the real login helper/API and test-only PINs. No real credentials are placed in this document.

The matching sales journals use the document numeric id as `source_ref`; sale output tax credits 2100/2101 and return tax debits those same accounts. S-103 and SR-202 must reconcile in the GSTIN-exception bucket, never B2C.

### Purchases and purchase returns

| Ref | Business date | Supply | Taxable | Rate | CGST | SGST | IGST | HSN | State |
|---|---|---|---:|---:|---:|---:|---:|---|---|
| P-301 | 2026-05-03 | Within Assam | 100,000 | 500 bp | 2,500 | 2,500 | 0 | TEST-HSN-B | Posted; quantity 5 × unit cost ₹200 |
| P-302 | 2026-06-30 | Inter-state | 50,000 | 1,800 bp | 0 | 0 | 9,000 | TEST-HSN-A | Posted; quantity 5 × unit cost ₹100 |
| PR-401 | 2026-07-03 | Inherits P-302 | 10,000 | from saved line | 0 | 0 | 1,800 | inherited | 1 of 5 units returned; partial |
| P-303 | 2026-05-08 | Within Assam | 25,000 | 500 bp | 625 | 625 | 0 | TEST-HSN-B | Draft; `create_draft` calculates and saves line/header values; no journal |

The matching purchase journals debit 1201/1202/1203 for tax and purchase-return journals credit those accounts. References match by numeric document id as text.

Fixture validation pins these journal source types from the current services: `sale`, `sales_return`, `purchase`, `purchase_return`, `opening`, `gst_setoff`, `gst_setoff_reversal`, and `gst_payment`. It also asserts every base document's `journal_entries.entry_date` equals its business date. The purchasing journal takes `purchases.bill_date`; the stock timestamp is a separate clock value. Only T19 deliberately creates a document/journal date mismatch.

Journal-date source evidence: `billing.py` derives sale date and journal date from the same `now_ist`; the two return services do the same for `return_at`; `purchasing.py` posts at `bill_date`; `opening.py` posts at `as_of`; `gst.py` dates set-off and correction entries at `period_end` and payments at `today_ist()`.

Period attribution rule: use the saved local business date from `bill_at` for sales, `return_at` for both return types, and `bill_date` for purchases; those timestamps/dates are created or interpreted as IST business dates. Use journal `entry_date` for ledger movement. Match every document to its own journal by `(source_type, source_ref)` before aggregation. A date mismatch is an exception on that document and remains visible even when the tax values agree; it must not be hidden by aggregate netting. The bridge is `B2C net + GSTIN-exception net = all-outward document net = matched document-journal movement` when no document exception exists.

## Expected base aggregates

- May 2026 B2C net outward: ₹800.00 taxable at 18% after SR-201 (₹144.00 total output tax), plus ₹200.00 taxable at 5% (₹10.00 tax). Combined B2C taxable is ₹1,000.00 and tax is ₹154.00 (₹77.00 CGST, ₹77.00 SGST). The May GSTIN-exception bucket is empty; S-103 is dated 2026-06-30 and appears in June.
- May sales document tax by head: S-101 ₹90.00 CGST and ₹90.00 SGST; S-102 ₹5.00 and ₹5.00; SR-201 subtracts ₹18.00 and ₹18.00. Document tax therefore ties to its own source journals.
- June 2026 contains GSTIN-exception sale S-103 and S-104/S-106, each fully returned. S-104 is a void; S-106 is a full return without a void record. July 2026 contains SR-202 in the exception bucket and SR-203 in B2C; May/June totals do not change when those later returns are posted.
- Purchase input tax per books for May: ₹25.00 CGST and ₹25.00 SGST. P-303 contributes zero to tax totals and one unposted-document count. June includes ₹90.00 IGST from P-302; July purchase return reduces IGST by ₹18.00.
- July B2C has a negative 5% row from SR-203: taxable −₹200.00, CGST −₹5.00, SGST −₹5.00. July exception net from SR-202 is taxable −₹50.00 at 18%, tax −₹4.50 per head. All outward is taxable −₹250.00, tax −₹9.50 per head.
- Across every period, assert the design bridge independently by head: B2C net + GSTIN-exception net = all-outward document net = matched source-journal movement, provided the per-document exception list is empty.

| Period | B2C taxable / CGST / SGST | GSTIN-exception taxable / CGST / SGST | All outward taxable / CGST / SGST |
|---|---:|---:|---:|
| May | 100,000 / 7,700 / 7,700 | 0 / 0 / 0 | 100,000 / 7,700 / 7,700 |
| June | 0 / 0 / 0 | 10,000 / 900 / 900 | 10,000 / 900 / 900 |
| July | −20,000 / −500 / −500 | −5,000 / −450 / −450 | −25,000 / −950 / −950 |
| Q1 FY 2026–27 | 100,000 / 7,700 / 7,700 | 10,000 / 900 / 900 | 110,000 / 8,600 / 8,600 |
| Q2 FY 2026–27 | −20,000 / −500 / −500 | −5,000 / −450 / −450 | −25,000 / −950 / −950 |

For Q1 HSN grouping, `TEST-HSN-A` at 18% has B2C taxable 80,000 paise and CGST/SGST 7,200 paise each; S-103 is excluded despite sharing that synthetic HSN/rate. Purchase per-books totals: May 2,500/2,500 paise tax by head, June 9,000 paise IGST, July −1,800 paise IGST; Q1 is 2,500/2,500/9,000 and Q2 is −1,800 IGST.

Expected GST-account document-journal movement, assuming the asserted date equality above (amounts in paise; debit/credit are gross, not net):

| Period | Account | Debit | Credit | Net (Dr − Cr) |
|---|---:|---:|---:|---:|
| May | 2100 | 1,800 | 9,500 | −7,700 |
| May | 2101 | 1,800 | 9,500 | −7,700 |
| May | 1201 | 2,500 | 0 | 2,500 |
| May | 1202 | 2,500 | 0 | 2,500 |
| June | 2100 | 500 | 1,400 | −900 |
| June | 2101 | 500 | 1,400 | −900 |
| June | 1203 | 9,000 | 0 | 9,000 |
| July | 2100 | 950 | 0 | 950 |
| July | 2101 | 950 | 0 | 950 |
| July | 1203 | 0 | 1,800 | −1,800 |

For the document fixture, also assert the rollforward identity at zero opening balance for accounts 1201–1203 and 2100–2102: opening signed balance + period debit − credit = closing signed balance. This is independent of the settlement fixture.

### Counts for the shared fixture

Counts below are by document business date (`bill_at` or `bill_date`) and return date (`return_at`); draft purchases are counted by their saved `bill_date`, not included in posted purchase/tax totals.

| Period | Posted sales | Return postings | Voids (subset) | Posted purchases | Purchase returns | Draft purchases |
|---|---:|---:|---:|---:|---:|---:|
| May 2026 | 2 | 1 | 0 | 1 | 0 | 1 |
| June 2026 | 3 | 2 | 1 | 1 | 0 | 0 |
| July 2026 | 0 | 2 | 0 | 0 | 1 | 0 |
| Q1 2026–27 | 5 | 3 | 1 | 2 | 0 | 1 |
| Q2 2026–27 | 0 | 2 | 0 | 0 | 1 | 0 |

### Opening, set-off, correction, payment, and ledger rollforward fixture

Use a separate database so these settlement entries do not alter the document totals above. Post a verified opening dated 2026-04-30 with cash 8,000 paise; input GST debit balances 1201=8,000, 1202=6,000, 1203=3,000; output GST credit balances 2100=12,000, 2101=8,000, 2102=5,000; and 2200=0. The GST plus cash debits total 25,000 paise, equal to the output credits; equity is zero. The opening is before May's reporting period.

For period end 2026-05-31, create a C6 set-off with credit used 1201=8,000, 1202=6,000, 1203=3,000 and payable CGST=4,000, SGST=2,000, IGST=2,000. These amounts equal each output head and balance the journal: Dr output 2100/2101/2102 by 12,000/8,000/5,000; Cr input 1201/1202/1203 by 8,000/6,000/3,000; Cr 2200 by 8,000. For this fixture's original + exact reversal + replacement, assert May gross movement as well as net:

| Account | Debits | Credits | Net (Dr − Cr) |
|---|---:|---:|---:|
| 2100 | 24,000 | 12,000 | 12,000 |
| 2101 | 16,000 | 8,000 | 8,000 |
| 2102 | 10,000 | 5,000 | 5,000 |
| 1201 | 8,000 | 15,000 | −7,000 |
| 1202 | 6,000 | 12,000 | −6,000 |
| 1203 | 3,000 | 6,000 | −3,000 |
| 2200 | 8,000 | 17,000 | −9,000 |

Total debits and total credits are each 75,000 paise.

Then correct that set-off before the period is locked: reduce CGST credit used to 7,000 and increase CGST payable to 5,000, leaving other figures unchanged. The correction reverses the original entry and posts a replacement, both dated 2026-05-31. Finally record a 3,000-paise bank GST payment on 2026-06-02.

Expected ending balances after the correction and payment (normal side stated):

| Account | Before May (opening) | May net movement | May close | June movement | June close |
|---|---:|---:|---:|---:|---:|
| 1201 Input CGST | Dr 8,000 | Cr 7,000 | Dr 1,000 | 0 | Dr 1,000 |
| 1202 Input SGST | Dr 6,000 | Cr 6,000 | 0 | 0 | 0 |
| 1203 Input IGST | Dr 3,000 | Cr 3,000 | 0 | 0 | 0 |
| 2100 Output CGST | Cr 12,000 | Dr 12,000 | 0 | 0 | 0 |
| 2101 Output SGST | Cr 8,000 | Dr 8,000 | 0 | 0 | 0 |
| 2102 Output IGST | Cr 5,000 | Dr 5,000 | 0 | 0 | 0 |
| 2200 GST Payable | 0 | Cr 9,000 | Cr 9,000 | Dr 3,000 | Cr 6,000 |

For every account and period, assert opening signed balance + period debit/credit movement = closing signed balance. Document tax is zero in this separate settlement-only fixture. The set-off, reversal, and replacement movements on 1201–1203 and 2100–2102 are classified as settlement/correction, not as document mismatches or unclassified movements. Payment is a separate row: it changes 2200 and Bank 1010, not document tax. An empty month may still have nonzero opening/closing balances; only its in-period document totals and movement totals are zero.

**Approved inside-period opening rule:** opening balance means entries dated before `start_date`; an opening journal dated within the requested period is shown as in-period movement, explicitly labelled `opening`. For the 2026-04-30 opening, Q1 opening at 2026-04-01 is zero. The `opening`-source portion of April movement is 1201 Dr 8,000; 1202 Dr 6,000; 1203 Dr 3,000; 2100 Cr 12,000; 2101 Cr 8,000; 2102 Cr 5,000 (all paise). April is otherwise empty, so its total equals that portion. Q1 total movement also includes May set-off/correction and June payment: 1201 Dr 16,000 / Cr 15,000 (net Dr 1,000); 1202 Dr 12,000 / Cr 12,000 (net zero); 1203 Dr 6,000 / Cr 6,000 (net zero); 2100 Dr 24,000 / Cr 24,000 (net zero); 2101 Dr 16,000 / Cr 16,000 (net zero); 2102 Dr 10,000 / Cr 10,000 (net zero); 2200 Dr 11,000 / Cr 17,000 (net Cr 6,000). Q1 closes 1201 Dr 1,000 and 2200 Cr 6,000. The test asserts these figures and the `opening` source label.

## Test cases and expected assertions

| ID | Scenario | Expected assertions |
|---|---|---|
| T01 | Inclusive-price arithmetic | Synthetic ₹650 inclusive at 5%. The current `sales_math.py` formula yields gross 65,000, CGST 1,548, SGST 1,548, taxable 61,904 paise. Assert those values once through the real sale service when tests are authorized; the report then uses persisted values without recomputing tax and matches the journal's 1,548-paise credit on each output head. No service/test run was performed for this document revision. |
| T02 | Rate grouping, HSN, multi-line | In an isolated fixture create one bill with: line A, 1 × ₹118 inclusive at 18% / `TEST-HSN-A` → taxable 10,000, tax 900/900; line B, 1 × ₹105 inclusive at 5% / `TEST-HSN-B` → taxable 10,000, tax 250/250; line C, 1 × ₹105 at 5% with null HSN (schema allows null) → taxable 10,000, tax 250/250. Assert separate rate rows, missing-HSN bucket, header totals (taxable 30,000; tax 1,400/1,400), and journal equality. Conditional/deferable if HSN grouping complicates Slice A. GSTIN-exception bills are excluded from B2C HSN rows. |
| T03 | Zero-rate readiness | S-105 has saved 0% and zero tax. A journal with no tax lines is a correct zero-tax match, not a missing-journal gap. Assert period `unresolved_zero_rate_lines` count, `operational_not_filing`, `filing_readiness=not_ready_to_file`, and a warning message `NOT READY TO FILE`; infer no nil/exempt classification. With no 0% lines, that count/reason is absent, but the report is still not labelled filing-ready. |
| T03a | Zero-rate line vs document count | Create one posted bill with two saved 0% lines and no tax lines. Assert `unresolved_zero_rate_lines=2` (line count), while the separate affected-document count is 1; both lines still match a journal with no GST lines. |
| T04 | GSTIN exception and return inheritance | S-103 and SR-202 stay in the exception bucket, excluded from B2C but included in the all-outward/document-journal bridge. After P-302 is posted, create a separate one-unit TEST-A bill dated 2026-07-01 linked to a customer with a synthetic nonblank GSTIN, then void it on 2026-07-02; its full return inherits the exception bucket. Use the authenticated API owner self-approval for the default return-approval setting. |
| T05 | Current-master edit behavior | Run report, change S-103's linked customer's GSTIN from the synthetic nonblank marker to blank, rerun: historical bill and linked returns reclassify using current master. Disclose non-reproducibility after edits. Never use a GSTIN-shaped value. |
| T05a | B2C identity edge cases | A walk-in bill with `customer_id = null` and a bill linked to a customer whose GSTIN is whitespace-only both classify as B2C. They reconcile to their own journals. |
| T06 | Saved item rate/HSN after master edit | After posting a bill, change the item's current rate and HSN, then return part of the bill. Report and return grouping continue using saved bill-line rate/HSN, not edited master data. |
| T07 | Same-period partial return | SR-201 reduces May by saved return values without changing original invoice count; per-document source-journal difference is zero. |
| T08 | Later-period returns | SR-202 reduces July in its inherited exception bucket. SR-203 reduces July B2C and creates a negative 5% net rate row. May/June remain unchanged. |
| T09 | Void vs ordinary full return | S-104 void creates exactly one return posting and one `bill_voids` row; S-106/SR-204 is a full return without a void row. June counts: 3 sales, 2 return postings, 1 void subset. Both offset tax once. |
| T10 | Purchase tax by head | P-301 contributes input CGST/SGST; P-302 contributes input IGST. Assert values and label “input tax recorded in books; eligibility not assessed.” |
| T11 | Same-period and later-period purchase returns | Add a May purchase and return it in May; input tax nets within May. PR-401 reduces July IGST only; June purchase period is not rewritten. |
| T12 | Draft purchase exclusion | P-303 draft has calculated tax values and bill date May 8 but no journal. It contributes no posted input tax and increments the May draft count exactly once. Draft count is scoped by saved `bill_date`. |
| T13 | Balanced per-head journal mismatch | In a fresh test DB, seed S-102 plus its altered journal directly (do not post a normal journal and try to edit it; posted lines are immutable). Give the seeded journal S-102's actual `(source_type, source_ref)` key so it matches that document and cannot be reported as an orphan. The balanced journal credits 2101 by 1,000 paise and has no 2100 line, instead of the saved 500/500 split. Assert `difference_paise = document_tax - journal_tax`: 2100 +500, 2101 −500. The journal stays balanced; no aggregate cancellation or write occurs. |
| T14 | Duplicate-source defense | Under the frozen schema, assert a second non-reversal journal for the same `(source_type, source_ref)` is rejected by `uq_journal_source`. A defensive report-path test may use a throwaway schema copy with that index deliberately removed; label it non-production-only, assert one `duplicate_journal` exception naming the document, ensure it is not cancelled against another document, and assert all otherwise-valid report totals equal the same fixture without the duplicate journal. |
| T15 | Orphans on either side | Seed a balanced posted GST journal with `source_type='sale'`, `source_ref='ORPHAN-SALE-9001'`, and 700 paise credit on 2100 plus 700 paise debit on 1000, dated 2026-05-28; no bill exists. Separately insert a B2C bill as `open` dated 2026-05-28 12:00 IST with invoice ref `ORPHAN-BILL-9002`, cashier `TEST-CASHIER`, taxable 7,000, CGST 350, SGST 350, total/payment 7,700 paise; add one TEST-B bill line with qty 1,000 milli-units, unit price 7,700 paise, a synthetic direct-SQL-only 1,000 bp rate (not a real V4 slab), taxable 7,000, CGST/SGST 350 each, line total 7,700, unit_cost 0 and cogs 0, then transition it to `posted` through the frozen header checks without creating a journal or stock movement. This is a direct-SQL fixture local to its own fresh test database. The schema has no trigger requiring a journal for a posted bill. The orphan document is included in May B2C/all-outward document totals and gets an `orphan_document` exception; assert the journal-only orphan reports 700 paise on 2100 and the document-only orphan reports 350 paise on each output head. Assert nonnumeric source ref does not crash the matcher. Do not alter production schema. |
| T15a | Unclassified GST movement | Seed a balanced posted journal with legal but unrecognized source type `manual_gst_adjustment` (schema has no source-type CHECK), ref `UNCLASS-1`, 700 paise debit on 1000 and 700 paise credit on 2100. It must appear in `unclassified_movements` with source type/ref, journal id/date and account/head debit/credit; it is not silently folded into document tax or settlement. |
| T16 | Opening display and rollforward | Use the numeric opening/settlement fixture above. Assert opening, period movement, and ending signed balance for every GST account; June opening equals May close. Repeat with unresolved opening: prominent unresolved status, never verified zero. Assert the document fixture's own rollforward too, with zero opening for accounts 1201–1203 and 2100–2102. Assert Q1 opening zero; April opening-source movement as listed above; and Q1 totals including the May set-off/correction and June payment. Verify Q1 closes at 1201 Dr 1,000 and 2200 Cr 6,000. |
| T17 | Set-off and correction | Use the specified head-matched C6 sequence (same-head credit only; this is not a statutory cross-head utilisation-order test). Pin journal identities: original `gst_setoff` ref `2026-05-31`; reversal `gst_setoff_reversal` ref `2026-05-31#1`; replacement `gst_setoff` ref `2026-05-31#1`. Journal numbers are `JE-GSTSO-2026-05-31`, `JE-GSTSO-2026-05-31-X1`, and `JE-GSTSO-2026-05-31-R1`. Current C6 validation permits these inputs only when same-head credit used is within same-head input, same-head payable is within same-head output, and head totals plus payable tie; assert this fixture passes those checks. Document tax is unchanged; output heads clear to zero; input CGST ends Dr 1,000; all three journals classify as settlement/correction, not mismatch or unclassified movement. |
| T18 | Payment movement | Use the 3,000-paise June bank payment. Assert 2200 moves Cr 9,000 to Cr 6,000 and Bank 1010 has a 3,000-paise credit; payment does not change document tax or 1201–2102. |
| T19 | Business date and period boundary | `billing.now_ist()` returns a formatted local IST string (`YYYY-MM-DD HH:MM:SS`), not a timezone-aware datetime. Patch it to return `2026-11-30 23:59:00` for one sale and `2026-12-01 00:01:00` for another; November and December reports include them respectively, with no UTC date shift. Also seed a purchase with `bill_date=2026-11-30` and, from the outset, only a controlled posted journal with `entry_date=2026-12-01` (do not edit a posted journal); match it by `(source_type, source_ref)`, report its document-period tax in November, its ledger movement in December, and a per-document `date_mismatch` exception naming the two dates. |
| T20 | Period keys and empty periods | Use a posted opening dated 2026-04-30 with cash 1 paise and all seven GST opening balances explicitly zero. Empty past/current months/quarters return 200 with zero GST document counts/tax and zero GST-account movement, but may have nonzero GST opening/closing balances; the opening journal contributes only 1 paise of cash movement if the selected period includes 2026-04-30; pre-launch periods remain valid. Q4 FY 2026–27 resolves to 2027-01-01 through 2027-03-31 under a frozen in-quarter clock. Missing `period_type` or `period_key`, unsupported period type, lowercase `q`, malformed keys (`2026-13`, `2026-5`, `2026-27-Q5`, `2026-28-Q1`), quarter key with month type, and future periods (including `9999-12`) return 422. With no lower-bound rule in the proposal, `0001-01` returns 200 as an empty historical period; assert this exact result. With boundary clock above, Dec 2026 is current, not future. |
| T21 | Access matrix and check order | Use a posted opening dated 2026-04-30 with cash 1 paise and all seven GST opening balances explicitly zero. Seed role-labelled users `TEST-OWNER`, `TEST-MANAGER`, `TEST-CASHIER`, and `TEST-VIEWER`; owner/manager valid request 200; cashier/viewer 403; anonymous and expired/inactive session 401. V4 sessions expire by absolute and idle age (`auth.py`); test an expired session by aging its stored timestamps. Anonymous future-period and expired-session malformed-key requests return 401; cashier malformed-key request returns 403 before period validation. For void/return fixture setup, use an authenticated owner and the normal API/service path, supplying an approval PIN only when that path requires it; fixtures use synthetic test users/PINs only. |
| T22 | Required labels and response contract | Assert exact JSON fields/values from the response-shape section below: operational-only, opening status/unresolved disclosure, input-tax disclaimer, no-UQC limitation, returns-not-statutory-credit-notes, GSTIN-history limitation, `NOT READY TO FILE` warning, and conditional readiness reasons. No cess figures are calculated or returned. |
| T23 | Read-only invariant | Authenticate before the service-level invariant check, finish connection setup/PRAGMAs, then take the DB snapshot and install a SQLite authorizer on the report connection denying writes. Invoke the report read service on that connection. Compare full ordered rows of every table listed by `sqlite_master`, including `document_sequences` and `sqlite_sequence` if present, plus a `sqlite_master` hash; record `total_changes`. Report service handling must produce no DB changes. Authentication can update its session idle-touch timestamp, so it is deliberately outside this service-level snapshot; the separate API access test covers authentication/authorization. Separately compare frozen `schema.sql` file hash to the pinned hash. |
| T24 | Surface and release constraints | Inspect routes: only GET for report path, no report write/detail/export route. Review diff/dependency lock/migrations to confirm no dependency/schema change; this is a release review check, not runtime unit test. |
| T25 | Readiness-reason matrix | For each reason code and scope in the table below, start from a clean otherwise-complete fixture with a verified zero-GST opening and add only its trigger; for the combined orphan reason, test orphan-document and orphan-journal triggers separately, reusing T15's document-only orphan as the missing-document-journal trigger; for document/journal differences, test amount and date mismatch separately. Assert each applicable reason appears once and unrelated reasons do not. The clean fixture uses a posted opening dated 2026-04-30 with cash 1 paise and all seven GST opening balances explicitly zero; it has no conditional reason codes while `filing_readiness` remains `not_ready_to_file`. Assert that the opening journal's cash movement is classified as `opening` and does not trigger `unclassified_ledger_movement`, which only covers GST-account movements. For each isolated trigger, assert exactly the mapped readiness-reason set: zero-rate lines → `{unresolved_zero_rate_lines}`; unverified opening → `{unresolved_gst_opening}`; GSTIN exception → `{gstin_exception_documents}`; missing HSN → `{missing_hsn}`; amount or date mismatch → `{document_journal_differences}`; missing document journal, orphan document, or orphan journal → `{orphan_documents_or_journals}`; dated draft → `{draft_purchases}`; unclassified GST movement → `{unclassified_ledger_movement}`. Detailed exception rows such as `missing_journal` or `tax_difference` do not add a second readiness code unless a separately specified readiness check is triggered. |
| T26 | Draft period scope and undated draft | A draft dated within a month increments only that month's and its quarter's `draft_purchases`, not posted purchases or tax. An empty `bill_date` cannot be created through the typed API (`bill_date` is required as a date), but the frozen schema permits an empty string; if inserted as a controlled legacy/corruption fixture, it appears in global `undated_drafts` and is excluded from all month/quarter counts. This test pins the approved draft-scope choice. |

## Acceptance gates before implementation

1. Owner decisions and the API response shape are approved and recorded below. HSN grouping is optional under the accepted scope. Writing GST tests still requires separate explicit owner authorization.
2. Review and approve this fixture plan; all expected values stay synthetic. Fixture-validation assertions must pass before report tests are evaluated.
3. Tests are written before implementation. Missing-report endpoint tests may initially fail with 404; fixture validation must already pass so failures are attributable to the feature being absent rather than malformed source data.
4. On implementation, run focused GST report tests first, then the full suite and frozen-schema guard/hash check. No Node/UI tests apply to the API-only slice; if a screen is separately approved, give it a separate test plan. Re-run in a fresh clone of the exact candidate tree before any release tag.
5. No export, filing output, tax invoice/credit note claims, B2B reporting, supply-classification fields, cess calculation, unit/UQC quantity table, or unrelated screen changes are in this Slice A test plan.

### Approved readiness-reason scope matrix

| Reason code | Scope and trigger |
|---|---|
| `unresolved_zero_rate_lines` | Selected-period sale/return line count by saved business date; count lines, not documents. |
| `unresolved_gst_opening` | Global opening-state check; present when GST opening is `not_posted` or `unresolved`, absent only when verified. |
| `gstin_exception_documents` | Selected-period sale/return/void document count by business date; returns inherit the flagged parent classification. |
| `missing_hsn` | Selected-period B2C line count for null or blank saved HSN. |
| `document_journal_differences` | Selected-period source documents by business date with per-head tax mismatch, including linked-journal date mismatch when either the document or journal-movement period is selected. |
| `orphan_documents_or_journals` | Orphan document by business date; orphan GST journal by journal `entry_date`. |
| `draft_purchases` | Dated draft count by saved `bill_date`; under the approved interpretation. |
| `unclassified_ledger_movement` | GST-account journal movement by `entry_date` for unrecognized sources. |

## Approved API response-shape assertions

The owner approved these names and meanings on 2026-11-22:

- Request: `GET /api/reports/gst-workings?period_type=month&period_key=2026-05` (or `period_type=quarter&period_key=2026-27-Q1`). Top-level response fields: `period_type`, `period_key`, `start_date`, `end_date`, and `generated_at_ist`.
- `report_status: "operational_not_filing"` on every response.
- `opening: {status, unresolved, balances_by_account}` where status is `not_posted`, `verified`, or `unresolved`; unresolved values are explicit and never presented as zero balances.
- `counts: {posted_sales, return_postings, voids, posted_purchases, purchase_returns, draft_purchases}`. Voids are a subset of return postings. A dated draft is counted once using saved `bill_date`, never as posted tax. `data_gaps: {gstin_exception_documents, missing_hsn_lines, unresolved_zero_rate_lines, unresolved_zero_rate_documents, document_journal_differences, orphan_documents, orphan_journals, draft_purchases, undated_drafts, unclassified_ledger_movement}` carries line/document-level counts. The proposed `undated_drafts` count is global, not period-attributed.
- `outward: {b2c, gstin_exception, all_documents}` grouped by recorded GST rate, with `taxable_paise`, `cgst_paise`, `sgst_paise`, `igst_paise`, and `document_count`. `zero_rate_unresolved` gives line count and taxable amount without assigning nil/exempt/non-GST treatment; affected-document count is separate. `hsn_summary` rows identify HSN, rate, taxable, and tax totals; no quantity/UQC is claimed. Missing HSN is defined as null or blank saved value; both are allowed by the frozen schema.
- `filing_readiness: "not_ready_to_file"` on every response; `warnings` includes `{code: "not_ready_to_file", message: "NOT READY TO FILE — operational workings only."}` on every response, including periods with no conditional readiness reasons. `readiness_reasons` is an array of stable codes, each present only when its check is nonzero/incomplete. Approved scopes and codes: global opening state (`unresolved_gst_opening` for not-posted/unresolved); selected-period document rows by saved business date (`unresolved_zero_rate_lines` counted as lines, `gstin_exception_documents`, `missing_hsn`, `document_journal_differences` for tax or date mismatch, `orphan_documents_or_journals`, `draft_purchases`); selected-period journal rows by `entry_date` (`orphan_documents_or_journals`, `unclassified_ledger_movement`). GSTIN exception count is documents (sale/return/void) inheriting flagged parent; missing HSN is B2C line count. Dated drafts use saved `bill_date`; undated drafts are global and do not trigger a period reason. A clean check contributes no code. This eight-code list and these scopes are owner-approved.
- `labels.input_tax: "per_books_eligibility_not_assessed"`, `labels.hsn_quantity: "unavailable_unit_uqc_not_saved"`, `labels.returns: "operational_workings_not_statutory_gst_credit_notes"`, and `labels.gstin_history: "uses_current_customer_master_not_sale_time_snapshot"`.
- `ledger_bridge` rows `{account_code, opening_signed_paise, debit_paise, credit_paise, document_movement_paise, settlement_correction_movement_paise, unclassified_movement_paise, closing_signed_paise}`. Debits/credits are gross; net and balances use debit-minus-credit sign.
- `exceptions` rows `{type, document_ref, document_line_id, source_type, source_ref, journal_entry_id, account_code, head, difference_paise, document_date, journal_entry_date}`. Each item in this array is the document/line-level detail row. `readiness_reasons` and `data_gaps` are report-level summaries; their reason codes are not duplicate exception rows. Enumerated `type` values: `gstin_customer_document`, `missing_hsn`, `unresolved_zero_rate`, `missing_journal`, `duplicate_journal`, `orphan_journal`, `orphan_document`, `tax_difference`, and `date_mismatch`. `document_line_id` may be null for document-level exceptions. `difference_paise = saved_document_tax - matched_journal_tax` in each account's normalized tax direction. GSTIN-exception rows remain visible and excluded from B2C. `unclassified_movements` rows `{source_type, source_ref, journal_entry_id, journal_entry_date, account_code, head, debit_paise, credit_paise, net_paise}`.
- No cess amount/rate fields, filing/export payload, or write actions.

## Owner decisions recorded

1. **Opening journal dated inside the requested period:** approved treatment is that opening balances include entries dated before `start_date`; an opening journal within the period is in-period movement, labelled `opening`. April/Q1 expected values are above.
2. **Readiness contract:** approved contract keeps `filing_readiness: "not_ready_to_file"` on every response, with the eight conditional reason codes listed above.
3. **Draft count scope:** approved interpretation counts dated drafts by saved `bill_date`. An empty date is insertable only through controlled SQL, not the typed API; it appears in a global `undated_drafts` count and is excluded from month/quarter counts.
