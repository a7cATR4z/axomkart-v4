# Till parity P1a: discounts and split tender

**Status: P1a design contract frozen 2026-11-23. The owner authorized P1a implementation on 2026-11-23; the working-tree implementation has passed final review. P0 sale-idempotency is tagged as `sale-idempotency-p0-2026-11-22`. P1b offers remain deferred.**

## P0 correctness item before P1a

The sale-create API previously had no idempotency contract. `backend/app/api/bills.py` now requires `Idempotency-Key`; `billing.create_bill` checks replay under its immediate transaction before stock, pricing and posting work; and the cashier screen reuses the pending key and exact payload on retry, with an in-flight guard. The first posting stores the response snapshot using the existing idempotency and audit mechanism. A changed payload with the same key returns 409. The key is cleared on success; reloading the page loses the in-memory key, so after an unclear response the cashier must check Bill history before starting again.

Contract: require `Idempotency-Key` on `POST /api/bills`; generate one key per cashier sale intent and reuse it for retries; store the completed response with the existing idempotency mechanism; replay the same response without consuming another invoice number or changing stock, payments or journal; reject same-key/different-request reuse with 409. Focused tests cover same-key replay, changed request, missing key, cross-user reuse, exhausted-stock replay and two concurrent same-key calls. No schema or dependency change is proposed.

This P0 correctness prerequisite is complete and tagged. The remaining sections specify P1a only; implementation was authorized by the owner on 2026-11-23 and has passed the final code and smoke-test review.

## P1a goal

Let a cashier enter a per-line discount or one whole-bill rupee discount, see the final server-calculated total before payment, and pay the bill using more than one tender. The result remains one posted bill with one balanced journal and one set of stock movements.

## Current V4 boundary

- `POST /api/bills/preview` and the billing service already calculate per-line manual discounts in basis points before GST. The cashier screen does not expose that input.
- The bill header stores taxable, tax, round-off, net total and credit due. Bill lines store final discount and tax values. No bill-header discount column is needed for the accepted allocation method.
- The billing API and service accept multiple payment rows, one per mode, and require exact sum to the server-computed net total. The screen currently creates one payment row.
- Payment modes are cash, UPI, card, credit and other. P1a mixed tenders will use cash, UPI, card and other. Credit requires a customer and, when mixed, must be the remaining balance.
- The offer table exists, but offers are not applied by the billing service. Offers stay out of P1a.

## P1a API contract

- Bill-line input retains `discount_bp`. Bill input adds integer `whole_bill_discount_paise` (default zero; explicit zero is equivalent to omission, negative values return HTTP 422).
- A cashier's high-discount approval uses a separate `discount_approved_by` actor field plus the existing `approver_pin` check. If approval is required and no approver is supplied, return HTTP 400 with `approval` in the message. If an approver is supplied but is not an owner or manager, or their PIN is missing or wrong, return HTTP 403. An owner or manager posting their own high discount needs no approver field or PIN; record them as the approver in audit action `bill_discount_approved`, reference the invoice number, amount the total discount in paise, and details `{approved_by, cashier_id, discount_paise}`. All approval and audit writes are in the bill transaction.
- Preview returns per-line saved-value discounts in `lines[].discount`, each allocated whole-bill share in `lines[].whole_bill_discount_paise`, the aggregate `discount_total`, and actor-aware `approval_required` (`false` for an owner or manager posting as themselves). The posted bill response need not contain `discount_total`; tests derive posted discount from the saved line discounts. All amounts remain server-calculated. Refuse a discount at or above the eligible pre-discount value with HTTP 400; malformed values remain HTTP 422.
- Discount approval deliberately distinguishes an incomplete request (400, approval missing) from supplied but unauthorized approval credentials (403); legacy return and stock-override routes retain their existing 400 convention because those routes preserve their established behavior. In this repository, `auth.js` opens the login screen only for 401, and the sale API error path in `app.js` displays a 403 response detail in the sale notice. The manual acceptance checklist checks that this message appears without a login prompt.
- `POST /api/bills` requires `Idempotency-Key`. Hash validated sale fields (including `discount_approved_by` when present) and the authenticated user; never include `approver_pin` in the hash. Inside the immediate transaction, authorize the cashier, check replay, then validate discount approval and post. A retry with a different PIN replays the completed sale, since approval already happened. A replay returns the create-time bill snapshot with HTTP 200 and an idempotent-replay header.
- Store `discount_cashier_limit_bp=1000` and `discount_max_bp=9999` in the existing key/value settings table; no schema change is needed for these values.

