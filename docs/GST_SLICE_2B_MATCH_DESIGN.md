# Slice 04 sub-slice — GSTR-2B document matching (read-only)

Status: implemented for independent audit. Not committed. Not filing, upload or ITC readiness.

Date: 2026-12-18.
Branch: `wip/gst-finance-2026-12-16`. Baseline commit: `cc9389c7c3b864f40c1995947bfc6bfa290c8abe`.

Labels: **[Code]** verified in the baseline code or schema; **[Official page]** read on an official page with URL
and access date; **[Gate]** work that needs a separate approval and is NOT implemented here.

## 1. Scope of this patch

The smallest useful GSTR-2B matching improvement that needs no schema change and no tax-policy decision:

1. `backend/app/services/gst_2b_match.py` — a pure, stateless, read-only matching engine. It reconciles **posted**
   purchase documents (book side, loaded from the database) against a **caller-supplied** normalized GSTR-2B
   document list (statement side). It writes nothing, talks to no portal, and never infers ITC eligibility.
2. `backend/app/api/gst.py` — `POST /api/gst/gstr2b-match`, owner/manager only, read-only. It validates the
   statement payload, loads posted purchases and returns the reconciliation report with
   `X-Itc-Eligibility: not-determined` and `X-Filing-Readiness: not_ready_to_file` headers.
3. `backend/tests/data/gstr2b-synthetic-documents.json` — synthetic fixture (13 documents) covering every status.
   It is NOT real taxpayer data and NOT portal-format evidence.
4. `backend/tests/test_gst_2b_match.py` — 124 focused tests (engine units plus end-to-end API tests on throw-away
   databases built from `schema.sql`).

The patch carries the fixes from two independent audit rounds of this slice, in their final approved state.

First audit (2026-12-18):

- **Periods (round 1 FIX 1, strengthened in round 2).** `statement_period` and every document `return_period`
  must be exactly six ASCII digits, MMYYYY with month 01-12, enforced with `fullmatch`. `002026`, `132026` and
  `992026` are rejected with an actionable validation error at both the API (422) and engine (400) layers;
  `012026` and `122026` are accepted.
- **Complete monetary reconciliation (round 1 FIX 2).** The summary carries per-population counts and
  integer-paise totals by taxable value and each tax head for every population (matched,
  matched_period_difference, discrepant, missing, duplicate, held, unsupported), books and 2B amounts shown
  separately where they differ, credit notes and unsupported-doctype documents excluded from the invoice totals,
  and an explicit `reconciliation` block proving every source document is accounted for exactly once on its own
  side and that population totals sum to the side totals.
- **Unsupported/incomplete documents (round 1 FIX 3).** A consistent policy: missing statement GSTIN → flagged,
  reviewable `unsupported_missing_gstin` record (never matched, never discarded); unsupported doctype → flagged,
  reviewable `unsupported_document_type` record (takes precedence over a missing GSTIN); structurally malformed
  input → actionable validation error. Credit notes stay separately deferred.

Second audit (2026-12-19):

- **FIX 1 — invalid GSTINs never match.** A document whose supplier GSTIN fails the 15-character format check is
  never auto-matched, even when both sides carry the identical string. Books side: `cannot_match_invalid_gstin`;
  2B side: `unsupported_invalid_gstin`. Both keep the `gstin_format_invalid` flag, carry no matched
  cross-references, and are counted exactly once in their side's populations and totals. Duplicate detection
  remains scoped to valid GSTINs. (Round 1 had preserved match-on-identical-string; round 2 reversed it on audit
  instruction.)
- **FIX 2 — blank document type.** A genuinely omitted `doctype` defaults to `invoice` (compatibility with
  existing callers). An explicitly empty, whitespace-only or null `doctype` is blank: it never becomes `invoice`
  and is listed `unsupported_document_type`. Tested at both the API and the direct-engine layer.
