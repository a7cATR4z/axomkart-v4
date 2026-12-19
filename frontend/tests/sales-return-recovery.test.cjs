const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "..", "bills.js"), "utf8");
const tick = () => new Promise((resolve) => setTimeout(resolve, 5));
async function settle() { for (let i = 0; i < 20; i += 1) await tick(); }

function load(session, api, actor = { id: 2, role: "cashier", name: "Cashier" }, formValues = {}) {
  const listeners = {}, nodes = new Map(), notices = [], form = { refund_mode: "cash", reason: "Customer return", approved_by: "2", approver_pin: "", ...formValues };
  let keyCount = 0;
  const qtyInput = { value: "1", dataset: { max: "1000", lineId: "11" } };
  const saveButton = { disabled: true };
  const returnForm = { id: "bill-return-submit", querySelectorAll: () => [qtyInput],
    querySelector: () => saveButton };
  const node = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, { id: selector.slice(1), value: "", textContent: "", innerHTML: "", hidden: false,
      className: "", dataset: {}, disabled: false, classList: { toggle() {}, add() {}, remove() {} },
      scrollIntoView() {}, querySelector: () => saveButton, querySelectorAll: () => [] });
    return nodes.get(selector);
  };
  const document = { querySelector: (selector) => selector === "#bill-return-submit" ? returnForm : node(selector),
    querySelectorAll: () => [], addEventListener: (type, fn) => { listeners[type] = fn; } };
  const window = { axomUser: actor, crypto: { randomUUID: () => "sales-return-key-" + (keyCount += 1) }, sessionStorage: {
    getItem: (key) => Object.hasOwn(session, key) ? session[key] : null,
    setItem: (key, value) => { session[key] = String(value); }, removeItem: (key) => { delete session[key]; },
  }, confirm: () => true, open() {} };
  class FormDataMock { get(name) { return form[name] || ""; } }
  const context = { window, document, S: { receiptCustomers: [], users: [] }, api, notice: (message) => notices.push(message),
    esc: (value) => String(value || ""), money: (value) => String(value), qtext: (value) => String(value),
    parseQty: (value) => Math.round(Number(value) * 1000), FormData: FormDataMock,
    Intl, Date, Math, String, Number, Object, Array, Map, Promise, URLSearchParams, Error, setTimeout, console };
  vm.runInNewContext(script, context);
  const target = (selector, dataset = {}) => ({ closest: (wanted) => wanted === selector ? { dataset } : null });
  return { nodes, notices, form, async click(selector, dataset = {}) { listeners.click({ target: target(selector, dataset) }); await settle(); },
    async preview() { listeners.click({ target: target("[data-return-preview]") }); await settle(); },
    async submit() { listeners.submit({ target: returnForm, preventDefault() {} }); await settle(); },
    async submitVoid() { listeners.submit({ target: { id: "bill-void-submit" }, preventDefault() {} }); await settle(); } };
}

const bill = { id: 1, invoice_no: "1001", status: "posted", voided: false, customer_id: null, net_total: 10000, credit_due: 0,
  lines: [{ id: 11, product: "Rice", hsn: "1006", qty_milli: 1000, returned_qty_milli: 0, returnable_qty_milli: 1000, line_total: 10000, unit: "kg", igst: 0 }], payments: [] };
const keyStorage = "axomkart.sales-return-void.pending-keys.v1";

