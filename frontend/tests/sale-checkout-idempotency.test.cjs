const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
function checkout() {
  let serial = 0;
  const window = { crypto: { randomUUID: () => `sale-key-${++serial}` } };
  vm.runInNewContext(fs.readFileSync(path.join(frontend, "sale-checkout.js"), "utf8"), { window, JSON, Map, String, Number });
  const keys = window.AxomSaleCheckout.createPendingKeyStore();
  return { window, keys, attempts: window.AxomSaleCheckout.createAttemptStore(keys) };
}

test("sale key store reuses an unchanged intent, rotates on change, and clears after success", () => {
  const { keys } = checkout();
  const first = { customer_id: null, lines: [{ item_id: 1, qty_milli: 1000 }], payments: [{ mode: "cash", amount: 1234 }] };
  const changed = { ...first, payments: [{ mode: "cash", amount: 1235 }] };
  assert.equal(keys.keyFor(first), "sale-key-1");
  assert.equal(keys.keyFor(JSON.parse(JSON.stringify(first))), "sale-key-1");
  assert.equal(keys.keyFor(changed), "sale-key-2");
  keys.clear(first);
  assert.equal(keys.keyFor(first), "sale-key-3");
});

test("a 5xx response retains the pending sale key and immutable attempt", () => {
  const { attempts } = checkout();
  const body = { lines: [{ item_id: 1, qty_milli: 1000 }] };
  const first = attempts.begin(body, JSON.stringify(body), "input");
  assert.equal(attempts.failed(503), false);
  assert.equal(attempts.current().key, first.key);
  assert.equal(attempts.begin({ lines: [] }, "changed", "changed"), first);
});

test("a network failure retains the pending sale key", () => {
  const { attempts } = checkout();
  const body = { lines: [{ item_id: 1, qty_milli: 1000 }] };
  const first = attempts.begin(body, JSON.stringify(body), "input");
  assert.equal(attempts.failed(undefined), false);
  assert.equal(attempts.current().key, first.key);
});

test("a 4xx response clears the pending key so a corrected request gets a new one", () => {
  const { attempts } = checkout();
  const body = { lines: [{ item_id: 1, qty_milli: 1000 }] };
  const first = attempts.begin(body, JSON.stringify(body), "input");
  assert.equal(attempts.failed(422), true);
  assert.equal(attempts.current(), null);
  assert.notEqual(attempts.begin(body, JSON.stringify(body), "input").key, first.key);
});

test("checkout helper loads before app.js while the print menu can cache-bust app.js independently", () => {
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  const checkoutTag = html.match(/<script src="\/sale-checkout\.js\?v=([^"]+)" defer><\/script>/);
  const appTag = html.match(/<script src="\/app\.js\?v=([^"]+)" defer><\/script>/);
  assert.ok(checkoutTag, "sale-checkout.js script tag exists");
  assert.ok(appTag, "app.js script tag exists");
  assert.ok(html.indexOf(checkoutTag[0]) < html.indexOf(appTag[0]), "checkout helper precedes app.js");
  assert.equal(checkoutTag[1], "other-reference-20261217");
  assert.equal(appTag[1], "other-reference-20261217");
});

test("tender total sums the selected cash, non-cash, and credit remainder", () => {
  const { window } = checkout();
  assert.equal(window.AxomSaleCheckout.tenderTotal([
    { mode: "cash", amount: 12000 }, { mode: "upi", amount: 7000 }, { mode: "credit", amount: 3000 },
  ]), 22000);
});

test("tender validation accepts exact split and credit remainder, rejects invalid rows", () => {
  const { window } = checkout();
  const validate = window.AxomSaleCheckout.validateTenders;
  assert.equal(validate([
    { mode: "cash", amount: 12000, tendered: 13000 }, { mode: "upi", amount: 7000 }, { mode: "credit", amount: 3000 },
  ], 22000, true), true);
  assert.equal(validate([{ mode: "cash", amount: 10 }, { mode: "cash", amount: 10 }], 20, true), false);
  assert.equal(validate([{ mode: "cash", amount: 19 }], 20, true), false);
  assert.equal(validate([{ mode: "cash", amount: 20 }, { mode: "upi", amount: 0 }], 20, true), false);
  assert.equal(validate([{ mode: "cash", amount: 20, tendered: 19 }], 20, true), false);
  assert.equal(validate([{ mode: "credit", amount: 20 }], 20, false), false);
});

test("Other tenders require a nonblank reference within the limit", () => {
  const { window } = checkout();
  const validate = window.AxomSaleCheckout.validateTenders;
  assert.equal(window.AxomSaleCheckout.normalizeReference("  UTR-123  "), "UTR-123");
  assert.equal(window.AxomSaleCheckout.normalizeReference(null), "");
  assert.equal(window.AxomSaleCheckout.normalizeReference(123), "");
  assert.equal(validate([{ mode: "other", amount: 20, ref: "  UTR-123  " }], 20, true), true);
  assert.equal(validate([{ mode: "other", amount: 20 }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "   " }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: 123 }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "x".repeat(100) }], 20, true), true);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "x".repeat(101) }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\ufeff" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u200b\u200d" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u2800" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u3164" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u115f\u1160\uffa0" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\ufe0f" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u{e0100}" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u0301" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u20e3" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\ue000" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u{f0000}" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u0378" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "UTR\n123" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "UTR\u0000123" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "UTR\u202e123" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "UTR\u2066123" }], 20, true), false);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "भुगतान-😀-42" }], 20, true), true);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "\u0915\u093f" }], 20, true), true);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "e\u0301" }], 20, true), true);
  assert.equal(validate([{ mode: "other", amount: 20, ref: "1\ufe0f" }], 20, true), true);
  assert.equal(validate([{ mode: "cash", amount: 20 }], 20, true), true);
});

test("zero tender rows are dropped without changing the remaining tender order", () => {
  const { window } = checkout();
  const rows = [
    { mode: "cash", amount: 4000 },
    { mode: "upi", amount: 0 },
    { mode: "credit", amount: 10000 },
  ];
  const normalized = window.AxomSaleCheckout.dropZeroTenderRows(rows);
  assert.deepEqual(normalized, [rows[0], rows[2]]);
  assert.deepEqual(rows.map((row) => row.mode), ["cash", "upi", "credit"], "input rows are not mutated");
});

test("sale review becomes stale when payable or material line data changes", () => {
  const { window } = checkout();
  const matches = window.AxomSaleCheckout.saleReviewMatches;
  const reviewed = {
    net_total: 21000,
    customer_id: 1,
    whole_bill_discount_paise: 1000,
    lines: [{ item_id: 3, qty_milli: 1000, discount: 1000 }],
  };
  assert.equal(matches(reviewed, JSON.parse(JSON.stringify(reviewed))), true);
  assert.equal(matches(reviewed, { ...reviewed, net_total: 20999 }), false);
  assert.equal(matches(reviewed, { ...reviewed, lines: [{ ...reviewed.lines[0], qty_milli: 2000 }] }), false);
  assert.equal(matches(reviewed, { ...reviewed, customer_id: 2 }), false);
  assert.equal(matches(reviewed, { ...reviewed, lines: [{ ...reviewed.lines[0], discount: 999 }] }), false);
  assert.equal(matches(reviewed, { ...reviewed, whole_bill_discount_paise: 999 }), false);
});
