const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function element(extra) {
  const attrs = {};
  return Object.assign({
    value: "", textContent: "", hidden: false, readOnly: false, title: "", className: "", innerHTML: "", options: [],
    tagName: "INPUT", dataset: {},
    addEventListener() {}, appendChild() {}, scrollIntoView() {}, reset() {}, querySelector() { return null; },
    closest() { return element(); },
    setAttribute(k, v) { attrs[k] = String(v); }, removeAttribute(k) { delete attrs[k]; }, getAttribute(k) { return k in attrs ? attrs[k] : null; },
  }, extra || {});
}

function load(locksResponse, onLocks) {
  const customerFields = {};
  for (const k of ["code", "name", "phone", "gstin", "address", "created_at", "notes"]) customerFields[k] = element();
  const customerForm = element({ elements: customerFields, querySelector: () => element() });
  const productFields = new Proxy({}, { get: (t, k) => (t[k] = t[k] || element()) });
  const nodes = { "#customer-form": customerForm, "#product-form": element({ elements: productFields }) };
  const document = {
    querySelector: s => (nodes[s] = nodes[s] || element()),
    querySelectorAll: () => [],
    addEventListener() {},
    createElement: () => element(),
  };
  const calls = [];
  const fetch = async url => {
    calls.push(url);
    if (url.endsWith("/locks") && onLocks) onLocks();
    const body = url.endsWith("/locks") ? locksResponse : { id: 7, code: "C007", name: "Ranjit", gstin: "18AAAAA0000A1Z5", address: "Fancy Bazar" };
    return { ok: true, status: 200, json: async () => body };
  };
  const context = { document, fetch, window: { AxomKartMoney: { parse: () => 0 } }, setTimeout: () => 0, clearTimeout() {}, console };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "masters.js"), "utf8") + "\n;this.__M=M;this.__open=openMasterEdit;this.__reset=resetMasterForm;", context);
  context.__M.tab = "customers";
  return { context, customerFields, calls, notice: nodes["#master-notice"] || document.querySelector("#master-notice") };
}

test("customer with bills and a GSTIN gets GSTIN, name and address read-only; phone and notes stay editable", async () => {
  const { context, customerFields, calls, notice } = load({ has_bills: true, locked_fields: ["gstin", "name", "address"] });
  await context.__open(7);
  assert.ok(calls.includes("/api/customers/7/locks"));
  for (const k of ["gstin", "name", "address"]) assert.equal(customerFields[k].readOnly, true, k);
  for (const k of ["phone", "notes", "code"]) assert.equal(customerFields[k].readOnly, false, k);
  assert.match(notice.textContent, /new customer code/);
  context.__reset();
  for (const k of ["gstin", "name", "address"]) assert.equal(customerFields[k].readOnly, false, k);
});

test("customer with bills and no GSTIN only has GSTIN read-only", async () => {
  const { context, customerFields } = load({ has_bills: true, locked_fields: ["gstin"] });
  await context.__open(7);
  assert.equal(customerFields.gstin.readOnly, true);
  assert.equal(customerFields.name.readOnly, false);
  assert.equal(customerFields.address.readOnly, false);
});

test("customer without bills stays fully editable", async () => {
  const { context, customerFields } = load({ has_bills: false, locked_fields: [] });
  await context.__open(7);
  for (const k of ["gstin", "name", "address", "phone"]) assert.equal(customerFields[k].readOnly, false, k);
});

test("locked inputs use readOnly, not disabled, so the form still submits unchanged values", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "masters.js"), "utf8");
  assert.match(source, /el\.readOnly=true/);
  assert.doesNotMatch(source, /customerLockFields[^;]*disabled/);
});

test("a late lock response for a previous customer is ignored", async () => {
  let ctx;
  const loaded = load({ has_bills: true, locked_fields: ["gstin", "name", "address"] }, () => { ctx.__M.editingId = 8; });
  ctx = loaded.context;
  await ctx.__open(7);
  for (const k of ["gstin", "name", "address"]) assert.equal(loaded.customerFields[k].readOnly, false, k);
});

test("opening an unlocked customer clears an earlier lock notice", async () => {
  const { context, notice } = load({ has_bills: false, locked_fields: [] });
  notice.hidden = false;
  notice.textContent = "This customer has bills, so GSTIN is locked.";
  await context.__open(7);
  assert.equal(notice.hidden, true);
});

test("a late lock response is ignored after switching away from the customers tab", async () => {
  let ctx;
  const loaded = load({ has_bills: true, locked_fields: ["gstin", "name", "address"] }, () => { ctx.__M.tab = "products"; });
  ctx = loaded.context;
  await ctx.__open(7);
  for (const k of ["gstin", "name", "address"]) assert.equal(loaded.customerFields[k].readOnly, false, k);
});
