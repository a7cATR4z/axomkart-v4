const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
const source = () => fs.readFileSync(path.join(frontend, "cash-movements.js"), "utf8");

// Builds the screen inside a vm with a mocked DOM, fetch and window. Objects the screen creates live in the vm realm.
function build({ role = "owner", confirmAnswer = true, formValues = {}, failFirstPost = false, post400 = false, history = [] } = {}) {
  const listeners = new Map();
  const elements = new Map();
  const getElement = (selector) => {
    if (!elements.has(selector)) {
      elements.set(selector, {
        hidden: false, value: "", textContent: "", innerHTML: "", className: "", dataset: {}, disabled: false,
        addEventListener(type, handler) { listeners.set(`${selector}:${type}`, handler); },
        reset() {},
      });
    }
    return elements.get(selector);
  };
  const values = Object.assign({ kind: "bank_deposit", amount: "500.00", memo: "" }, formValues);
  const posts = [];
  let gets = 0;
  const confirms = [];
  let postAttempts = 0;
  const window = {
    axomUser: { role },
    axomAuthReady: Promise.resolve({ role }),
    AxomKartMoney: { parse: (value) => { const n = Number(String(value).replace(/,/g, "")); return Number.isFinite(n) && String(value).trim() !== "" ? Math.round(n * 100) : null; } },
    crypto: { randomUUID: (() => { let n = 0; return () => `key-${++n}`; })() },
    confirm: (message) => { confirms.push(message); return confirmAnswer; },
  };
  class MockFormData { get(name) { return values[name] == null ? "" : values[name]; } }
  async function fetch(url, options = {}) {
    if (options.method === "POST") {
      posts.push({ url, headers: options.headers, body: JSON.parse(options.body) });
      postAttempts += 1;
      if (failFirstPost && postAttempts === 1) throw new Error("connection lost after submit");
      if (post400) return { ok: false, status: 400, json: async () => ({ detail: "Not enough cash in the ledger" }) };
      return { ok: true, status: 201, json: async () => ({ document_no: `BD-${postAttempts}`, kind: "bank_deposit", amount: 50000, entry_date: "2026-11-26", memo: "x" }) };
    }
    gets += 1;
    return { ok: true, status: 200, json: async () => history };
  }
  vm.runInNewContext(source(), {
    window, document: { querySelector: getElement }, fetch, crypto: window.crypto, FormData: MockFormData,
    Intl, Date, Math, String, Number, Object, Array, Promise, JSON, encodeURIComponent,
  });
  return { window, getElement, listeners, posts, confirms, values, getCount: () => gets };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
const submitEvent = (ctx) => ({ preventDefault() {}, currentTarget: ctx.getElement("#cash-form") });

test("nav is shown to owner and manager but hidden from a cashier", async () => {
  for (const [role, hidden] of [["owner", false], ["manager", false], ["cashier", true]]) {
    const ctx = build({ role });
    await settle();
    assert.equal(ctx.getElement("#cash-nav").hidden, hidden, role);
  }
});

test("owner drawing is offered to the owner only", async () => {
  const owner = build({ role: "owner" });
  await settle();
  owner.window.loadCashMovementsView();
  await settle();
  assert.match(owner.getElement("#cash-kind").innerHTML, /owner_drawing/);
  const manager = build({ role: "manager" });
  await settle();
  manager.window.loadCashMovementsView();
  await settle();
  assert.doesNotMatch(manager.getElement("#cash-kind").innerHTML, /owner_drawing/);
  assert.match(manager.getElement("#cash-kind").innerHTML, /bank_deposit/);
  assert.match(manager.getElement("#cash-kind").innerHTML, /bank_withdrawal/);
});

test("posts the paise amount and kind, with an Idempotency-Key, after confirmation", async () => {
  const ctx = build({ formValues: { kind: "bank_withdrawal", amount: "1,250.50", memo: " Deposit slip 7 " } });
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  await ctx.listeners.get("#cash-form:submit")(submitEvent(ctx));
  assert.equal(ctx.posts.length, 1);
  assert.equal(ctx.posts[0].url, "/api/cash-movements");
  assert.equal(ctx.posts[0].body.kind, "bank_withdrawal");
  assert.equal(ctx.posts[0].body.amount, 125050);
  assert.equal(ctx.posts[0].body.memo, "Deposit slip 7");
  assert.ok(ctx.posts[0].headers["Idempotency-Key"]);
  assert.equal(ctx.confirms.length, 1);
});

test("an empty memo is omitted from the request", async () => {
  const ctx = build({ formValues: { memo: "   " } });
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  await ctx.listeners.get("#cash-form:submit")(submitEvent(ctx));
  assert.equal(ctx.posts.length, 1);
  assert.equal("memo" in ctx.posts[0].body, false);
});

test("cancelling the confirmation posts nothing", async () => {
  const ctx = build({ confirmAnswer: false });
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  await ctx.listeners.get("#cash-form:submit")(submitEvent(ctx));
  assert.equal(ctx.confirms.length, 1);
  assert.equal(ctx.posts.length, 0);
});

test("invalid or out-of-range amounts are refused before any request", async () => {
  for (const amount of ["", "0", "0.00", "abc", "-5", "1000000001"]) {
    const ctx = build({ formValues: { amount } });
    await settle();
    ctx.window.loadCashMovementsView();
    await settle();
    await ctx.listeners.get("#cash-form:submit")(submitEvent(ctx));
    assert.equal(ctx.posts.length, 0, `amount "${amount}" must not post`);
    assert.equal(ctx.confirms.length, 0, `amount "${amount}" must not reach the confirmation`);
  }
});

test("an unchanged retry after a failed submit reuses the key; a new success refreshes it", async () => {
  const ctx = build({ failFirstPost: true });
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  const submit = ctx.listeners.get("#cash-form:submit");
  await submit(submitEvent(ctx));   // fails after send
  await submit(submitEvent(ctx));   // unchanged retry succeeds
  await submit(submitEvent(ctx));   // same form again after success: a new movement
  assert.equal(ctx.posts.length, 3);
  assert.equal(ctx.posts[0].headers["Idempotency-Key"], ctx.posts[1].headers["Idempotency-Key"]);
  assert.notEqual(ctx.posts[1].headers["Idempotency-Key"], ctx.posts[2].headers["Idempotency-Key"]);
});

test("a second submit while one is in flight is ignored (double click)", async () => {
  const ctx = build();
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  const submit = ctx.listeners.get("#cash-form:submit");
  const first = submit(submitEvent(ctx));
  const second = submit(submitEvent(ctx));
  await Promise.all([first, second]);
  assert.equal(ctx.posts.length, 1);
});

test("history rows are escaped and show document number, kind and amount", async () => {
  const ctx = build({ history: [
    { document_no: "BD-1", kind: "bank_deposit", entry_date: "2026-11-26", amount: 50000, memo: "<img src=x onerror=alert(1)>", user_id: 1 },
    { document_no: "OD-1", kind: "owner_drawing", entry_date: "2026-11-26", amount: 10000, memo: null, user_id: 1 },
  ] });
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  const rows = ctx.getElement("#cash-rows").innerHTML;
  assert.doesNotMatch(rows, /<img/);
  assert.match(rows, /&lt;img/);
  assert.match(rows, /BD-1/);
  assert.match(rows, /Owner drawing/);
  assert.match(rows, /500\.00/);
});

test("a rejected fetch reloads history, warns to check Recent movements, and keeps the key", async () => {
  const ctx = build({ failFirstPost: true });
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  const submit = ctx.listeners.get("#cash-form:submit");
  const before = ctx.getCount();
  await submit(submitEvent(ctx));
  assert.equal(ctx.posts.length, 1);
  assert.equal(ctx.getCount(), before + 1, "history is reloaded once after a no-response failure");
  assert.equal(ctx.getElement("#cash-notice").textContent, "Could not confirm. Check Recent movements before posting again.");
  assert.equal(ctx.getElement("#cash-submit").disabled, false);
  await submit(submitEvent(ctx));   // unchanged retry
  assert.equal(ctx.posts.length, 2);
  assert.equal(ctx.posts[0].headers["Idempotency-Key"], ctx.posts[1].headers["Idempotency-Key"], "key kept for the unchanged retry");
});

test("an HTTP 400 shows the server message and does not warn or reload history", async () => {
  const ctx = build({ post400: true });
  await settle();
  ctx.window.loadCashMovementsView();
  await settle();
  const before = ctx.getCount();
  await ctx.listeners.get("#cash-form:submit")(submitEvent(ctx));
  assert.equal(ctx.posts.length, 1);
  assert.equal(ctx.getElement("#cash-notice").textContent, "Not enough cash in the ledger");
  assert.doesNotMatch(ctx.getElement("#cash-notice").textContent, /Could not confirm/);
  assert.equal(ctx.getCount(), before, "no history reload after an HTTP answer");
});

test("the screen is wired into the page with a changed cache token", () => {
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  const app = fs.readFileSync(path.join(frontend, "app.js"), "utf8");
  assert.match(html, /data-view="cash-movements"/);
  assert.match(html, /id="cash-movements-view"/);
  assert.match(html, /<script src="\/cash-movements\.js\?v=[^"]+"/);
  const appScript = html.match(/<script src="\/app\.js\?v=([^"]+)"/);
  assert.ok(appScript);
  assert.notEqual(appScript[1], "barcode-scan-20261124");
  assert.match(app, /"cash-movements"/);
  assert.match(app, /loadCashMovementsView/);
});