These proposed API names are the contract the tests will pin. If review identifies a conflict with an existing convention, resolve it before implementation. Do not add a browser-test framework. Keep tender-total and sale-key lifecycle logic in small pure JavaScript functions covered by the existing Node runner; use a written manual acceptance checklist for browser workflows.

## P1a decisions and rules

1. **Discount authority:** the server enforces the limits and approvals; UI checks are not authoritative. For the cashier approval threshold only, compute the allowance in paise as `ceil(limit_bp * pre_discount_paise / 10000)`. A cashier needs approval when the combined manual-plus-allocated discount exceeds this allowance on any line, or when the bill discount total exceeds the same allowance computed from the bill's pre-discount total. The rounded-up allowance is only an approval threshold; it does not relax either absolute bound. Thus prices of 999 and 1,001 paise with a 200-paise pro-rata bill discount do not require approval, while a 1,401-paise discount on ₹140.00 does. An owner or manager may post their own high discount without an approver field; their preview has `approval_required=false`, and the audit records them as approver. Store the cashier threshold and manual-discount maximum in existing settings: `discount_cashier_limit_bp=1000` and `discount_max_bp=9999`. Manual percentage input may not exceed `discount_max_bp`. Whole-bill discounts are a paise amount, not a percentage limit, and must leave at least one paisa payable on the bill and on every line.
2. **Whole-bill discount:** accept a rupee amount and allocate it across all sale lines pro rata by each line's remaining gross value after any manual per-line discount, before GST is calculated in the selected tax mode. Work in paise with the largest-remainder method; break equal remainders by ascending line number. Add each allocated amount to that line's saved discount, then calculate its taxable amount and GST. Refuse with HTTP 400 if the whole-bill discount is greater than or equal to the pre-discount bill value, or if any line's combined manual and allocated discount is greater than or equal to that line's pre-discount value; include the affected line in the refusal. Do not redistribute to other lines. Therefore 13,999 paise against a ₹140.00 bill can post with approval and leaves one paisa payable, while 14,000 is refused. Refusals leave no bill, number, payment, journal, audit, or stock movement. A saved line's totals remain the return source, so no header discount schema field is required.
3. **GST basis:** calculate GST on each resulting discounted line, and reverse saved line amounts on returns. Confirm before test freeze that the store's sale-time discounts reduce taxable value as expected for its filing. Do not present this operational behavior as tax advice.
4. **Line/whole-bill interaction:** first calculate the manual per-line discount. Apply the whole-bill reduction to the remaining line values using the allocation rule above. The rounded-up allowance applies only to the cashier approval threshold. Manual `discount_bp` may not exceed configured `discount_max_bp` (default 9,999 bp). Because percentage discounts round to whole paise, 9,999 bp on a 60-paise line rounds to 60 paise; refuse whenever the resulting combined discount is greater than or equal to the line value. The whole-bill amount must be less than the bill's pre-discount value; otherwise refuse rather than redistribute. Offers are not part of P1a.
5. **Tender rows:** allow cash, UPI, card and other, at most one row per mode. Drop zero-value rows. A credit row may be added only for a customer and must be the remaining amount. Payment amounts must equal the final preview payable exactly.
6. **Cash and change:** if there is a cash tender, change is calculated only from the cash row. Cash tendered must cover that row; non-cash rows are exact. Existing round-off settings apply to the final bill before tender allocation.
7. **Confirmation:** re-preview on confirm. If payable or material bill data changed since review, show the new total and require confirmation again.
8. **Receipt:** when the saved line discounts sum to a nonzero amount, show one bill-level row labelled `Discount` with that sum, in addition to the existing per-line discount figures, plus the final total and saved tender breakdown. Omit the bill-level `Discount` row when the total is zero so existing undiscounted receipts do not change. Keep the operational-copy label.

