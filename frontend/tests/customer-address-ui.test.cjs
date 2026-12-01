// G2 design test 7, written before any code. Owner clarification (1 Dec 2026): the address field gets a NON-BLOCKING hint only.
// No native `required`, no setCustomValidity, no client-side GSTIN/address validation: the server's 422 message is the only
// blocker and it is shown through the existing masterErrorText path.
//
// RED until the code exists: hint (3), badge presence (1), lock-notice wording for a billed blank-address GSTIN customer (1).
// GUARD (passes today, must keep passing): no blocking `required`, phone-only and invalid saves are still sent, the server
// message is shown verbatim, no badge for other rows or for suppliers, the other two lock notices are unchanged.
//
// Contract pinned here for owner approval (wording and element id are proposals, not yet in masters.js / index.html):
const HINT = "A customer with a GSTIN needs an address for the tax invoice.";            // #customer-address-hint, hidden unless a GSTIN is present
const BADGE = "Address missing";                                                        // inside the customers list row
const NOTICE_BLANK_ADDRESS = "This customer has bills, so GSTIN and name are locked. The address is blank, so you can still add it. Phone and notes stay editable. Create a new customer code for a changed GSTIN.";
const NOTICE_ALL_LOCKED = "This customer has bills, so GSTIN, name and address are locked. Phone and notes stay editable. Create a new customer code for a changed GSTIN.";   // existing text, unchanged
const NOTICE_GSTIN_ONLY = "This customer has bills, so GSTIN is locked. Create a new customer code to bill under a GSTIN.";                                              // existing text, unchanged
const SERVER_422 = "Enter the buyer's address: a customer with a GSTIN needs one for the tax invoice.";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const G = "18AAAAA0000A1Z5";
const MASTERS_SRC = fs.readFileSync(path.join(__dirname, "..", "masters.js"), "utf8");
const INDEX_SRC = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");

// ---- harness (copied from customer-lock-ui.test.cjs, extended: recorded listeners, setCustomValidity spy, FormData stub) ----
function element(extra) {
  const attrs = {};
  const listeners = {};
  return Object.assign({
    value: "", textContent: "", hidden: false, readOnly: false, required: false, title: "", className: "", innerHTML: "", options: [],
    tagName: "INPUT", dataset: {}, validity: [],
    listeners,
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    appendChild() {}, scrollIntoView() {}, reset() {}, querySelector() { return null; },
    closest() { return element(); },
    setCustomValidity(message) { this.validity.push(message); },
    setAttribute(k, v) { attrs[k] = String(v); }, removeAttribute(k) { delete attrs[k]; }, getAttribute(k) { return k in attrs ? attrs[k] : null; },
  }, extra || {});
}

class FormDataStub {
  constructor(form) { this._v = (form && form.__values) || {}; }
  entries() { return Object.entries(this._v)[Symbol.iterator](); }
  has(key) { return key in this._v; }
}

function load({ row, locks, responder } = {}) {
  const customerFields = {};
  for (const k of ["code", "name", "phone", "gstin", "address", "created_at", "notes"]) customerFields[k] = element({ name: k });
  const customerForm = element({ elements: customerFields, tagName: "FORM", querySelector: () => element() });
  for (const f of Object.values(customerFields)) f.closest = sel => (/form/.test(String(sel)) ? customerForm : null);
  for (const f of Object.values(customerFields)) f.form = customerForm;
  const productFields = new Proxy({}, { get: (t, k) => (t[k] = t[k] || element()) });
  const hint = element({ hidden: true, textContent: "" });
  const notice = element({ hidden: true });
  const nodes = {
    "#customer-form": customerForm, "#product-form": element({ elements: productFields }),
    "#customer-address-hint": hint, "#master-notice": notice, "#master-rows": element(), "#master-search": element(),
  };
  const document = {
    querySelector: s => (nodes[s] = nodes[s] || element()),
    querySelectorAll: () => [],
    addEventListener(type, fn) { (document.listeners[type] = document.listeners[type] || []).push(fn); },
    listeners: {},
    createElement: () => element(),
  };
  const calls = [];
  const fetch = async (url, opt = {}) => {
    const call = { url, method: opt.method || "GET", body: opt.body ? JSON.parse(opt.body) : undefined };
    calls.push(call);
    let out = responder && responder(call);
    if (!out) {
      if (url.endsWith("/locks")) out = { status: 200, body: locks || { has_bills: false, locked_fields: [] } };
      else if (/\/api\/customers\/\d+$/.test(url) && call.method === "GET") out = { status: 200, body: row || { id: 7, code: "C007", name: "Ranjit", gstin: G, address: "" } };
      else if (url.includes("?active=")) out = { status: 200, body: [] };
      else out = { status: 200, body: { id: 7, code: "C007" } };
    }
    return { ok: out.status < 400, status: out.status, json: async () => out.body };
  };
  const context = { document, fetch, FormData: FormDataStub, window: { AxomKartMoney: { parse: () => 0 } }, setTimeout: () => 0, clearTimeout() {}, console };
  vm.runInNewContext(MASTERS_SRC + "\n;this.__M=M;this.__open=openMasterEdit;this.__reset=resetMasterForm;this.__submit=masterSubmit;this.__render=renderMaster;", context);
  context.__M.tab = "customers";
  // fire an `input` event the way a browser would: listeners on the document, the form and the target all see it (works for delegated or direct handlers)
  const fire = (type, target) => {
    const event = { type, target, currentTarget: target, preventDefault() {}, stopPropagation() {} };
    for (const holder of [document, customerForm, target]) for (const fn of holder.listeners[type] || []) fn(event);
  };
  return { context, customerFields, customerForm, hint, notice, nodes, calls, fire };
}

