// Purchase returns tab (Purchases > Purchase returns). The server owns every amount; this screen only collects quantities,
// a settlement mode and a reason, confirms, and posts once.
// Part 1 pins behaviour that already exists. Part 2 pins four gaps found in the review of the master-reactivation baseline:
//   1. a lost connection must not be reported as "not posted"; the same intent must retain its idempotency key across reloads;
//   2. settlement must be chosen, never preselected or silently switched to Cash (Cash posts a cash movement);
//   3. reason and settlement must not carry over from one return to the next;
//   4. the hint on a credit bill must say a cash/UPI/bank refund does not reduce what is owed (spec 13).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const read = (f) => fs.readFileSync(path.join(__dirname, "..", f), "utf8");
const SCRIPT = read("supplier-ledger.js"), INDEX = read("index.html");
const response = (body, status = 200, responseHeaders = {}) => ({ ok: status < 400, status,
  headers: { get: (name) => responseHeaders[name] || responseHeaders[name.toLowerCase()] || null }, json: async () => body });
const tick = () => new Promise((resolve) => setImmediate(resolve));
const settle = async () => { for (let i = 0; i < 12; i += 1) await tick(); };

// The settlement <select> exactly as shipped in index.html: its initial value is whatever the browser would preselect.
function shippedSettlement() {
  const select = INDEX.match(/<select name="settlement_mode"[^>]*>([\s\S]*?)<\/select>/);
  assert.ok(select, "settlement select not found in index.html");
  const options = [...select[1].matchAll(/<option([^>]*)>([^<]*)<\/option>/g)].map((m) => ({
    value: (m[1].match(/value="([^"]*)"/) || [, ""])[1], selected: /\sselected\b/.test(m[1]), text: m[2],
  }));
  const chosen = options.find((o) => o.selected) || options[0];
  return { initial: chosen.value, options, required: /<select name="settlement_mode"[^>]*\brequired\b/.test(INDEX) };
}

const SUPPLIERS = [{ id: 1, name: "Acme Traders", code: "S1" }];
const ITEMS = [
  { id: 7, sku: "RICE", name: "Rice", unit: "kg", allow_fraction: 0 },
  { id: 8, sku: "OIL", name: "Oil", unit: "l", allow_fraction: 1 },
];
const PURCHASES = [
  { id: 1, supplier_id: 1, bill_no: "B-CREDIT", status: "posted", payment_mode: "credit", total: 11800 },
  { id: 2, supplier_id: 1, bill_no: "B-CASH", status: "posted", payment_mode: "cash", total: 5900 },
];
const DETAIL = {
  1: { ...PURCHASES[0], lines: [{ id: 10, item_id: 7, qty_milli: 5000, unit_cost: 1000 }, { id: 11, item_id: 8, qty_milli: 3000, unit_cost: 2000 }] },
  2: { ...PURCHASES[1], lines: [{ id: 20, item_id: 7, qty_milli: 1000, unit_cost: 5000 }] },
};

