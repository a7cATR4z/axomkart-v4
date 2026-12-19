# GST Slice 06A — deterministic document titles (implementation, activation gated)

Status: resolver + version-gated wiring + tests implemented. **Not active for new sales**: checkout still
writes `gst_supply.RULES_VERSION = 1`. Activation needs owner approval (see "Activation — STOP point").

Baseline HEAD: `9aec480039dc2a2edcc36b6cd37ab983ac2bf5c9`. No schema or migration change. Disposable test
databases only.

## 1. New title policy (`bill_gst.rules_version >= 2`)

The pure resolver is `backend/app/services/gst_document_titles.py` (`resolve_title`). Inputs are only the saved
`bill_lines.tax_class` values and the saved `bill_gst.recipient_type`. It never reads the GST rate, the current
customer master, the live shop profile or the database.

| Saved basket (by `tax_class`, never by rate) | Saved recipient | Result |
|---|---|---|
| `taxable` only | registered or unregistered | `TAX INVOICE` |
| `exempt`, `nil_rated`, or both only | registered or unregistered | `BILL OF SUPPLY` |
| `taxable` + `exempt`/`nil_rated` | unregistered | `INVOICE-CUM-BILL OF SUPPLY` |
| `taxable` + `exempt`/`nil_rated` | registered | unresolved `registered_mixed_basket` |
| any `non_gst` (pure or mixed) | either | unresolved `non_gst_line` |
| any `NULL`/blank `tax_class` | either | unresolved `missing_tax_class` |
| unknown `tax_class` value | either | unresolved `unknown_tax_class` |
| invalid/missing `recipient_type` | — | unresolved `invalid_recipient_type` |
| empty basket (`lines == []`) | — | invalid basket `empty_basket` (distinct status) |

A missing rate on a line with a known `tax_class` does not change the title: classification alone decides.
A positive or zero rate on an unclassified line never makes it taxable/exempt.

## 2. Legal basis and interpretations

Official CBIC text verified 2026-12-19:

- **Rule 46** (tax invoice particulars): https://taxinformation.cbic.gov.in/content/html/tax_repository/gst/rules/cgst_rules/active/chapter6/rule46_v1.00.html
- **Rule 46A** (invoice-cum-bill of supply): https://taxinformation.cbic.gov.in/content/html/tax_repository/gst/rules/cgst_rules/active/chapter6/rule46a_v1.00.html
  > "where a registered person is supplying taxable as well as exempted goods or services or both to an unregistered person, a single 'invoice-cum-bill of supply' may be issued for all such supplies."
  It is optional ("may"), only for an **unregistered** recipient, and its proviso requires Rule 46/54 and Rule 49 particulars.
- **Rule 49** (bill of supply): https://taxinformation.cbic.gov.in/content/html/tax_repository/gst/rules/cgst_rules/active/chapter6/rule49_v1.00.html
  A bill of supply is issued for an exempt supply under section 31(3)(c); the second proviso treats a document for a non-taxable supply as a bill of supply.

**Interpretations (unresolved, recorded explicitly):**

1. Rule 46A says "exempted", while CGST Act section 2(47) defines "exempt supply" to include supplies attracting
   nil rate of tax. Treating `nil_rated` alongside `exempt` for taxable+exempt/nil-rated is an **interpretation**;
   it needs practitioner confirmation. The CBIC section 2 page was unreachable from this environment (network/WAF
   rejection), so the section 2(47) wording was not re-verified live in this round.
2. Rule 46A does not name non-GST supplies. Per the owner's title policy, **any `non_gst` line is unresolved**,
   even a pure non-GST basket, despite Rule 49's second proviso offering a possible bill-of-supply treatment.
3. Registered mixed baskets: Rule 46A is unavailable (unregistered-only), so no single title is approved.
4. Manual split: any suggestion to split a basket into separate documents is an **unapproved operational option
   that must be agreed before the sale**; it is not implemented and the refusal message says so.
5. Unresolved 0% (`NULL` classification) remains unresolved: the title is never inferred from a 0% rate.

## 3. Gate and preserved paths

- `invoice_data.build_invoice` applies the resolver only when `bill_gst.rules_version >= 2`. A resolved title is
  used; unresolved or empty-basket results raise `ServiceError(409)` with the resolver's clear reason, before
  building print data. The print endpoint renders the existing "Cannot print sale" page.
- Only the A5 GST invoice formats (`invoice_a5`, `invoice_a5_portrait`) use `build_invoice`. Blocked printing is
  read-only: no bill, stock, journal, payment, return, sequence or idempotency row changes.