test("unclear sales return survives reload, exposes a per-action recovery button, and clears after replay", async () => {
  const session = {}, postedRequests = [];
  let loseFirstResponse = true;
  const api = async (url, options = {}) => {
    if (url === "/api/bills/1") return bill;
    if (url === "/api/returns?bill_id=1") return [];
    if (url === "/api/bills?limit=100") return [];
    if (url === "/api/returns/preview") return { refund_amount: 10000, taxable: 9524, cgst: 238, sgst: 238 };
    if (url === "/api/returns" && options.method === "POST") {
      postedRequests.push(options);
      if (loseFirstResponse) { loseFirstResponse = false; throw new Error("connection lost"); }
      return { return_no: "SR-1", refund_amount: 10000, _idempotentReplay: true };
    }
    return [];
  };
  const first = load(session, api);
  await first.click("[data-bill-open]", { billOpen: "1" });
  await first.click("[data-return-open]");
  await first.preview();
  await first.submit();
  assert.match(first.notices.at(-1), /Could not confirm/);
  const saved = JSON.parse(session[keyStorage]);
  const [signature, entry] = Object.entries(saved)[0];
  assert.equal(entry.actor_id, 2);
  assert.equal(entry.kind, "return");
  assert.equal("approver_pin" in entry.body, false);
  assert.equal(postedRequests[0].headers["Idempotency-Key"], "sales-return-key-1");

  const afterReload = load(session, api);
  await afterReload.click("[data-bill-open]", { billOpen: "1" });
  const detail = afterReload.nodes.get("#bill-detail").innerHTML;
  assert.match(detail, /Unconfirmed sales return/);
  assert.match(detail, /data-retry-return-void="0"/);
  assert.match(detail, /Retry saved sales return/);
  await afterReload.click("[data-retry-return-void]", { retryReturnVoid: "0" });
  assert.equal(postedRequests.length, 2, afterReload.notices.join(" | "));
  assert.equal(postedRequests[1].headers["Idempotency-Key"], "sales-return-key-1");
  assert.equal(JSON.parse(postedRequests[1].body).approver_pin, undefined);
  assert.match(afterReload.notices.at(-1), /already posted as SR-1; no new return was made/);
  assert.equal(Object.hasOwn(session, keyStorage), false);
  assert.ok(signature);
});

test("unclear bill void retries the exact void URL with the same key and reports replay clearly", async () => {
  const session = { [keyStorage]: JSON.stringify({
    pending: { key: "void-retry-key", path: "/api/bills/1/void", kind: "void", bill_id: 1, actor_id: 2,
      body: { refund_mode: "cash", reason: "Customer changed mind", approved_by: 2 } },
  }) };
  const posts = [];
  const api = async (url, options = {}) => {
    if (options.method === "POST") {
      posts.push({ url, options });
      return { return: { return_no: "VD-1001-1" }, _idempotentReplay: true };
    }
    if (url === "/api/bills/1") return bill;
    if (url === "/api/returns?bill_id=1" || url === "/api/bills?limit=100") return [];
    return [];
  };
  const ui = load(session, api);
  await ui.click("[data-bill-open]", { billOpen: "1" });
  await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, "/api/bills/1/void");
  assert.equal(posts[0].options.headers["Idempotency-Key"], "void-retry-key");
  assert.equal(JSON.parse(posts[0].options.body).approver_pin, undefined);
  assert.match(ui.notices.at(-1), /already posted as VD-1001-1; no new void was made/);
  assert.equal(Object.hasOwn(session, keyStorage), false);
});

test("one bill detail lists every pending action and prevents retry as another signed-in user", async () => {
  const session = { [keyStorage]: JSON.stringify({
    a: { key: "k-a", path: "/api/returns", kind: "return", bill_id: 1, actor_id: 2, body: { bill_id: 1 } },
    b: { key: "k-b", path: "/api/bills/1/void", kind: "void", bill_id: 1, actor_id: 2, body: { reason: "test" } },
  }) };
  let posts = 0;
  const api = async (url, options = {}) => {
    if (options.method === "POST") { posts += 1; return {}; }
    if (url === "/api/bills/1") return bill;
    if (url === "/api/returns?bill_id=1" || url === "/api/bills?limit=100") return [];
    return [];
  };
  const ui = load(session, api, { id: 3, role: "manager", name: "Other" });
  await ui.click("[data-bill-open]", { billOpen: "1" });
  const detail = ui.nodes.get("#bill-detail").innerHTML;
  assert.match(detail, /Unconfirmed sales return/);
  assert.match(detail, /Unconfirmed void/);
  assert.match(detail, /Sign in as the user who started this action/);
  assert.equal((detail.match(/data-retry-return-void=/g) || []).length, 0);
  assert.equal(posts, 0);
});

