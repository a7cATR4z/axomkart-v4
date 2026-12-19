// Bill history search asks the server (so bills older than the loaded 100 can be found), debounces typing,
// ignores answers that arrive late, and still lists walk-in bills under their displayed label.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "..", "bills.js"), "utf8");

function load({ customers = [], api }) {
  const listeners = {}, nodes = new Map(), timers = new Map();
  let nextTimer = 1;
  const node = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, { id: selector.slice(1), value: "", textContent: "", innerHTML: "", hidden: false, className: "",
      dataset: {}, disabled: false, classList: { toggle() {}, add() {}, remove() {} }, scrollIntoView() {}, querySelector: () => null, querySelectorAll: () => [] });
    return nodes.get(selector);
  };
  const document = { querySelector: node, querySelectorAll: () => [], addEventListener: (type, fn) => { listeners[type] = fn; } };
  const window = { axomUser: { id: 1, role: "owner", name: "Owner" }, sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} }, confirm: () => true, open() {} };
  const context = { window, document, S: { receiptCustomers: customers, users: [] }, api, notice() {}, esc: (v) => String(v ?? ""), money: String, moneyText: String, qtext: String,
    parseQty: (v) => Math.round(Number(v) * 1000), FormData: class {}, Intl, Date, Math, String, Number, Object, Array, Map, Promise, URLSearchParams, Error, console,
    // Controlled timers: the test decides when the debounce fires.
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; }, clearTimeout: (id) => { timers.delete(id); } };
  vm.runInNewContext(script, context);
  const box = node("#bill-history-search"), rows = node("#bill-history-rows"), count = node("#bill-history-count");
  return {
    box, rows, count, pendingTimers: () => timers.size, timerDelays: () => [...timers.values()].map((t) => t.ms),
    type(value) { box.value = value; listeners.input({ target: { value, matches: (sel) => sel === "#bill-history-search" } }); },
    async fire() { const due = [...timers.values()]; timers.clear(); due.forEach((t) => t.fn()); await new Promise((r) => setTimeout(r, 5)); },
  };
}

const row = (id, invoice, customerId) => ({ id, invoice_no: invoice, bill_at: "2026-12-01T10:00:00", customer_id: customerId, status: "posted", net_total: 10000, voided: 0, returned_qty_milli: 0, sold_qty_milli: 1000 });
const wait = (ms = 5) => new Promise((r) => setTimeout(r, ms));
const invoices = (html) => [...html.matchAll(/<tr><td>([^<]*)<\/td>/g)].map((m) => m[1]);

test("typing asks the server once, after a pause, with the final text", async () => {
  const calls = [];
  const page = load({ api: async (url) => { calls.push(url); return [row(1, "INV-1", 7)]; } });
  page.type("r"); page.type("ra"); page.type("rav");
  assert.equal(page.pendingTimers(), 1, "earlier keystrokes are cancelled");
  assert.deepEqual(page.timerDelays(), [250]);
  assert.deepEqual(calls, []);
  await page.fire();
  assert.equal(calls.length, 1);
  assert.equal(new URL(calls[0], "http://x").searchParams.get("search"), "rav");
  assert.equal(new URL(calls[0], "http://x").searchParams.get("limit"), "100");
});

test("an empty or blank box asks for the plain list, exactly as before", async () => {
  const calls = [];
  const page = load({ api: async (url) => { calls.push(url); return []; } });
  page.type("   "); await page.fire();
  page.type(""); await page.fire();
  assert.deepEqual(calls, ["/api/bills?limit=100", "/api/bills?limit=100"]);
});

test("the search text is sent as typed, trimmed, with % _ & # and quotes intact", async () => {
  const calls = [];
  const page = load({ api: async (url) => { calls.push(url); return []; } });
  const terms = ["50% Off_Club", "D'Souza & Sons", "a#b", "অসম", "  spaced  "];
  for (const term of terms) { page.type(term); await page.fire(); }
  const sent = calls.map((u) => new URL(u, "http://x").searchParams.get("search"));
  assert.deepEqual(sent, ["50% Off_Club", "D'Souza & Sons", "a#b", "অসম", "spaced"]);
});

test("a slow answer for an older search never replaces the answer for the newer one", async () => {
  const waiting = {};
  const api = (url) => new Promise((resolve) => { waiting[new URL(url, "http://x").searchParams.get("search")] = resolve; });
  const page = load({ customers: [{ id: 7, name: "Ravi Kumar" }, { id: 8, name: "Rina Das" }], api });
  page.type("ravi"); await page.fire();
  page.type("rina"); await page.fire();
  waiting.rina([row(2, "INV-RINA", 8)]); await wait();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-RINA"]);
  waiting.ravi([row(1, "INV-RAVI", 7)]); await wait();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-RINA"], "late answer ignored");
});

