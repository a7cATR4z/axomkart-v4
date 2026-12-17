# IGST Rev 3 update — review candidate

Status: review only. No changes were applied to the user's working checkout; no commit, tag, or bundle was created.

## Baseline and files

- Base bundle commit: `95f8d2f3d7ac5692382413cc74142fd221c0ca57` (tree `69e907f1730dc8f857a3eaa471379a70e5dd38a5`).
- Input candidate: `igst_rev3_on_95f8d2f.patch`, applied in the scratch clone before this update.
- Updated candidate: `igst_rev3_on_95f8d2f_updated.patch`, the exact full diff from the base commit through this review candidate.
- The IGST candidate includes migrations 0002/0003, backup/restore support, updated schema freeze, and tests. This update changes threshold semantics, Rule 46A document tests/comment, and filing-readiness assertions; it does not enable GST filing or add a portal exporter.

## Rules now encoded

### Rule 46(e) amount and app capture amount

For each bill, amounts are calculated after line and bill discounts and in paise:

- `rule46_taxable_paise`: positive-rate taxable lines only. This is the statutory taxable-supply figure for Rule 46(e).
- `unresolved_zero_paise`: 0% lines whose classification is unresolved.
- `app_capture_paise = rule46_taxable_paise + unresolved_zero_paise`: a conservative application policy used only to decide when checkout requires full unregistered-buyer details.
- Confirmed nil-rated, exempt, and non-GST lines are excluded from both figures.

When the conservative app amount is at least ₹50,000, checkout requires buyer name, billing address, delivery address, and state name/code. Below ₹50,000, an unregistered buyer can supply the state name/code without being forced to enter full street addresses. This is the app's conservative capture policy; it does not redefine the statutory Rule 46(e) taxable-supply amount.

### Rule 46A document form

Document form is independent of the ₹50,000 capture threshold. Pure positive-rate taxable unregistered baskets use a Tax Invoice. Pure nil-rated/exempt baskets use a Bill of Supply. Where taxable and exempted supplies occur together for an unregistered buyer, the candidate uses one Invoice-cum-Bill of Supply at any bill value, following Rule 46A's permissive provision and the proposed operating policy. This document form remains a practitioner release gate.

The candidate's mixed-rate rendering also encounters unresolved 0% and non-GST lines. Their inclusion and document treatment are not treated as legally settled: both remain explicit GST-practitioner release checks before production. Non-GST lines are excluded from GST taxable value; their document treatment requires confirmation.

### Unresolved classifications and filing readiness

Unresolved 0% lines remain sellable, including in registered mixed baskets. They create a filing/export blocker until reclassified. The owner/manager reclassification endpoint records actor, previous class, new class, reason, and timestamp. Once no unresolved lines remain, the unresolved-classification blocker clears. Overall filing readiness remains `not_ready_to_file` / blocked regardless, because portal export generation and remaining readiness checks are not implemented. Reclassification does not turn filing readiness on.

## Updated verification

- Focused GST supply tests: **68 passed, 1 warning** in 58.27 seconds. Full output: `focused-gst-test.log`.
- Full backend: **1,787 passed, 42 skipped, 2 failed, 1 warning** in 886.12 seconds. The failures are `test_company_profile_reads_seeded_identity_and_owner_can_update_it` and the pinned hash assertion `test_bank_details_are_added_without_schema_or_dependency_changes`; both were present in the pre-update baseline report. Full output: `backend/backend-full-test.log`.
- Full frontend: **287 tests; 275 passed, 12 failed**. The 12 failures are the pre-existing cache-token / invoice-print assertion set reported for the untouched base. Full output: `frontend-full-test.log`.
- `git diff --check`: clean. The emitted patch passed `git apply --reverse --check` against its candidate tree.
- A separate fresh-clone apply check could not be run: Git clone was denied by the local sandbox. The source patch itself was generated as a `git diff` from the stated base commit.

## Explicit practitioner release checks

1. Confirm the app's conservative capture threshold may include unresolved 0% amounts, while the statutory Rule 46(e) figure remains positive-rate taxable supply only.
2. Confirm operational use of a single Rule 46A Invoice-cum-Bill of Supply for taxable + nil-rated/exempt baskets regardless of bill value.
3. Confirm the treatment and document form when unresolved 0% lines appear in those baskets.
4. Confirm exclusion and document treatment of non-GST supplies in mixed documents.
5. Confirm credit-note wording/signature, current HSN/UQC and state-code requirements, GSTIN validation, e-way bill/e-invoicing applicability, and the operating control for SEZ buyers.

## Not verified

No production-data migration rehearsal, Windows-specific run, live browser, or physical printer check was performed for this update. GST filing readiness and portal JSON/CSV export remain disabled/not implemented.
