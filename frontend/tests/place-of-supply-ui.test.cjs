const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
function checkout() {
  const window = { crypto: { randomUUID: () => "k" } };
  vm.runInNewContext(fs.readFileSync(path.join(frontend, "sale-checkout.js"), "utf8"), { window, JSON, Map, String, Number });
  return window.AxomSaleCheckout;
}
const needs = { status: "needs_approval", reason: "out_of_state", buyer_state: "27", shop_state: "18", message: "Buyer GSTIN is from state 27" };
const ok = { status: "ok", reason: "same_state", buyer_state: "18", shop_state: "18", message: "" };

test("box shows only for needs_approval on the customer still selected", () => {
  const c = checkout();
  assert.equal(c.placeOfSupplyView({ customer_id: 3, place_of_supply_check: needs }, 3).show, true);
  assert.equal(c.placeOfSupplyView({ customer_id: 3, place_of_supply_check: ok }, 3).show, false);
  assert.equal(c.placeOfSupplyView({ customer_id: 3 }, 3).show, false);
  assert.equal(c.placeOfSupplyView(null, 3).show, false);
  // a late preview for the earlier customer is ignored
  assert.equal(c.placeOfSupplyView({ customer_id: 3, place_of_supply_check: needs }, 4).show, false);
  assert.equal(c.placeOfSupplyView({ customer_id: 3, place_of_supply_check: needs }, null).show, false);
});

test("when a discount approval is also needed the box shares the discount approver", () => {
  const c = checkout();
  const view = c.placeOfSupplyView({ customer_id: 3, approval_required: true, place_of_supply_check: needs }, 3);
  assert.equal(view.show, true);
  assert.equal(view.sharedWithDiscount, true);
  assert.match(view.message, /state 27/);
});

test("approver id goes into place_of_supply_approved_by; the PIN only when the approver is someone else", () => {
  const c = checkout();
  const p = { customer_id: 3, place_of_supply_check: needs };
  const other = c.applyPlaceOfSupplyApproval({}, p, { meId: 2, approverId: 4, pin: "123456" });
  assert.equal(other.place_of_supply_approved_by, 4);
  assert.equal(other.approver_pin, "123456");
  const self = c.applyPlaceOfSupplyApproval({}, p, { meId: 4, approverId: 4, pin: "123456" });
  assert.equal(self.place_of_supply_approved_by, 4);
  assert.equal("approver_pin" in self, false);
  assert.equal(c.pinNeeded(4, 4), false);
  assert.equal(c.pinNeeded(4, 2), true);
  assert.equal(c.pinNeeded(0, 2), false);
});

test("shared approval copies the discount approver and keeps the discount PIN", () => {
  const c = checkout();
  const p = { customer_id: 3, approval_required: true, place_of_supply_check: needs };
  const body = c.applyPlaceOfSupplyApproval({ discount_approved_by: 1, approver_pin: "111111" }, p, { meId: 2, approverId: 0, pin: "" });
  assert.equal(body.place_of_supply_approved_by, 1);
  assert.equal(body.approver_pin, "111111");
});

test("same-state and walk-in bills send no place-of-supply fields", () => {
  const c = checkout();
  for (const p of [{ customer_id: 2, place_of_supply_check: ok }, { customer_id: null, place_of_supply_check: { ...ok, reason: "no_gstin" } }]) {
    const body = c.applyPlaceOfSupplyApproval({}, p, { meId: 2, approverId: 4, pin: "123456" });
    assert.deepEqual(body, {});
  }
  const none = c.applyPlaceOfSupplyApproval({}, { customer_id: 3, place_of_supply_check: needs }, { meId: 2, approverId: 0, pin: "" });
  assert.deepEqual(none, {});
});

test("app.js renders the box, clears it on customer change and after a sale, and index.html has the box", () => {
  const app = fs.readFileSync(path.join(frontend, "app.js"), "utf8");
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  assert.match(html, /id="pos-approval"/);
  assert.match(app, /function renderPlaceOfSupplyApproval\(p\)/);
  assert.match(app, /renderDiscountApproval\(p\);renderPlaceOfSupplyApproval\(p\)/);
  assert.match(app, /function clearPlaceOfSupplyApproval\(\)/);
  assert.match(app, /function resetSaleDraft\(\)\{clearPlaceOfSupplyApproval\(\);/);
  assert.match(app, /addEventListener\("change",\(\)=>\{if\(saleAttempts\.current\(\)\|\|S\.salePosting\)return;clearPlaceOfSupplyApproval\(\);/);
  assert.match(app, /applyPlaceOfSupplyApproval\(body,p,/);
  assert.match(html, /app\.js\?v=return-idempotent-replay-20261205/);
  assert.match(html, /sale-checkout\.js\?v=a5-tax-invoice-20261129/);
});
