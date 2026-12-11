// Priority 1 / group 1: sales approvals in checkout (insufficient-stock override). Written before the code: RED until it exists.
// Pinned design: POST /api/bills/preview returns stock_shortfalls [{item_id, sku, name, on_hand_milli, needed_milli}]. When it is not
// empty the screen shows #stock-approval: what is short, who can approve (active owners and managers), and an approver + PIN.
// ONE approver covers every approval on a bill (discount, buyer GSTIN state, stock): when another approval is already on the
// screen the stock override uses that approver and asks nothing more. A cashier cannot approve their own sale (the list has no
// cashiers). A manager or owner approves as themselves without a PIN. A sale that still lacks an approver is not sent at all.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
const read = f => fs.readFileSync(path.join(frontend, f), "utf8");
function checkout() {
  const window = { crypto: { randomUUID: () => "k" } };
  vm.runInNewContext(read("sale-checkout.js"), { window, JSON, Map, String, Number, Array, Object, Set }, { filename: "sale-checkout.js" });
  return window.AxomSaleCheckout;
}
const SHORT = [{ item_id: 4, sku: "BISC", name: "Biscuit", on_hand_milli: 2000, needed_milli: 5000 }];
const USERS = [
  { id: 1, name: "Asha", role: "owner", active: 1 }, { id: 2, name: "Ravi", role: "manager", active: 1 },
  { id: 3, name: "Maya", role: "cashier", active: 1 }, { id: 4, name: "Vik", role: "viewer", active: 1 },
  { id: 5, name: "Old Mgr", role: "manager", active: 0 },
];
const needsPos = { status: "needs_approval", reason: "out_of_state", message: "Buyer GSTIN is from state 27" };

test("approversOf lists only active owners and managers, never cashiers or viewers", () => {
  const c = checkout();
  assert.deepEqual(Array.from(c.approversOf(USERS), u => u.id), [1, 2]);       // Array.from: the array comes from another vm realm
  assert.equal(c.approversOf(null).length, 0);
});

test("stockApprovalView shows only when the preview lists a shortfall for the customer still selected", () => {
  const c = checkout();
  assert.equal(c.stockApprovalView({ customer_id: null, stock_shortfalls: SHORT }, null).show, true);
  assert.equal(c.stockApprovalView({ customer_id: null, stock_shortfalls: [] }, null).show, false);
  assert.equal(c.stockApprovalView({ customer_id: null }, null).show, false);
  assert.equal(c.stockApprovalView(null, null).show, false);
  assert.equal(c.stockApprovalView({ customer_id: 3, stock_shortfalls: SHORT }, 4).show, false);     // a late preview is ignored
});

test("stockApprovalView says which other approval it shares an approver with", () => {
  const c = checkout();
  assert.equal(c.stockApprovalView({ customer_id: null, stock_shortfalls: SHORT }, null).shared, "");
  assert.equal(c.stockApprovalView({ customer_id: null, stock_shortfalls: SHORT, approval_required: true }, null).shared, "discount");
  assert.equal(c.stockApprovalView({ customer_id: 3, stock_shortfalls: SHORT, place_of_supply_check: needsPos }, 3).shared, "place_of_supply");
  assert.equal(c.stockApprovalView({ customer_id: 3, stock_shortfalls: SHORT, approval_required: true, place_of_supply_check: needsPos }, 3).shared, "discount");
});

test("describeShortfall reads in the item's units, not milli-units", () => {
  const c = checkout();
  assert.equal(c.describeShortfall(SHORT[0]), "BISC · Biscuit: 2 in stock, 5 needed");
  assert.equal(c.describeShortfall({ sku: "RICE", name: "Rice", on_hand_milli: 0, needed_milli: 1500 }), "RICE · Rice: 0 in stock, 1.5 needed");
});

test("a cashier's override names the chosen approver and sends that approver's PIN", () => {
  const c = checkout();
  const body = c.applyStockOverride({}, { stock_shortfalls: SHORT }, { meId: 3, meRole: "cashier", approverId: 2, pin: "123789" });
  assert.equal(body.override_by, 2);
  assert.equal(body.approver_pin, "123789");
});

test("a manager or owner approves as themselves: override_by is their own id and no PIN is sent", () => {
  const c = checkout();
  for (const [id, role] of [[2, "manager"], [1, "owner"]]) {
    const body = c.applyStockOverride({}, { stock_shortfalls: SHORT }, { meId: id, meRole: role, approverId: id, pin: "999999" });
    assert.equal(body.override_by, id);
    assert.equal("approver_pin" in body, false);
  }
});

