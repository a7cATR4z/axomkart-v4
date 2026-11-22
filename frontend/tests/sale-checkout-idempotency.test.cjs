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
  return { keys, attempts: window.AxomSaleCheckout.createAttemptStore(keys) };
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

test("checkout helper loads before app.js with the same cache version", () => {
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  const checkoutTag = html.match(/<script src="\/sale-checkout\.js\?v=([^"]+)" defer><\/script>/);
  const appTag = html.match(/<script src="\/app\.js\?v=([^"]+)" defer><\/script>/);
  assert.ok(checkoutTag, "sale-checkout.js script tag exists");
  assert.ok(appTag, "app.js script tag exists");
  assert.ok(html.indexOf(checkoutTag[0]) < html.indexOf(appTag[0]), "checkout helper precedes app.js");
  assert.equal(checkoutTag[1], appTag[1], "both scripts use the same cache version");
});