const customerRow = (over) => Object.assign({ id: 7, code: "C007", name: "Ranjit", phone: "9000000001", gstin: G, address: "", created_at: null, notes: "" }, over);

// ---------- the hint (RED) ----------
test("the address hint shows when the customer being edited has a GSTIN and stays hidden when it has none", async () => {
  const withGstin = load({ row: customerRow({ gstin: G, address: "" }) });
  await withGstin.context.__open(7);
  assert.equal(withGstin.hint.hidden, false);
  assert.equal(withGstin.hint.textContent, HINT);
  const without = load({ row: customerRow({ gstin: "", address: "" }) });
  await without.context.__open(7);
  assert.equal(without.hint.hidden, true);
});

test("the address hint follows the GSTIN field as it is typed and cleared", () => {
  const { customerFields, hint, fire, context } = load();
  context.__M.editingId = null;
  customerFields.gstin.value = G;
  fire("input", customerFields.gstin);
  assert.equal(hint.hidden, false);
  assert.equal(hint.textContent, HINT);
  customerFields.gstin.value = "   ";          // whitespace is no GSTIN
  fire("input", customerFields.gstin);
  assert.equal(hint.hidden, true);
  customerFields.gstin.value = G;
  fire("input", customerFields.gstin);
  customerFields.gstin.value = "";
  fire("input", customerFields.gstin);
  assert.equal(hint.hidden, true);
});

test("resetting the customer form hides the address hint again", async () => {
  const { context, hint } = load({ row: customerRow() });
  await context.__open(7);
  assert.equal(hint.hidden, false);
  context.__reset();
  assert.equal(hint.hidden, true);
});