- **FIX 3 — strict periods.** Exactly six ASCII digits via `fullmatch`; the engine trims nothing, so padded
  values such as `"122026\n"` are rejected (Python's `$` would have accepted them via `.match()`). The API
  trims whitespace on every string field before validation — that trimming behaviour is documented on the
  endpoint, the models and section 3.4 below.
- **FIX 4 — documentation.** Module docstring, code comments and this document corrected: `unsupported_missing_gstin`
  and `unsupported_invalid_gstin` rows are invoice documents and ARE included in the invoice populations and
  monetary totals (counted exactly once; they simply never match). Credit notes and `unsupported_document_type`
  documents remain listed separately and excluded from the invoice populations and totals.

Coverage required by the task:

| Requirement | Where it is covered |
|---|---|
| Supplier GSTIN and invoice matching | Match key `(normalized GSTIN, normalized invoice number)`; conservative normalization; punctuation/leading-zero differences surface as two unmatched documents, never a false match |
| Matched / unmatched / discrepant documents | Statuses `matched`, `matched_period_difference`, `discrepant`, `not_in_2b`, `not_in_books`, listed on both sides with cross-references |
| Duplicate source documents | `duplicate_in_books` (e.g. two supplier masters sharing one GSTIN — the schema allows it: `suppliers.gstin` is not unique), `duplicate_in_2b` (supplier reported the same invoice twice), and matching `held_*` statuses; nothing on a duplicated key is auto-matched |
| Period and amount differences | 2B `return_period` (MMYYYY, month 01-12 enforced) vs the books' expected period (MMYYYY of `bill_date`); per-head integer-paise differences with signed deltas; 2B cess reported because books have no cess head; invoice-date mismatch flagged informationally |
| Clear reconciliation results | Per-document rows with status, differences, flags and cross-references; per-population counts and paise totals; explicit `reconciliation` balance checks; deterministic output |
| Unsupported/incomplete documents (round 1 FIX 3 + round 2 FIX 1/2) | `unsupported_missing_gstin` / `unsupported_invalid_gstin` / `unsupported_document_type` flagged records, never matched or silently discarded; invalid-format GSTINs never match even when identical on both sides; blank/whitespace/null doctype never becomes invoice; malformed input rejected with actionable errors; credit notes separately deferred |

Explicitly kept out of this patch (per the task): GSTR-3B filing, the filing CLI, period holds, and the pending
Slice 06 recipient proposal. The frozen schema is untouched; all untracked design documents are preserved.

## 2. Source trace

Book side **[Code]**:

- `purchases` (status `posted` only; `UNIQUE (supplier_id, bill_no)` prevents duplicates inside one supplier
  record), joined to `suppliers` for the current master GSTIN (`suppliers.gstin` is nullable, free text and not
  unique). `purchases.taxable/cgst/sgst/igst/total` are integer paise with `CHECK (total = taxable + cgst + sgst
  + igst)`; there is no cess head anywhere in the books.
- `purchase_lines` exist but line-level matching is not part of this slice: GSTR-2B B2B documents are invoice
  level, so the engine reconciles invoice-level totals. Line-level 2B comparison needs the portal's line data and
  is deferred with the importer gate below.
- Purchase returns (`purchase_returns`) are NOT matched here; GSTR-2B credit note documents are listed with
  status `credit_note_deferred` (see Gate 3).

Statement side: no GSTR-2B data exists in the application today. The portal download is manual (a ZIP/JSON or
Excel per return period). This slice accepts a normalized document list supplied by the caller; parsing real
portal downloads is Gate 5. The normalized shape maps 1:1 onto the portal GSTR-2B B2B columns:

| Slice field | Portal GSTR-2B B2B column |
|---|---|
| `supplier_gstin` | GSTIN of supplier |
| `invoice_no` | Invoice number |
| `invoice_date` | Invoice date |
| `taxable_value` | Taxable value |
| `igst` / `cgst` / `sgst` / `cess` | IGST / CGST / SGST / Cess |
| `return_period` | Return Period for which the invoice is reported in GSTR-1/IFF (exactly six ASCII digits, MMYYYY month 01-12, `fullmatch`; trimmed only at the API — round 2 FIX 3) |
| `doctype` | B2B invoice vs credit note document type; omitted defaults to `invoice`; explicitly blank/whitespace/null or any other value is listed `unsupported_document_type` and never matched (round 2 FIX 2) |

All amounts are integer paise on both sides; no rounding, no tolerance, no floats anywhere in the slice.

## 3. Matching rules (implemented)

1. **Normalization** (deliberately conservative):
   - GSTIN: trimmed, upper-cased, nothing else changed. Missing/blank GSTIN means no match key.
   - Invoice number: trimmed, upper-cased, internal whitespace collapsed. Punctuation and leading zeros stay
     significant, so a bookkeeping typo surfaces as `not_in_2b` + `not_in_books` instead of a false match.
   - GSTIN format (15-character shape, `fullmatch`, check digit NOT validated): a failing format means no match
     key and an explicit review/held status (round 2 FIX 1) — invalid-format GSTINs never match, even when both
     sides carry the identical string. The `gstin_format_invalid` flag is preserved on every affected row.
2. **Match key**: `(normalized supplier GSTIN, normalized invoice number)`, formed only from valid-format GSTINs.
   Invoice numbers alone never match. Duplicate detection applies only to formed (valid) keys.
3. **Statuses** (purchase side / 2B side):
   - `matched` — amounts equal on all heads and the 2B return period equals the books' expected period.
   - `matched_period_difference` — amounts equal but the supplier reported the invoice in a different return
     period than the books' invoice month (late/amended reporting). Informational, not an error.
   - `discrepant` — at least one head differs; each difference carries `books_paise`, `gstr2b_paise` and a signed
     `delta_paise` (2B minus books). A 2B cess is always a difference because books have no cess head.
   - `not_in_2b` — posted purchase with no 2B document under its key ("not in 2B" working list).
   - `not_in_books` — 2B invoice document with no posted purchase (possible missing or late booking; drafts are
     not on the book side).
   - `duplicate_in_books` / `held_duplicate_in_books` — the books hold the same key more than once; all affected
     documents are listed for review and nothing is matched.
   - `duplicate_in_2b` / `held_duplicate_in_2b` — the statement holds the same key more than once; same hold rule.
   - `cannot_match_no_supplier_gstin` — posted purchase whose supplier master has no GSTIN.
   - `cannot_match_invalid_gstin` (purchase side, round 2 FIX 1) — posted purchase whose supplier GSTIN fails the
     format check; flagged `gstin_format_invalid`, no cross-reference, counted exactly once on the books side.
   - `credit_note_deferred` — 2B credit note document; listed, counted separately, never matched in this slice;
     excluded from the invoice populations and totals.
   - `unsupported_missing_gstin` (2B side) — invoice document with no supplier GSTIN: flagged
     `supplier_gstin_missing`, listed for review, never matched. It REMAINS an invoice document: included in the
     invoice populations and monetary totals, counted exactly once (round 2 FIX 4 wording correction).
   - `unsupported_invalid_gstin` (2B side, round 2 FIX 1) — invoice document whose GSTIN fails the format check;
     flagged `gstin_format_invalid`, never matched even against an identical string on the books side. Also an
     invoice document: included in the invoice populations and totals, counted exactly once.
   - `unsupported_document_type` (2B side) — doctype other than `invoice`/`credit_note`, INCLUDING an explicitly
     empty, whitespace-only or null doctype (round 2 FIX 2): listed with the trimmed doctype visible, never
     matched, listed separately and EXCLUDED from the invoice populations and totals. Takes precedence over a
     missing GSTIN (the row then also carries `supplier_gstin_missing`). A genuinely OMITTED doctype defaults to
     `invoice` at the API layer for compatibility.
4. **Period rule**: expected period = MMYYYY of the purchase `bill_date`; compared with the 2B `return_period`.
   `statement_period` and every `return_period` must be exactly six ASCII digits, MMYYYY with month 01-12,
   enforced with `fullmatch` (round 2 FIX 3): `002026`, `132026`, `992026`, padded values such as `"122026\n"`
   and wrong-length values are rejected with an actionable error before any matching. The engine trims nothing;
   **API whitespace normalisation**: the API layer trims leading/trailing whitespace on every string field
   (pydantic `str_strip_whitespace`) BEFORE validation, so `" 122026\n"` reaches the validator as `"122026"`;
   only this trimming happens at the API, and it is the sole place whitespace is removed from periods.
5. **Invoice date**: if both sides carry a date and they differ, `invoice_date_mismatch` is flagged on both rows
   but the status is unchanged (dates are not part of the portal match key).
6. **ITC**: every result carries `itc_eligibility: "not_determined"` and a notice. No row contains an eligibility
   field; a test walks the whole report to enforce this. See section 4.
7. **Monetary reconciliation** (round 1 FIX 2 + round 2 FIX 4): `summary.purchase_populations` /
   `summary.gstr2b_populations` give, per status, a count and integer-paise totals by taxable value and each tax
   head (books side: taxable/cgst/sgst/igst; 2B side: taxable_value/cgst/sgst/igst/cess). Books and 2B amounts
   are therefore shown separately wherever they differ. `summary.credit_note_totals_paise` keeps credit notes out
   of the invoice totals. `summary.reconciliation` proves the accounting:
   - `books_side`: every booked purchase is counted exactly once (`accounted_in_populations == documents`) —
     including no-GSTIN and invalid-GSTIN purchases in their own populations — and the population totals sum to
     the side totals (`monetary_balanced`);
   - `gstr2b_side`: every `doctype="invoice"` document is counted exactly once — including
     `unsupported_missing_gstin` and `unsupported_invalid_gstin` rows, whose non-zero amounts ARE part of the
     invoice populations and totals — with credit notes and `unsupported_document_type` documents listed
     separately and excluded from the invoice totals, and `all_documents_accounted` proving invoice + credit note
     + unsupported equals the supplied count;
   - `pairing`: the books and 2B counts of the 1:1 statuses (matched, matched_period_difference, discrepant) are
     equal, so a matched or duplicate document is never double-counted on either side.

## 4. Why a 2B match is never an ITC eligibility result

[Official page] CGST section 16, CBIC tax information portal, accessed 2026-12-18:
https://taxinformation.cbic.gov.in/content/html/tax_repository/gst/acts/2017_CGST_act/active/chapter5/section16_v1.00.html

- Section 16(2)(aa) (inserted w.e.f. 01-01-2022 by Notification No. 39/2021-C.T. / s.109 Finance Act 2021, per
  the page footnotes) allows credit only when the supplier has furnished the invoice details in the statement of
  outward supplies and they were communicated to the recipient. A GSTR-2B presence is therefore one condition of
  eligibility, communicated through section 37 — it is not the eligibility itself.
- Eligibility additionally requires: a tax invoice (16(2)(a)); receipt of goods or services (16(2)(b), with the
  deemed-receipt explanation); the supplier's tax actually paid to the Government (16(2)(c)); no section 38
  restriction (16(2)(ba), inserted w.e.f. 01-10-2022); the 180-day payment rule with its provisos; and the
  section 16(4) time limit (credit barred after the thirtieth day of November following the end of the financial
  year, per the page's substituted text).
- The owner-approved ITC eligibility policy does not exist yet (Gate 2). Until it does, no figure produced by
  this slice may be used as eligible ITC, and GSTR-3B Table 4 figures must come from a reconciled source only.

### Official-source verification notes (for the auditor)

- CGST section 16: fetched and verified live on 2026-12-18 (URL above).
- GSTR-2B user guide (`tutorial.gst.gov.in`) and CGST Rule 36: **not reachable from this build environment**
  (fetch refused by the site / no archive snapshot found) on 2026-12-18. The GSTR-2B B2B column names used in the
  mapping above are recorded as understood from the portal UI and must be re-verified against the live portal and
  a real download before the importer gate (Gate 5) is implemented. Rule 36(4)'s current text (including the
  post-2022 ITC restriction provisos) is likewise unverified here; no figure in this slice depends on it.
- No real taxpayer data was used; no database beyond throw-away test databases was touched.

## 5. Known limitations of this slice (accepted, recorded for the auditor)

1. **The book side uses the supplier's CURRENT master GSTIN.** `purchases` does not snapshot the supplier GSTIN,
   so editing a supplier's GSTIN changes later matching results retroactively. A purchase-time GSTIN snapshot is
   a schema question and belongs to Gate 1 if the owner wants it.
2. **Invoice-level matching only.** GSTR-2B B2B documents are invoice level; `purchase_lines` are not compared.
   Line-level comparison needs the portal's line data (Gate 5).
3. **The statement side is caller-supplied.** No portal download parsing, no persistence, no de-duplication of
   repeated imports of the same statement (Gates 1 and 5).
4. **GSTIN check digits are not validated.** Only the 15-character shape is flagged.
5. **Purchase returns are not netted against invoices.** Books keep the gross invoice in `purchases` and returns
   in `purchase_returns`, which matches the portal's gross invoice + separate credit note presentation. An
   invoice whose value was reduced by a return therefore still matches at invoice level; the supplier's credit
   note arrives as a `credit_note_deferred` document (Gate 3).
6. **`statement_period` is echoed for traceability, not used to filter.** A real GSTR-2B statement contains
   invoices from many periods; that is precisely why period-difference detection exists.
7. **Invalid-format GSTINs never match** (round 2 FIX 1, reversing the first implementation's match-on-identical
   string): books side `cannot_match_invalid_gstin`, 2B side `unsupported_invalid_gstin`, both flagged
   `gstin_format_invalid`, counted exactly once, never cross-referenced. The format check does not validate the
   check digit, so a format-valid but wrong GSTIN can still match on an identical string — that is ordinary
   invoice matching; the master-data cleanup path for malformed GSTINs is an owner follow-up, not this slice.

## 6. Test evidence

- Focused: `backend/tests/test_gst_2b_match.py` — 124 passed (engine units, fixture sanity, end-to-end API on a
  throw-away database: statuses, population/monetary reconciliation, draft exclusion, full-content no-writes
  check, 401/403, period validation at both layers, unsupported-document policy, round 2 FIX 1 identical-invalid
  -GSTIN holds, round 2 FIX 2 blank/whitespace/null/omitted doctype cases at API and engine, round 2 FIX 3 padded
  -period rejections and the documented API trim, round 2 FIX 4 non-zero missing-GSTIN invoice totals).
- Regressions: `test_gst_supply.py`, `test_gstr1_export.py`, `test_gst_workings.py`, `test_gst_slice05_overlays.py`,
  `test_purchase_returns.py`, `test_module6.py`, `test_schema_contract.py`, `test_m3_api.py` — see the run report
  accompanying this patch.
- Full backend suite: see `backend/full-test-2b-match-after-round2.log` (run from the repo root) and the run
  report accompanying this patch. Earlier rounds for reference: 2036 passed (initial slice), 2076 passed (after
  round-1 fixes), both 3 skipped / 0 failed.

## 7. Gated follow-ups — design presented, dependent work stopped

None of these is implemented by this patch. Each needs separate approval before code.

### Gate 1 — GSTR-2B import persistence (migration; owner approval required)

`docs/audit_v3_5_34.md` already records: "GSTR2B_Recon … Needs a table for imported GSTR-2B lines; add it when
you start using it." The schema is frozen at revision 0007 in this patch, so this slice stores nothing. When the
owner approves, the design is:

- New append-only tables (no edits, no deletes; a wrong import is superseded by a newer import):
  - `gstr2b_imports`: `id`, `statement_period` (MMYYYY), `imported_at`, `imported_by`, `source_filename`,
    `payload_sha256`, `document_count`, note that the payload came from a manual portal download.
  - `gstr2b_lines`: one row per imported document, keyed to the import, with the normalized fields of section 2
    plus the raw portal fields kept verbatim for audit.
- Matching becomes a read over posted purchases plus the latest (or chosen) import; the stateless engine in this
  patch stays the comparison core.
- A migration under `backend/alembic/` plus a frozen-schema artifact and a startup-revision guard update, all
  behind the existing revision machinery. Rehearsal on a disposable database only.

### Gate 2 — ITC eligibility policy (tax policy; owner/practitioner approval required)

Decide what eligibility means per document (section 16(2) conditions, 180-day rule, section 38 restrictions,
Rule 36(4) caps if applicable, blocked/ineligible categories), who records the decision, and how it is audited.
Until then every report keeps `itc_eligibility: "not_determined"` and no ITC figure may be posted to the Input
CGST/SGST/IGST ledgers from 2B data.

### Gate 3 — Credit/debit note matching

2B credit notes (and debit notes) against `purchase_returns`/supplier corrections, including netting rules and
period handling. Needs its own design; this slice lists them as `credit_note_deferred` only.

### Gate 4 — GSTR-3B Table 4 (eligible ITC) figures

Must be sourced from a reconciled, owner-approved ITC determination (Gates 1–2), never from a raw 2B match, a
GSTR-1 draft or `gst_workings`. Out of scope for this patch per the task (GSTR-3B filing excluded).

### Gate 5 — Real portal-download parser

Verify the current GSTR-2B download shape (JSON and Excel) against the live portal, map it onto the normalized
shape, and keep the portal-field verification current at release time. Until then the statement side is a
caller-supplied list and the fixture is the only shape evidence.

## 8. Remaining blockers (unchanged by this slice)

- V4 remains NOT READY FOR FILING; `filing_readiness` stays `not_ready_to_file` everywhere.
- The GST filing CLI / period-hold design (revision 10) is not approved and is untouched.
- Slice 06 recipient-detail policy and mixed-basket titles remain open (see
  `docs/GST_SLICE_06_RECIPIENT_POLICY_DECISION.md`), untouched by this patch.
- Gates 1–5 above.

## 9. Audit posture

No commit is made. The diff is frozen at the files listed in section 1 plus this document, for independent
read-only audit against `cc9389c7c3b864f40c1995947bfc6bfa290c8abe`.