## P1b later: offers

Do not implement or test offers in P1a. The owner will first list which offers are actually used at launch. V3 source evidence for its non-stacking behavior is in `AxomKart_V3_5_51.zip`, `2_Google_Sheets/AxomKart_POS_V3_5_51_AppsScript.gs`: `applyOffersToPos_` (line 6222) and `offerPcts_` (line 6321). The archived Excel VBA V3.5.30 change notes, lines 35–40, also state that an offer replaces the manual discount only when it is larger. The offer candidates and eligibility details need a separate P1b review.

## P1a cashier sequence

1. Add items and quantities. Enter a discount per line or one rupee amount for the whole bill.
2. Editing a line, quantity, discount or customer invalidates the prior review. The displayed summary may remain stale until the cashier selects Review bill; Review and Confirm fetch a fresh server preview. Do not calculate tax, discount allocation or the final payable in browser code.
3. Show pre-discount value, total discount, discounted taxable amount, GST, round-off and final payable before tender entry.
4. Enter one or more approved tender rows. Show the sum assigned and any remaining payable. Require a customer for credit and automatically constrain credit to the remainder.
5. Confirm only when tenders reconcile to the final payable. A changed preview invalidates the previous review.
6. Keep one idempotency key for the unchanged sale payload. Generate a new key if the sale payload changes, reuse the current key on retry, and clear it after successful posting. On replay show the original saved bill/receipt state; never post again.

## Manual browser acceptance checklist

- Enter and review per-line and whole-bill discounts; verify each edit refreshes the server preview and a changed payable requires a fresh confirmation.
- Post mixed cash and UPI/card/other tenders, including cash change, credit remainder with a customer, zero-row removal, and exact reconciliation to the payable.
- Submit a high discount with an invalid approver; confirm the 403 approval message appears and no login prompt opens.
- Print the operational receipt and verify it shows one bill-level `Discount` row equal to the sum of saved line discounts, the final total, and each tender mode with its matching amount.

## Out of scope

P1b offers, loyalty earn/redeem, supplier-side discounts, split refunds, offline billing, payment gateways, new tax classifications, exports and new reporting screens. A schema or dependency change is not authorized by this design.

## P1a test matrix to write first

Write tests before application code. Demonstrate expected failures, then submit the test diff and output for review. Include API/service tests against the frozen schema and UI behavior tests for entry, review and tender controls.

