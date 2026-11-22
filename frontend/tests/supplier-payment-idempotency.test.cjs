const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");

test("supplier payment screen reuses the intent key on retry and rotates it after success", async () => {
  const listeners = new Map();
  const elements = new Map();
  const getElement = (selector) => {
    if (!elements.has(selector)) {
      elements.set(selector, {
        id: selector.slice(1), hidden: false, value: "", textContent: "", innerHTML: "", className: "", dataset: {}, disabled: false,
        addEventListener(type, handler) { listeners.set(`${selector}:${type}`, handler); },
        reset() {}, scrollIntoView() {},
      });
    }
    return elements.get(selector);
  };
  const form = getElement("#supplier-payment-form");
  form.elements = {
    supplier_id: { value: "1" }, amount: { value: "10.00" }, mode: { value: "upi" },
    purchase_id: { value: "" }, allocation_amount: { value: "" }, notes: { value: "" },
  };
  let keyNumber = 0, postAttempts = 0;
  const headers = [], bodies = [];
  const crypto = { randomUUID: () => `supplier-payment-key-${++keyNumber}` };
  const window = {
    crypto, confirm: () => true,
    AxomKartMoney: { parse: (value) => Math.round(Number(value) * 100) },
    fetch: async (url, options = {}) => {
      if (options.method === "POST") {
        postAttempts += 1; headers.push(options.headers); bodies.push(options.body);
        if (postAttempts === 1) throw new Error("connection lost after submit");
        return { ok: true, status: 201, json: async () => ({ id: 1, payment_no: `SP-${postAttempts}`, amount: 1000, unallocated: 1000, allocations: [] }) };
      }
      const value = url === "/api/suppliers" ? [{ id: 1, name: "Supplier" }] : [];
      return { ok: true, status: 200, json: async () => value };
    },
  };
  const document = {
    querySelector: getElement,
    addEventListener(type, handler) { listeners.set(`document:${type}`, handler); },
  };
  class MockFormData {
    constructor(target) { this.target = target; }
    get(name) { return this.target.elements[name]?.value || ""; }
  }
  vm.runInNewContext(fs.readFileSync(path.join(frontend, "supplier-ledger.js"), "utf8"), {
    window, document, FormData: MockFormData, Intl, Date, Math, String, Number, Object, Array, Map, Promise, URLSearchParams,
  });
  const submit = listeners.get("document:submit");
  const event = { target: form, preventDefault() {} };
  for (let attempt = 0; attempt < 3; attempt += 1) {
    submit(event);
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  assert.equal(postAttempts, 3);
  assert.equal(headers[0]["Idempotency-Key"], headers[1]["Idempotency-Key"]);
  assert.notEqual(headers[1]["Idempotency-Key"], headers[2]["Idempotency-Key"]);
  assert.equal(bodies[0], bodies[1]);
  assert.ok(headers.every((entry) => entry["Content-Type"] === "application/json"));
});