function load({ returns = [], outstanding = [{ purchase_id: 1, supplier_id: 1, bill_no: "B-CREDIT", outstanding: 5000 }], post, session = {} } = {}) {
  const shipped = shippedSettlement();
  const handlers = {}, nodes = {}, calls = [], opened = [];
  const node = (selector) => {
    if (!nodes[selector]) nodes[selector] = { id: selector.slice(1), value: "", textContent: "", innerHTML: "", hidden: false, className: "", dataset: {}, disabled: false,
      classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, scrollIntoView() {}, addEventListener() {}, reset() {} };
    return nodes[selector];
  };
  const linesBox = node("#purchase-return-lines");
  const settlement = node("#purchase-return-form [name=settlement_mode]");
  settlement.value = shipped.initial;
  const creditOption = node("#purchase-return-form [name=settlement_mode] option[value=credit_adjust]");
  const reason = { value: "" }, purchaseSelect = node("#pr-purchase");
  const form = { id: "purchase-return-form", elements: { purchase_id: purchaseSelect, settlement_mode: settlement, reason },
    // The quantity boxes only exist as markup the script wrote; read them back the way the browser would.
    querySelectorAll: (selector) => selector !== ".purchase-return-qty" ? [] :
      [...linesBox.innerHTML.matchAll(/<input[^>]*class="purchase-return-qty"[^>]*>/g)].map((m) => {
        const tag = m[0], attr = (name) => (tag.match(new RegExp(name + '="([^"]*)"')) || [, ""])[1];
        const input = (linesBox.__inputs = linesBox.__inputs || {})[attr("data-return-line")] ||= { value: "" };
        return Object.assign(input, { dataset: { returnLine: attr("data-return-line"), max: attr("data-max"), fraction: attr("data-fraction") }, disabled: /\sdisabled/.test(tag) });
      }) };
  const document = { querySelector: (s) => (s === "#purchase-return-form" ? form : node(s)), querySelectorAll: () => [],
    addEventListener(type, fn) { handlers[type] = fn; } };
  const json = response;
  const window = {
    confirm: () => true, open: (...args) => opened.push(args), AxomKartMoney: { parse: (v) => Math.round(Number(v) * 100) },
    crypto: require("node:crypto").webcrypto,
    sessionStorage: { getItem: (key) => Object.prototype.hasOwnProperty.call(session, key) ? session[key] : null,
      setItem: (key, value) => { session[key] = String(value); }, removeItem: (key) => { delete session[key]; } },
    fetch: async (url, options = {}) => {
      const method = options.method || "GET";
      calls.push({ url, method, body: options.body, headers: { ...(options.headers || {}) } });
      if (method === "POST" && url === "/api/purchase-returns") return post ? post(options) : json({ id: 1, return_no: "PR-1", total: 2360 }, 201);
      const detail = url.match(/^\/api\/purchases\/(\d+)$/), retDetail = url.match(/^\/api\/purchase-returns\/(\d+)$/);
      if (detail) return json(DETAIL[detail[1]]);
      if (retDetail) return json(returns.find((r) => r.id === Number(retDetail[1])));
      const table = { "/api/suppliers": SUPPLIERS, "/api/payables/balances": [], "/api/payables/outstanding": outstanding, "/api/payables/unallocated": [],
        "/api/supplier-payments": [], "/api/purchases?status=posted": PURCHASES, "/api/items": ITEMS };
      if (url === "/api/purchase-returns" || url.startsWith("/api/purchase-returns?")) {
        const wanted = (url.match(/purchase_id=(\d+)/) || [])[1];
        return json(returns.filter((r) => !wanted || r.purchase_id === Number(wanted)).map(({ lines, ...head }) => head));
      }
      return json(table[url] || []);
    },
  };
  vm.runInNewContext(SCRIPT, { window, document, Intl, Date, Math, String, Number, Object, Array, Map, Promise, URLSearchParams, JSON, Error, setTimeout, console });
  const api = {
    nodes, calls, opened, form, settlement, creditOption, reason, linesBox, shipped,
    notice: () => node("#purchase-notice").textContent,
    hint: () => node("#purchase-return-hint").textContent,
    posts: () => calls.filter((c) => c.method === "POST"),
    async openTab() {
      handlers.click({ target: { closest: (s) => (s === "[data-purchase-pane]" ? { dataset: { purchasePane: "returns" } } : null) } });
      await settle();
    },
    async choosePurchase(id) { purchaseSelect.value = String(id); handlers.change({ target: { id: "pr-purchase", value: String(id) } }); await settle(); },
    qty(lineId, value) { form.querySelectorAll(".purchase-return-qty"); linesBox.__inputs[String(lineId)].value = value; },
    async submit() { handlers.submit({ target: form, preventDefault() {} }); await settle(); },
    async click(dataset) {
      const [name, value] = Object.entries(dataset)[0], attr = "[data-" + name.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase()) + "]";
      handlers.click({ target: { closest: (s) => (s === attr ? { dataset: { [name]: value } } : null) } }); await settle();
    },
  };
  return api;
}

const PRIOR_RETURN = [{ id: 1, purchase_id: 1, return_no: "PR-0", return_at: "2026-12-01T10:00:00+05:30", supplier_id: 1, settlement_mode: "cash", total: 1180,
  status: "posted", lines: [{ purchase_line_id: 10, qty_milli: 2000 }] }];

// ---------------------------------------------------------------- Part 1: behaviour that already exists
test("quantities already returned come from each earlier return's detail, and a fully returned line cannot be entered", async () => {
  const ui = load({ returns: [{ ...PRIOR_RETURN[0], lines: [{ purchase_line_id: 10, qty_milli: 2000 }, { purchase_line_id: 11, qty_milli: 3000 }] }] });
  await ui.openTab(); await ui.choosePurchase(1);
  const [rice, oil] = ui.form.querySelectorAll(".purchase-return-qty");
  assert.equal(rice.dataset.max, "3000");      // 5 bought, 2 already returned
  assert.equal(rice.disabled, false);
  assert.equal(oil.dataset.max, "0");          // all 3 already returned
  assert.equal(oil.disabled, true);
  assert.ok(ui.calls.some((c) => c.url === "/api/purchase-returns/1"), "earlier return detail was not loaded");
});