// ---------- never blocking (GUARD) ----------
test("the address field never gets a blocking required or a custom validity message", async () => {
  const { context, customerFields, fire } = load({ row: customerRow({ address: "" }), locks: { has_bills: true, locked_fields: ["gstin", "name"] } });
  await context.__open(7);
  customerFields.gstin.value = G;
  fire("input", customerFields.gstin);
  const address = customerFields.address;
  assert.notEqual(address.required, true);
  assert.equal(address.getAttribute("required"), null);
  for (const field of Object.values(customerFields)) assert.deepEqual(field.validity.filter(Boolean), [], "setCustomValidity must not set a message");
  assert.doesNotMatch(MASTERS_SRC, /setCustomValidity|\.required\s*=|setAttribute\(\s*["']required/);
  const form = INDEX_SRC.match(/<form id="customer-form"[\s\S]*?<\/form>/)[0];
  assert.doesNotMatch(form.match(/<input name="address"[^>]*>/)[0], /required/);
});

test("a phone-only save of a GSTIN customer with a blank address is sent to the server, not blocked in the browser", async () => {
  const { context, customerForm, calls, notice } = load();
  context.__M.editingId = 7;
  customerForm.__values = { code: "C007", name: "Ranjit", phone: "9222222222", gstin: G, address: "   ", created_at: "", notes: "" };
  await context.__submit({ preventDefault() {}, target: customerForm });
  const put = calls.filter(c => c.method === "PUT");
  assert.equal(put.length, 1);
  assert.equal(put[0].url, "/api/customers/7");
  assert.equal(put[0].body.phone, "9222222222");
  assert.equal(put[0].body.address, null);
  assert.equal(put[0].body.gstin, G);
  assert.match(notice.textContent, /Customer updated/);
});

test("a new GSTIN customer without an address is still sent and the server's 422 message is shown unchanged", async () => {
  const { context, customerForm, calls, notice } = load({ responder: c => (c.method === "POST" ? { status: 422, body: { detail: SERVER_422 } } : null) });
  context.__M.editingId = null;
  customerForm.__values = { code: "", name: "New Buyer", phone: "", gstin: G, address: "  ", created_at: "", notes: "" };
  await context.__submit({ preventDefault() {}, target: customerForm });
  assert.equal(calls.filter(c => c.method === "POST").length, 1);
  assert.equal(notice.textContent, SERVER_422);
  assert.doesNotMatch(notice.className, /success/);
});

// ---------- the list badge ----------
function listRows(context, rows, tab) {
  context.__M.tab = tab || "customers";
  context.__M.rows[context.__M.tab] = rows;
  context.__render();
}
function rowHtml(html, name) {
  const part = html.split("<tr>").find(p => p.includes(name));
  assert.ok(part, "row for " + name + " not rendered");
  return part;
}

test("the customers list shows an Address missing badge for a GSTIN customer whose address is blank (null, empty or whitespace)", () => {
  const { context, nodes } = load();
  listRows(context, [
    { id: 1, code: "C1", name: "Row-null", phone: "", gstin: G, address: null },
    { id: 2, code: "C2", name: "Row-empty", phone: "", gstin: G, address: "" },
    { id: 3, code: "C3", name: "Row-spaces", phone: "", gstin: ` ${G} `, address: "   " },
  ]);
  const html = nodes["#master-rows"].innerHTML;
  for (const name of ["Row-null", "Row-empty", "Row-spaces"]) assert.ok(rowHtml(html, name).includes(BADGE), name);
});

test("no Address missing badge for other customers, and none on the suppliers list", () => {
  const { context, nodes } = load();
  listRows(context, [
    { id: 1, code: "C1", name: "Row-has-address", phone: "", gstin: G, address: "  Fancy Bazar " },
    { id: 2, code: "C2", name: "Row-no-gstin", phone: "", gstin: null, address: null },
    { id: 3, code: "C3", name: "Row-blank-gstin", phone: "", gstin: "   ", address: "" },
  ]);
  assert.ok(!nodes["#master-rows"].innerHTML.includes(BADGE));
  listRows(context, [{ id: 4, code: "S1", name: "Supplier-gstin-no-address", phone: "", gstin: G, address: null }], "suppliers");
  assert.ok(!nodes["#master-rows"].innerHTML.includes(BADGE));
});

// ---------- the lock notice ----------
test("a billed GSTIN customer with a blank address gets a notice that does not say the address is locked", async () => {
  const { context, customerFields, notice } = load({ row: customerRow({ address: "" }), locks: { has_bills: true, locked_fields: ["gstin", "name"] } });
  await context.__open(7);
  for (const k of ["gstin", "name"]) assert.equal(customerFields[k].readOnly, true, k);
  for (const k of ["address", "phone", "notes", "code"]) assert.equal(customerFields[k].readOnly, false, k);
  assert.doesNotMatch(notice.textContent, /GSTIN, name and address are locked/);
  assert.doesNotMatch(notice.textContent, /address[^.]*\blocked/i);
  assert.equal(notice.textContent, NOTICE_BLANK_ADDRESS);
});

test("the notices for a fully locked customer and for a no-GSTIN customer keep their current wording", async () => {
  const full = load({ row: customerRow({ address: "Fancy Bazar" }), locks: { has_bills: true, locked_fields: ["gstin", "name", "address"] } });
  await full.context.__open(7);
  assert.equal(full.notice.textContent, NOTICE_ALL_LOCKED);
  const plain = load({ row: customerRow({ gstin: "", address: "" }), locks: { has_bills: true, locked_fields: ["gstin"] } });
  await plain.context.__open(7);
  assert.equal(plain.notice.textContent, NOTICE_GSTIN_ONLY);
});