test("every same-user pending action gets its own retry control", async () => {
  const session = { [keyStorage]: JSON.stringify({
    a: { key: "k-a", path: "/api/returns", kind: "return", bill_id: 1, actor_id: 2, body: { bill_id: 1 } },
    b: { key: "k-b", path: "/api/bills/1/void", kind: "void", bill_id: 1, actor_id: 2, body: { reason: "test" } },
  }) };
  const api = async (url) => url === "/api/bills/1" ? bill : [];
  const ui = load(session, api);
  await ui.click("[data-bill-open]", { billOpen: "1" });
  const detail = ui.nodes.get("#bill-detail").innerHTML;
  assert.match(detail, /data-retry-return-void="0"/);
  assert.match(detail, /data-retry-return-void="1"/);
  assert.match(detail, /Retry saved sales return/);
  assert.match(detail, /Retry saved void/);
});

test("approver PIN is requested only after an uncommitted retry is refused and uses a password field", async () => {
  const session = { [keyStorage]: JSON.stringify({
    pending: { key: "pin-retry-key", path: "/api/returns", kind: "return", bill_id: 1, actor_id: 2,
      body: { bill_id: 1, approved_by: 4, refund_mode: "cash", reason: "return", lines: [{ bill_line_id: 11, qty_milli: 1000 }] } },
  }) };
  const posts = [];
  const api = async (url, options = {}) => {
    if (options.method === "POST") {
      const body = JSON.parse(options.body); posts.push(body);
      if (!body.approver_pin) { const error = new Error("Approver PIN required"); error.status = 403; throw error; }
      return { return_no: "SR-2", refund_amount: 10000 };
    }
    if (url === "/api/bills/1") return bill;
    if (url === "/api/returns?bill_id=1" || url === "/api/bills?limit=100") return [];
    return [];
  };
  const ui = load(session, api);
  await ui.click("[data-bill-open]", { billOpen: "1" });
  await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
  assert.equal(posts.length, 1);
  assert.equal(posts[0].approver_pin, undefined);
  assert.match(ui.nodes.get("#bill-detail").innerHTML, /type="password"[^>]*data-retry-pin="0"/);
  assert.equal(JSON.parse(session[keyStorage]).pending.body.approver_pin, undefined);
  ui.nodes.get('[data-retry-pin="0"]').value = "123456";
  await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
  assert.equal(posts[1].approver_pin, "123456");
  assert.equal(Object.hasOwn(session, keyStorage), false);
  assert.equal(ui.notices.at(-1), "Return SR-2 recorded.");
});

const refusedPin = () => { const error = new Error("Incorrect approver PIN"); error.status = 403; return error; };

test("a first return refused with 403 for a wrong approver PIN is shown as refused, not unconfirmed, and retries with the same key", async () => {
  const session = {}, posts = [];
  const api = async (url, options = {}) => {
    if (url === "/api/returns/preview") return { refund_amount: 10000, taxable: 9524, cgst: 238, sgst: 238 };
    if (url === "/api/returns" && options.method === "POST") {
      const body = JSON.parse(options.body); posts.push({ key: options.headers["Idempotency-Key"], pin: body.approver_pin });
      if (body.approver_pin !== "123456") throw refusedPin();
      return { return_no: "SR-3", refund_amount: 10000 };
    }
    return url === "/api/bills/1" ? bill : [];
  };
  const ui = load(session, api, { id: 2, role: "cashier", name: "Cashier" }, { approved_by: "4", approver_pin: "000000" });
  await ui.click("[data-bill-open]", { billOpen: "1" });
  await ui.click("[data-return-open]");
  await ui.preview();
  await ui.submit();
  assert.match(ui.notices.at(-1), /refused/i);
  assert.match(ui.notices.at(-1), /not posted/i);
  assert.doesNotMatch(ui.notices.at(-1), /unconfirmed|could not confirm/i);
  const [, entry] = Object.entries(JSON.parse(session[keyStorage]))[0];
  assert.equal(entry.key, "sales-return-key-1");
  assert.equal("approver_pin" in entry.body, false);

  const reloaded = load(session, api, { id: 2, role: "cashier", name: "Cashier" }, { approved_by: "4" });
  await reloaded.click("[data-bill-open]", { billOpen: "1" });
  const detail = reloaded.nodes.get("#bill-detail").innerHTML;
  assert.doesNotMatch(detail, /unconfirmed/i);
  assert.match(detail, /refused and not posted/i);

  ui.form.approver_pin = "123456";
  await ui.preview();
  await ui.submit();
  assert.equal(posts.length, 2);
  assert.equal(posts[1].key, "sales-return-key-1");
  assert.equal(posts[1].pin, "123456");
  assert.equal(Object.hasOwn(session, keyStorage), false);
  assert.match(ui.notices.at(-1), /Return SR-3 recorded/);
});