| Area | Planned assertion |
|---|---|
| Sale idempotency (P0 prerequisite) | A same-key retry returns the same bill and creates exactly one bill, invoice number, payment set, journal and stock movement. Same key with changed request is 409; missing key is 422; concurrent same-key requests create one posting. |
| Per-line discount | Inclusive and exclusive preview and posted bill agree on discount, taxable value and each tax head in integer paise. |
| Cashier threshold | At 10% on every line and bill total the cashier can proceed; if any line or the bill total crosses 10%, an owner/manager PIN is required; the approver and result are recorded. Changing the setting changes the boundary. |
| Absolute limits | Manual percentage input above configured `discount_max_bp` (default 9,999 bp) is refused even with approval. Whole-bill discounts must leave at least one paisa payable overall and on each line. Malformed/negative discounts are refused without any document, payment, journal, number or stock movement. |
| Whole-bill allocation | Several lines and tax rates receive the expected pro-rata paise using largest remainder and line-number tie-break. Allocations sum exactly to the requested amount. |
| Allocation bounds | A discount greater than or equal to bill value, or any combined line discount greater than or equal to that line's pre-discount value, is refused without redistribution; failure leaves state unchanged. |
| Allocation rounding | Equal and uneven line weights distribute every paise using largest remainder and the line-number tie-break; allocated values sum exactly and no line is negative. |
| Tax and return snapshots | Each line's discounted taxable value and GST are posted; partial and final returns reverse the saved line values without rounding drift. |
| Mixed tenders | Cash + UPI/card/other posts when payment amounts equal payable; the saved payment rows and journal legs match. Credit requires a customer and takes only the remainder. |
| Tender refusals | Under/overpayment, duplicate modes, zero rows sent directly, invalid cash tender and invalid credit fail without partial records. The UI drops zero rows. |
| Change | Tendered cash above the cash row produces change only against that row; non-cash amounts remain exact. |
| Preview freshness | Editing cart, customer or discount refreshes the server amount; a payable change at confirm requires a new review. |
| Receipt | A two-line discounted sale prints exactly one bill-level `Discount` row equal to the sum of saved line discounts, plus final total and each tender mode paired with its own amount. |
| Atomic failure | A failure during posting leaves no partial bill, invoice number, payments, journal or stock movement. |
| Discount bounds | On a ₹140.00 bill, 13,999 paise whole-bill discount posts with approval and leaves one paisa payable; 14,000 paise is refused. A 9,999 bp manual line discount likewise leaves one paisa; 10,000 bp is refused even with approval. |
| Rounded approval threshold | A cashier's 200-paise whole-bill discount across 999- and 1,001-paise lines is accepted without approval; a 14,050-paise discount across 60- and 14,000-paise lines is refused at POST because allocation would zero a line, with no writes. |
| Whole-bill zero and negative | Omitted and explicit zero discounts produce identical previews and explicit zero can post; a negative whole-bill amount returns 422 with no writes. |
| Small-line rounding | A 9,999 bp manual discount on a 60-paise line rounds to a full-line discount and is refused at POST with a discount-specific message and no writes. |
| Any-line approval | A cashier's two-line bill with one 20% line discount but a total discount below 10% of the bill still requires approval because that line exceeds its own allowance. |
| Idempotency payload | Reusing a key with changed `whole_bill_discount_paise` or changed `discount_approved_by` returns 409 and creates no second bill. |
| Approval credential refusals | Missing approval when required is 400; cashier approver, missing owner/manager PIN, and wrong PIN are 403. Each refusal leaves sale state and audit rows unchanged. |
| Discounted sale accounting | A discounted sale paid by distinct cash, UPI and credit amounts posts matching payment rows and journal legs, passes `assert_books_ok`, and records unchanged COGS for sold quantity. |
| Discounted receipt | A two-line sale with ₹5.00 discount per line prints the existing per-line discount figures and one bill-level ₹10.00 `Discount` row, with distinct cash, UPI and credit amounts paired with their modes. |
| Discount approval atomicity | Failure while storing idempotency after a high-discount bill is staged leaves no bill, invoice number, payment, journal, stock movement, or `bill_discount_approved` audit row. |
| Checkout helper behavior | `dropZeroTenderRows(rows)` removes zero-value rows while preserving nonzero rows and order. `saleReviewMatches(reviewed,current)` is true only when reviewed and current material sale snapshots match; changing payable, customer, line quantity, line discount or whole-bill discount invalidates the review. |

## Work order

1. Write the sale idempotency and P1a tests first; show expected failures.
2. Review the test diff and failure reasons before any application code.
3. Implement the approved P0 correctness fix, then P1a in separate changes.
4. Keep P1b offers parked until the owner supplies the launch offer list.
5. Run focused tests, then fresh-clone full-suite, Node and schema verification before release review.