- The existing `80mm` / `a5` **sales receipt** path (`receipt_render.py`, `SALES RECEIPT` / `NOT A TAX INVOICE`)
  is unchanged and not gated. A receipt does not replace the required GST invoice.
- Credit-note rendering (`return_note_render.py` / `GET /api/returns/{id}/credit-note`) is unchanged: GST credit
  notes still print `CREDIT NOTE` with the saved snapshot; no recipient capture or signature policy is changed.
- Checkout, accounting, stock, payments, recipients, schema and migrations are unchanged.

## 4. Historical compatibility

Verified in code:

- No issued-title column exists on `bills` or `bill_gst`: the title is computed at print time, so the app cannot
  claim the originally issued title was stored.
- **Legacy bills** (`bill_gst` absent, e.g. pre-cutover or non-GST) keep `invoice_data.invoice_title(lines)`
  unchanged: rate-based all-zero -> `BILL OF SUPPLY`, otherwise `TAX INVOICE`.
- **Historical snapshot bills** (`bill_gst` present, `rules_version = 1`, the only version any checkout has
  written) keep `_snapshot_title(gst, lines)` unchanged and are **not gated**: existing rate-based titles
  (including registered mixed `TAX INVOICE`, taxable+non-GST unregistered `INVOICE-CUM-BILL OF SUPPLY`, pure
  non-GST `BILL OF SUPPLY`, unresolved 0% mixed) continue to print exactly as before.
- The resolver never uses current customer-master data; saved snapshot buyer identity and title stay fixed after
  master edits.
- No arbitrary date or ID cutoff is used. Separation is strictly by the immutable `rules_version` saved with the
  snapshot.

## 5. Activation — STOP point (owner decision needed)

Writing the new version requires changing what checkout saves (`gst_supply.RULES_VERSION`, currently `1`). Per the
slice gate this was **not** done. Until activated, every real new sale still receives `rules_version = 1` and the
historical logic; the v2 resolver is reachable only by snapshots explicitly saved at version >= 2 (tests simulate
this with a monkeypatched constant in disposable databases).

Options for owner approval:

1. **Bump `gst_supply.RULES_VERSION` to 2** (no schema/migration; `bill_gst.rules_version` already exists and is
   immutable). New sales use the classified resolver and gate; historical version-1 bills keep old behaviour.
   Smallest change, but it writes a new version at checkout and makes unresolved baskets unprintable on the GST
   invoice after posting. Before activating, the owner must also resolve the workflow gap: a sale with an
   unresolved basket can still be posted at checkout (checkout and accounting are unchanged) but its GST invoice
   is then refused at print time. Section 31 generally requires an invoice at supply; decide whether to refuse
   such sales before posting, block only the final GST invoice with an agreed manual procedure, or split before
   sale (manual split remains an unapproved operational option).
2. **Persist the issued title/version at issuance** (new column or snapshot table + migration) so reprints read
   the stored title instead of recomputing it. Out of scope here; strongest evidence of what was issued.
3. **Apply v2 to all snapshot bills including `rules_version = 1`** — changes historical titles and introduces
   refusals for existing bills; conflicts with the historical-compatibility gate. Not recommended.
4. **Leave v2 dormant** (current tree): nothing changes for real sales until a later approved slice.

## 6. Test evidence

- Focused: `backend/tests/test_gst_document_titles.py` — **52 passed**. Covers the resolver policy table
  (exempt+nil only, unregistered taxable+nil/exempt, registered mixed, pure and mixed non-GST, NULL/blank
  classification, empty basket, invalid recipient type), missing rate with known classification, determinism and
  no input mutation; v2 end-to-end A5 titles; v2 unresolved gates with reasons and no accounting/stock/sequence
  changes; unchanged receipt and credit-note paths; snapshot buyer identity after master change; historical v1
  titles preserved and ungated; legacy no-snapshot rate-based titles.
- Regressions run: `test_gst_document_titles.py`, `test_gst_supply.py`, `test_a5_invoice.py`,
  `test_a5_invoice_portrait.py`, `test_p1g2_s3_receipt_identity.py`, `test_m6_receipts.py`,
  `test_gstr1_export.py`, `test_gst_slice05_overlays.py`, `test_gst_workings.py` — **344 passed**.
- Hash pin in `backend/tests/test_p1g2_s3_receipt_identity.py` for `invoice_data.py` updated to the new
  byte hash with a comment; the historical receipt and renderer pins are unchanged.
- Frozen-schema SHA-256 check and `git diff --check`: see the accompanying run report for this slice. Full
  backend suite not rerun in this round.