test("a late error from an older search does not overwrite newer results", async () => {
  const waiting = {};
  const api = (url) => new Promise((resolve, reject) => { waiting[new URL(url, "http://x").searchParams.get("search")] = { resolve, reject }; });
  const page = load({ customers: [{ id: 8, name: "Rina Das" }], api });
  page.type("old"); await page.fire();
  page.type("rina"); await page.fire();
  waiting.rina.resolve([row(2, "INV-RINA", 8)]); await wait();
  waiting.old.reject(new Error("timeout")); await wait();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-RINA"]);
  assert.ok(!/timeout/.test(page.rows.innerHTML));
});

test("a failed search shows its error when it is the latest one", async () => {
  const page = load({ api: async () => { throw new Error("Server unavailable"); } });
  page.type("x"); await page.fire();
  assert.match(page.rows.innerHTML, /Server unavailable/);
});

test("walk-in bills the server returns are listed under the label the table shows for them", async () => {
  const page = load({ customers: [{ id: 7, name: "Ravi Kumar" }], api: async () => [row(1, "INV-WALK", null)] });
  page.type("walk-in customer"); await page.fire();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-WALK"]);
  assert.match(page.rows.innerHTML, /Walk-in customer/);
  assert.equal(page.count.textContent, "1 bills");
});

test("the server's answer is authoritative: every row it returns is shown, whatever the loaded customer list holds", async () => {
  // Typed text matches neither the invoice number nor any loaded customer name; only the server knows why these rows match.
  const answer = [row(1, "INV-1", 7), row(2, "INV-2", 8), row(3, "INV-3", null)];
  const page = load({ customers: [], api: async () => answer });
  page.type("zzz"); await page.fire();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-1", "INV-2", "INV-3"]);
  assert.equal(page.count.textContent, "3 bills");
});

test("regression: an older bill found by a customer who is not in the loaded customer list is shown, with that customer's name", async () => {
  // S.receiptCustomers holds active customers only. 'Retired Trader' (id 99) was deactivated, so who(99) cannot name them.
  const customers = [{ id: 7, name: "Ravi Kumar" }];
  const found = { ...row(5, "INV-OLD-5", 99), customer_name: "Retired Trader" };
  const page = load({ customers, api: async (url) => (new URL(url, "http://x").searchParams.get("search") === "retired" ? [found] : []) });
  page.type("retired"); await page.fire();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-OLD-5"]);
  assert.match(page.rows.innerHTML, /Retired Trader/);
  assert.ok(!/<td>Customer<\/td>/.test(page.rows.innerHTML), "not the generic fallback label");
  assert.equal(page.count.textContent, "1 bills");
});

test("a server that does not send customer_name still lists the row, with the generic label", async () => {
  const page = load({ customers: [], api: async () => [row(6, "INV-OLD-6", 99)] });
  page.type("retired"); await page.fire();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-OLD-6"]);
  assert.match(page.rows.innerHTML, /<td>Customer<\/td>/);
});

test("a loaded customer's current name wins over the name stored in the row", async () => {
  const page = load({ customers: [{ id: 7, name: "Ravi Kumar (renamed)" }], api: async () => [{ ...row(1, "INV-1", 7), customer_name: "Ravi Kumar (renamed)" }] });
  page.type("ravi"); await page.fire();
  assert.match(page.rows.innerHTML, /Ravi Kumar \(renamed\)/);
});

test("with no search the plain list is shown in full", async () => {
  const page = load({ customers: [], api: async () => [row(1, "INV-1", null), row(2, "INV-2", 9)] });
  page.type(""); await page.fire();
  assert.deepEqual(invoices(page.rows.innerHTML), ["INV-1", "INV-2"]);
});

test("an empty server answer shows the no-match message", async () => {
  const page = load({ api: async () => [] });
  page.type("nothing"); await page.fire();
  assert.match(page.rows.innerHTML, /No saved bills match that search/);
  assert.equal(page.count.textContent, "0 bills");
});

test("the state record keeps the return/void recovery list alongside the new search fields", () => {
  assert.match(script, /const H = \{[^}]*pendingActions: \[\][^}]*loadId: 0[^}]*searchTimer: null[^}]*\}/);
  assert.match(script, /function pendingActionsForBill\(/);
  assert.match(script, /data-retry-return-void/);
});

test("loadBills() with no argument reuses the text in the box, so refreshing after a return or void keeps the search", () => {
  assert.match(script, /async function loadBills\(query = \$\("#bill-history-search"\)\.value\.trim\(\)\)/);
});