test("a sale without a shortfall gets no override fields at all", () => {
  const c = checkout();
  assert.deepEqual(c.applyStockOverride({}, { stock_shortfalls: [] }, { meId: 3, meRole: "cashier", approverId: 2, pin: "123789" }), {});
  assert.deepEqual(c.applyStockOverride({}, {}, { meId: 3, meRole: "cashier", approverId: 2, pin: "123789" }), {});
});

test("with a discount approver already chosen the override uses the same approver and keeps that one PIN", () => {
  const c = checkout();
  const p = { stock_shortfalls: SHORT, approval_required: true };
  const body = c.applyStockOverride({ discount_approved_by: 2, approver_pin: "111222" }, p, { meId: 3, meRole: "cashier", approverId: 1, pin: "999999" });
  assert.equal(body.override_by, 2);
  assert.equal(body.approver_pin, "111222");                     // not replaced by the stock panel's own field
});

test("with a buyer-GSTIN approver already chosen the override uses the same approver", () => {
  const c = checkout();
  const body = c.applyStockOverride({ place_of_supply_approved_by: 2, approver_pin: "111222" }, { stock_shortfalls: SHORT, place_of_supply_check: needsPos },
    { meId: 3, meRole: "cashier", approverId: 1, pin: "999999" });
  assert.equal(body.override_by, 2);
  assert.equal(body.approver_pin, "111222");
});

test("a manager who approves the shared discount on their own authority also overrides as themselves", () => {
  const c = checkout();
  const body = c.applyStockOverride({}, { stock_shortfalls: SHORT, approval_required: true }, { meId: 2, meRole: "manager", approverId: 0, pin: "" });
  assert.equal(body.override_by, 2);
  assert.equal("approver_pin" in body, false);
});

test("a cashier with a shared approval but nobody chosen yet gets no override_by (and so is stopped by the guard)", () => {
  const c = checkout();
  const p = { stock_shortfalls: SHORT, approval_required: true };
  const body = c.applyStockOverride({}, p, { meId: 3, meRole: "cashier", approverId: 0, pin: "" });
  assert.equal("override_by" in body, false);
  assert.equal(c.stockOverrideMissing(body, p), true);
});

test("stockOverrideMissing stops a sale that needs an override and has none, and nothing else", () => {
  const c = checkout();
  assert.equal(c.stockOverrideMissing({}, { stock_shortfalls: SHORT }), true);
  assert.equal(c.stockOverrideMissing({ override_by: 2 }, { stock_shortfalls: SHORT }), false);
  assert.equal(c.stockOverrideMissing({}, { stock_shortfalls: [] }), false);
  assert.equal(c.stockOverrideMissing({}, {}), false);
});

test("a cashier who picks an approver but leaves the PIN empty is stopped before anything is sent", () => {
  const c = checkout();
  const p = { stock_shortfalls: SHORT };
  const body = c.applyStockOverride({}, p, { meId: 3, meRole: "cashier", approverId: 2, pin: "" });
  assert.equal(c.stockOverrideMissing(body, p), true);
});

test("the panel says what is short, who can approve, and asks a cashier for approver and PIN", () => {
  const c = checkout();
  const view = c.stockApprovalView({ customer_id: null, stock_shortfalls: SHORT }, null);
  const html = c.stockApprovalHtml(view, { me: { id: 3, role: "cashier" }, users: USERS, priorId: "", priorPin: "" });
  assert.match(html, /Not enough stock/);
  assert.match(html, /BISC · Biscuit: 2 in stock, 5 needed/);
  assert.match(html, /Asha \(owner\)/);
  assert.match(html, /Ravi \(manager\)/);
  assert.doesNotMatch(html, /Maya|Vik|Old Mgr/);                 // cashiers, viewers and inactive users cannot approve
  assert.match(html, /id="stock-approved-by"/);
  assert.match(html, /<input[^>]*id="stock-approver-pin"[^>]*type="password"|<input[^>]*type="password"[^>]*id="stock-approver-pin"/);
  assert.match(html, /own PIN/i);
  assert.match(html, /cannot approve your own/i);
});

test("for a manager the panel offers self-approval with no PIN field shown", () => {
  const c = checkout();
  const view = c.stockApprovalView({ customer_id: null, stock_shortfalls: SHORT }, null);
  const html = c.stockApprovalHtml(view, { me: { id: 2, role: "manager" }, users: USERS, priorId: "", priorPin: "" });
  assert.match(html, /<option value="2" selected>/);            // themselves preselected
  assert.match(html, /no PIN needed/i);
  assert.match(html, /id="stock-pin-field"[^>]*hidden/);
});