test("posts exactly the backend contract: ids and milli-unit quantities only, no amounts", async () => {
  const ui = load();
  await ui.openTab(); await ui.choosePurchase(1);
  ui.qty(10, "2"); ui.qty(11, "0.5"); ui.settlement.value = "credit_adjust"; ui.reason.value = "  Damaged  ";
  await ui.submit();
  const [post] = ui.posts();
  assert.equal(post.url, "/api/purchase-returns");
  assert.deepEqual(JSON.parse(post.body), { purchase_id: 1, settlement_mode: "credit_adjust", reason: "Damaged",
    lines: [{ purchase_line_id: 10, qty_milli: 2000 }, { purchase_line_id: 11, qty_milli: 500 }] });
  assert.match(ui.notice(), /PR-1/);
});

test("a fraction on a whole-unit item, more than the available quantity, or no quantity at all posts nothing", async () => {
  const ui = load();
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "cash";
  for (const [line, value] of [[10, "1.5"], [10, "6"], [10, "0"]]) {
    ui.qty(10, ""); ui.qty(11, ""); ui.qty(line, value);
    await ui.submit();
  }
  assert.equal(ui.posts().length, 0);
});

test("credit adjustment is offered only for a credit bill that still has a balance", async () => {
  const ui = load();
  await ui.openTab();
  await ui.choosePurchase(1); assert.equal(ui.creditOption.disabled, false);
  await ui.choosePurchase(2); assert.equal(ui.creditOption.disabled, true);
  const none = load({ outstanding: [] });
  await none.openTab(); await none.choosePurchase(1); assert.equal(none.creditOption.disabled, true);
});

test("the debit note button opens the server-rendered note in a new tab", async () => {
  const ui = load({ returns: PRIOR_RETURN });
  await ui.openTab();
  assert.match(ui.nodes["#purchase-return-rows"].innerHTML, /data-debit-note="1"/);
  await ui.click({ debitNote: "1" });
  assert.deepEqual(ui.opened[0], ["/api/purchase-returns/1/debit-note", "_blank", "noopener"]);
});

test("a server refusal is shown as 'not posted' with the server's reason", async () => {
  const ui = load({ post: () => ({ ok: false, status: 400, json: async () => ({ detail: "Line 1: only 3000 milli-units are left to return" }) }) });
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "cash"; ui.qty(10, "1");
  await ui.submit();
  assert.match(ui.notice(), /not posted/i);
  assert.match(ui.notice(), /left to return/);
});

// ---------------------------------------------------------------- Part 2: gaps (RED until fixed)
test("GAP 1: a lost connection is not reported as 'not posted'; lists are refreshed and the user is told to check first", async () => {
  const ui = load({ post: () => { throw new Error("connection lost after submit"); } });
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "cash"; ui.qty(10, "1");
  const listReadsBefore = ui.calls.filter((c) => c.url === "/api/purchase-returns").length;
  await ui.submit();
  assert.doesNotMatch(ui.notice(), /not posted/i, "the server may have posted; the screen must not say it did not");
  assert.match(ui.notice(), /could not confirm/i);
  assert.match(ui.notice(), /check .*purchase returns.* before/i);
  assert.ok(ui.calls.filter((c) => c.url === "/api/purchase-returns").length > listReadsBefore, "the return list was not refreshed after the unclear outcome");
});

test("GAP 2: settlement is never preselected, so Cash cannot be posted by default", async () => {
  assert.equal(shippedSettlement().initial, "", "index.html preselects a settlement mode");
  assert.equal(shippedSettlement().options[0].text, "Choose settlement", "the empty choice is too long to fit the compact form column");
  assert.equal(shippedSettlement().required, true, "the settlement select must be required");
  const ui = load();
  await ui.openTab(); await ui.choosePurchase(1);
  ui.qty(10, "1");
  await ui.submit();                                             // nothing chosen
  assert.equal(ui.posts().length, 0);
  assert.match(ui.notice(), /settle/i);
});

test("GAP 2b: moving from a credit bill to a bill that cannot take credit adjust clears the choice instead of switching to Cash", async () => {
  const ui = load();
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "credit_adjust";
  await ui.choosePurchase(2);
  assert.equal(ui.settlement.value, "", "the select was silently changed to " + ui.settlement.value);
});

test("GAP 3: after a successful post the reason and settlement start empty for the next return", async () => {
  const ui = load();
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "cash"; ui.reason.value = "Damaged"; ui.qty(10, "1");
  await ui.submit();
  assert.equal(ui.posts().length, 1);
  assert.equal(ui.reason.value, "");
  assert.equal(ui.settlement.value, "");
});

test("GAP 4: on a credit bill with a balance the hint says a cash, UPI or bank refund does not reduce what is owed", async () => {
  const ui = load();
  await ui.openTab(); await ui.choosePurchase(1);
  assert.match(ui.hint(), /does not (reduce|change)/i);
  assert.match(ui.hint(), /credit adjust/i);
});