test("a first void refused with 403 for a wrong approver PIN is shown as refused, not unconfirmed, and retries with the same key", async () => {
  const session = {}, posts = [];
  const api = async (url, options = {}) => {
    if (options.method === "POST") {
      const body = JSON.parse(options.body); posts.push({ url, key: options.headers["Idempotency-Key"], pin: body.approver_pin });
      if (body.approver_pin !== "123456") throw refusedPin();
      return { return: { return_no: "VD-1001-1" } };
    }
    return url === "/api/bills/1" ? bill : [];
  };
  const ui = load(session, api, { id: 2, role: "cashier", name: "Cashier" }, { reason: "Wrong item", approved_by: "4", approver_pin: "000000" });
  await ui.click("[data-bill-open]", { billOpen: "1" });
  await ui.submitVoid();
  assert.match(ui.notices.at(-1), /refused/i);
  assert.match(ui.notices.at(-1), /not posted/i);
  assert.doesNotMatch(ui.notices.at(-1), /unconfirmed|could not confirm/i);
  assert.equal(Object.values(JSON.parse(session[keyStorage]))[0].key, "sales-return-key-1");

  const reloaded = load(session, api, { id: 2, role: "cashier", name: "Cashier" }, { approved_by: "4" });
  await reloaded.click("[data-bill-open]", { billOpen: "1" });
  assert.doesNotMatch(reloaded.nodes.get("#bill-detail").innerHTML, /unconfirmed/i);

  ui.form.approver_pin = "123456";
  await ui.submitVoid();
  assert.equal(posts.length, 2);
  assert.equal(posts[1].url, "/api/bills/1/void");
  assert.equal(posts[1].key, "sales-return-key-1");
  assert.equal(posts[1].pin, "123456");
  assert.equal(Object.hasOwn(session, keyStorage), false);
  assert.match(ui.notices.at(-1), /Bill voided/);
});

test("a refused saved action that is then retried with an unclear result is unconfirmed again", async () => {
  const session = {}; let mode = "refuse";
  const api = async (url, options = {}) => {
    if (options.method === "POST") {
      if (mode === "refuse") throw refusedPin();
      const error = new Error("Server error"); error.status = 503; throw error;
    }
    return url === "/api/bills/1" ? bill : [];
  };
  const ui = load(session, api, { id: 2, role: "cashier", name: "Cashier" }, { reason: "Wrong item", approved_by: "4", approver_pin: "000000" });
  await ui.click("[data-bill-open]", { billOpen: "1" });
  await ui.submitVoid();
  mode = "unclear";
  await ui.click("[data-bill-open]", { billOpen: "1" });
  await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
  assert.match(ui.nodes.get("#bill-detail").innerHTML, /Unconfirmed void/);
  assert.doesNotMatch(ui.nodes.get("#bill-detail").innerHTML, /refused and not posted/i);
});

