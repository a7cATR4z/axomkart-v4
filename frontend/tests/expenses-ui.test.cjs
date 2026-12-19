const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");

test("expense screen reuses a key for an unchanged retry and refreshes it after success", async () => {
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
  const formValues = { category_code: "5100", mode: "cash", amount: "25.00", description: "Rent" };
  let postAttempts = 0;
  const postHeaders = [];
  const window = {
    axomUser: { role: "owner" },
    axomAuthReady: Promise.resolve({ role: "owner" }),
    AxomKartMoney: { parse: (value) => Math.round(Number(value) * 100) },
    crypto: { randomUUID: (() => { let n = 0; return () => `key-${++n}`; })() },
    prompt: () => null,
  };
  const document = { querySelector: getElement };
  class MockFormData {
    get(name) { return formValues[name] || ""; }
  }
  async function fetch(_path, options = {}) {
    if (options.method === "POST") {
      postHeaders.push(options.headers);
      postAttempts += 1;
      if (postAttempts === 1) throw new Error("connection lost after submit");
      return { ok: true, status: 201, json: async () => ({ expense_no: `EX-${postAttempts - 1}`, amount: 2500, entry_date: "2026-11-21" }) };
    }
    return { ok: true, status: 200, json: async () => [] };
  }
  vm.runInNewContext(fs.readFileSync(path.join(frontend, "expenses.js"), "utf8"), {
    window, document, fetch, crypto: window.crypto, FormData: MockFormData, URLSearchParams,
    Intl, Date, Math, String, Number, Object, Array, Promise, encodeURIComponent,
  });
  await Promise.resolve();
  window.loadExpensesView();
  await new Promise((resolve) => setImmediate(resolve));
  const submit = listeners.get("#expense-form:submit");
  const event = { preventDefault() {}, currentTarget: getElement("#expense-form") };
  await submit(event);
  await submit(event);
  await submit(event);
  assert.equal(postHeaders[0]["Idempotency-Key"], postHeaders[1]["Idempotency-Key"]);
  assert.notEqual(postHeaders[1]["Idempotency-Key"], postHeaders[2]["Idempotency-Key"]);
});

test("expense screen cache version changes with the screen implementation", () => {
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  const appScript = html.match(/<script src="\/app\.js\?v=([^"]+)"/);
  assert.ok(appScript, "app.js must have an explicit cache version");
  assert.notEqual(appScript[1], "money-parser-fix-20261121");
});