test("purchase-return idempotency key survives an unclear response and page reload, then clears after replay succeeds", async () => {
  const session = {};
  const uncertain = load({ session, post: () => { throw new Error("connection lost after submit"); } });
  await uncertain.openTab(); await uncertain.choosePurchase(1);
  uncertain.settlement.value = "cash"; uncertain.qty(10, "1");
  await uncertain.submit();
  const firstKey = uncertain.posts()[0].headers["Idempotency-Key"];
  assert.ok(firstKey, "the POST did not carry an idempotency key");

  // A full reload loses the in-memory form state, but re-entering the same intent must recover its key from sessionStorage.
  const reloaded = load({ session, post: () => ({ ok: true, status: 200, json: async () => ({ id: 1, return_no: "PR-1", total: 2360 }) }) });
  await reloaded.openTab(); await reloaded.choosePurchase(1);
  reloaded.settlement.value = "cash"; reloaded.qty(10, "1");
  await reloaded.submit();
  assert.equal(reloaded.posts()[0].headers["Idempotency-Key"], firstKey);
  assert.match(reloaded.notice(), /PR-1/);
  assert.equal(Object.keys(session).length, 0, "successful replay left a stale pending key behind");
});

test("a replay response says the return was already posted and no new return was made", async () => {
  const ui = load({ post: () => response({ id: 1, return_no: "PR-1", total: 2360 }, 200, { "Idempotent-Replay": "true" }) });
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "cash"; ui.qty(10, "1"); ui.reason.value = "Damaged";
  await ui.submit();
  assert.match(ui.notice(), /already posted as PR-1/i);
  assert.match(ui.notice(), /no new return was made/i);
  assert.doesNotMatch(ui.notice(), /^Purchase return PR-1 posted/i);
});

test("a 5xx keeps the key for the same request across a reload", async () => {
  const session = {};
  const first = load({ session, post: () => response({ detail: "temporary server error" }, 503) });
  await first.openTab(); await first.choosePurchase(1);
  first.settlement.value = "cash"; first.qty(10, "1"); first.reason.value = "Damaged";
  await first.submit();
  const firstKey = first.posts()[0].headers["Idempotency-Key"];

  const reloaded = load({ session, post: () => response({ id: 1, return_no: "PR-1", total: 2360 }, 201) });
  await reloaded.openTab(); await reloaded.choosePurchase(1);
  reloaded.settlement.value = "cash"; reloaded.qty(10, "1"); reloaded.reason.value = "Damaged";
  await reloaded.submit();
  assert.equal(reloaded.posts()[0].headers["Idempotency-Key"], firstKey);
});

test("a definite 4xx clears its key so an unchanged retry gets a new one", async () => {
  const session = {};
  let count = 0;
  const ui = load({ session, post: () => ++count === 1
    ? response({ detail: "request conflict" }, 409)
    : response({ id: 2, return_no: "PR-2", total: 2360 }, 201) });
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "cash"; ui.qty(10, "1"); ui.reason.value = "Damaged";
  await ui.submit();
  const firstKey = ui.posts()[0].headers["Idempotency-Key"];
  await ui.submit();
  assert.notEqual(ui.posts()[1].headers["Idempotency-Key"], firstKey);
});

test("changing the payload after an uncertain outcome gets a fresh key", async () => {
  const session = {};
  let count = 0;
  const ui = load({ session, post: () => ++count === 1
    ? Promise.reject(new Error("connection lost after submit"))
    : response({ id: 2, return_no: "PR-2", total: 2360 }, 201) });
  await ui.openTab(); await ui.choosePurchase(1);
  ui.settlement.value = "cash"; ui.qty(10, "1"); ui.reason.value = "Damaged";
  await ui.submit();
  const firstKey = ui.posts()[0].headers["Idempotency-Key"];
  ui.reason.value = "Different damaged item";
  await ui.submit();
  assert.notEqual(ui.posts()[1].headers["Idempotency-Key"], firstKey);
});

test("README documents the required purchase-return idempotency header and replay response", () => {
  const readme = read("../README.md");
  const section = readme.split("## Purchase returns")[1].split("\n## ")[0];
  assert.match(section, /POST \/api\/purchase-returns[^\n]*Idempotency-Key/i);
  assert.match(section, /Idempotent-Replay/i);
  assert.match(section, /unique `Idempotency-Key`/i);
  assert.match(section, /exact retry/i);
  assert.match(section, /Example[\s\S]*?Idempotency-Key/i);
  assert.doesNotMatch(readme, /Purchase-return retries remain a documented idempotency limitation/i);
  const handoff = read("../AxomKartV4_CURRENT_HANDOFF.md");
  assert.doesNotMatch(handoff, /Purchase-return retries remain a documented idempotency limitation/i);
});

test("index.html bumps the supplier-ledger cache token for replay messaging", () => {
  assert.match(INDEX, /supplier-ledger\.js\?v=purchase-return-replay-20261203/);
});