for (const [name, status, entry, billOnly] of [
  ["return with HTTP 503", 503, { key: "k-503", path: "/api/returns", kind: "return", bill_id: 1, actor_id: 2, body: { bill_id: 1, approved_by: 2, refund_mode: "cash", lines: [{ bill_line_id: 11, qty_milli: 1000 }] } }],
  ["void with no response", undefined, { key: "k-lost", path: "/api/bills/1/void", kind: "void", bill_id: 1, actor_id: 2, body: { refund_mode: "cash", reason: "Wrong item", approved_by: 2 } }],
]) {
  test("saved " + name + " keeps its key and reloads the bill details", async () => {
    const session = { [keyStorage]: JSON.stringify({ pending: entry }) }, reads = { bill: 0, returns: 0, list: 0 }, keys = [];
    const api = async (url, options = {}) => {
      if (options.method === "POST") { keys.push(options.headers["Idempotency-Key"]); const error = new Error(status ? "Server error" : "connection lost"); error.status = status; throw error; }
      if (url === "/api/bills/1") { reads.bill += 1; return bill; }
      if (url === "/api/returns?bill_id=1") { reads.returns += 1; return []; }
      if (url === "/api/bills?limit=100") { reads.list += 1; return []; }
      return [];
    };
    const ui = load(session, api);
    await ui.click("[data-bill-open]", { billOpen: "1" });
    assert.deepEqual(reads, { bill: 1, returns: 1, list: 0 });
    await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
    assert.deepEqual(keys, [entry.key]);
    assert.deepEqual(reads, { bill: 2, returns: 2, list: 1 });
    assert.equal(JSON.parse(session[keyStorage]).pending.key, entry.key);
    assert.match(ui.notices.at(-1), /still unclear/);
    assert.match(ui.nodes.get("#bill-detail").innerHTML, /data-retry-return-void="0"/);
    await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
    assert.deepEqual(keys, [entry.key, entry.key]);
  });
}

for (const [name, entry] of [
  ["return", { key: "k-ret", path: "/api/returns", kind: "return", bill_id: 1, actor_id: 2, body: { bill_id: 1, approved_by: 4, refund_mode: "cash", reason: "return", lines: [{ bill_line_id: 11, qty_milli: 1000 }] } }],
  ["void", { key: "k-void", path: "/api/bills/1/void", kind: "void", bill_id: 1, actor_id: 2, body: { refund_mode: "cash", reason: "Wrong item", approved_by: 4 } }],
]) {
  test("saved " + name + " retried and refused with 403 is shown as refused, keeps its key, asks for the PIN, then follows later outcomes", async () => {
    const session = { [keyStorage]: JSON.stringify({ pending: entry }) }, posts = []; let outcome = "refuse";
    const api = async (url, options = {}) => {
      if (options.method === "POST") {
        const body = JSON.parse(options.body); posts.push({ key: options.headers["Idempotency-Key"], pin: body.approver_pin });
        if (outcome === "refuse") throw refusedPin();
        if (outcome === "unclear") { const error = new Error("Server error"); error.status = 503; throw error; }
        return name === "return" ? { return_no: "SR-9", refund_amount: 10000 } : { return: { return_no: "VD-1001-2" } };
      }
      return url === "/api/bills/1" ? bill : [];
    };
    const ui = load(session, api);
    const html = () => ui.nodes.get("#bill-detail").innerHTML;
    await ui.click("[data-bill-open]", { billOpen: "1" });
    assert.match(html(), /Unconfirmed/);
    await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
    assert.equal(posts.length, 1);
    assert.equal(posts[0].pin, undefined);
    assert.doesNotMatch(html(), /unconfirmed/i);
    assert.match(html(), /refused and not posted/i);
    assert.match(html(), /type="password"[^>]*data-retry-pin="0"/);
    assert.equal(JSON.parse(session[keyStorage]).pending.key, entry.key);
    assert.equal(JSON.stringify(session[keyStorage]).includes("approver_pin"), false);
    assert.match(ui.notices.at(-1), /not posted/i);

    ui.nodes.get('[data-retry-pin="0"]').value = "000000";
    await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
    assert.deepEqual(posts.map((p) => p.key), [entry.key, entry.key]);
    assert.match(html(), /refused and not posted/i);
    assert.equal(session[keyStorage].includes("000000"), false);

    outcome = "unclear";
    await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
    assert.match(html(), /Unconfirmed/);
    assert.doesNotMatch(html(), /refused and not posted/i);
    assert.equal(JSON.parse(session[keyStorage]).pending.key, entry.key);

    outcome = "ok"; ui.nodes.get('[data-retry-pin="0"]').value = "123456";
    await ui.click("[data-retry-return-void]", { retryReturnVoid: "0" });
    assert.equal(posts.at(-1).key, entry.key);
    assert.equal(posts.at(-1).pin, "123456");
    assert.equal(Object.hasOwn(session, keyStorage), false);
  });
}