test("a shared approval shows the shortfall and the shared approver note but no second approver picker", () => {
  const c = checkout();
  const view = c.stockApprovalView({ customer_id: null, stock_shortfalls: SHORT, approval_required: true }, null);
  const html = c.stockApprovalHtml(view, { me: { id: 3, role: "cashier" }, users: USERS, priorId: "", priorPin: "" });
  assert.match(html, /BISC · Biscuit/);
  assert.match(html, /same approver/i);
  assert.doesNotMatch(html, /id="stock-approved-by"/);
  assert.doesNotMatch(html, /type="password"/);
});

test("the panel escapes names and never writes a PIN into attributes it did not receive", () => {
  const c = checkout();
  const view = c.stockApprovalView({ customer_id: null, stock_shortfalls: [{ ...SHORT[0], name: "<img src=x>" }] }, null);
  const html = c.stockApprovalHtml(view, { me: { id: 3, role: "cashier" }, users: [{ id: 2, name: "<b>Ravi</b>", role: "manager", active: 1 }], priorId: "", priorPin: "" });
  assert.doesNotMatch(html, /<img src=x>|<b>Ravi<\/b>/);
  assert.match(html, /&lt;img src=x&gt;/);
});

test("no approver with an owner or manager role: the panel says to ask the owner to add one", () => {
  const c = checkout();
  const view = c.stockApprovalView({ customer_id: null, stock_shortfalls: SHORT }, null);
  const html = c.stockApprovalHtml(view, { me: { id: 3, role: "cashier" }, users: [USERS[2]], priorId: "", priorPin: "" });
  assert.match(html, /No owner or manager is available/);
});

// ---- wiring in app.js / index.html (source checks, like the place-of-supply tests) ----
const APP = read("app.js"), HTML = read("index.html");

test("index.html has the stock approval box next to the other approval boxes", () => {
  assert.match(HTML, /id="stock-approval"/);
  assert.ok(HTML.indexOf('id="pos-approval"') < HTML.indexOf('id="stock-approval"'));
  assert.ok(HTML.indexOf('id="stock-approval"') < HTML.indexOf('id="credit-help"'));
});

test("app.js renders the box from every preview, clears it with the cart, the customer change and a finished sale", () => {
  assert.match(APP, /function renderStockApproval\(p\)/);
  assert.match(APP, /function clearStockApproval\(\)/);
  assert.match(APP, /renderDiscountApproval\(p\);renderPlaceOfSupplyApproval\(p\);renderStockApproval\(p\)/);
  assert.match(APP, /function resetSaleDraft\(\)\{clearPlaceOfSupplyApproval\(\);clearStockApproval\(\);/);
  assert.match(APP, /addEventListener\("change",\(\)=>\{if\(saleAttempts\.current\(\)\|\|S\.salePosting\)return;clearPlaceOfSupplyApproval\(\);clearStockApproval\(\);/);
  const renderCart = APP.slice(APP.indexOf("function renderCart()"), APP.indexOf("function add(id)"));
  assert.ok(renderCart.includes("clearStockApproval()"), "an emptied cart must clear the stock approval box");
});

test("completeSale applies the override after the other approvals and refuses to send a sale that still lacks one", () => {
  const afterPos = APP.indexOf("applyPlaceOfSupplyApproval(body,p,");
  const apply = APP.indexOf("applyStockOverride(body,p,");
  const guard = APP.indexOf("stockOverrideMissing(body,p)");
  const begin = APP.indexOf("saleAttempts.begin(body");
  assert.ok(afterPos > 0 && apply > afterPos && guard > apply && begin > guard, "order: place of supply, stock override, guard, begin");
  assert.match(APP, /#stock-approved-by/);
  assert.match(APP, /#stock-approver-pin/);
});

test("approver PINs are never kept in browser storage by checkout or the approval panel", () => {
  for (const file of ["sale-checkout.js", "app.js"]) {
    const source = read(file);
    for (const bad of ["localStorage", "sessionStorage", "indexedDB", "document.cookie"]) {
      if (file === "app.js" && bad === "document.cookie") continue;
      assert.equal(source.includes(bad), false, `${file} must not use ${bad}`);
    }
  }
  assert.doesNotMatch(read("sale-checkout.js"), /console\./);
});

test("index.html loads new cache tokens for the changed checkout scripts", () => {
  const tag = name => (HTML.match(new RegExp(name.replace(".", "\\.") + "\\?v=([A-Za-z0-9-]+)")) || [])[1];
  assert.equal(tag("sale-checkout.js"), "pos-add-sound-20261210");
  assert.equal(tag("app.js"), "pos-quantity-display-fix-20261211");
});
