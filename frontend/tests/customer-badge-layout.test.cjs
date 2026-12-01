// G2 follow-up: the "Address missing" badge overlapped the customer name in the customers list (owner screenshot, 2 Dec 2026).
// Cause: .pill is an inline span, so its vertical padding spills onto the line above. Pinned fix: the badge sits on its own line
// after the name block, carries class "row-flag", and app.css gives that class inline-block and a top margin.
// Both changed assets need new cache tokens, otherwise a browser keeps the old script or stylesheet.
// RED until the change exists. The badge text and the rows that get it are pinned by customer-address-ui.test.cjs (unchanged).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const read = f => fs.readFileSync(path.join(__dirname, "..", f), "utf8");
const MASTERS = read("masters.js"), CSS = read("app.css"), INDEX = read("index.html");

function renderCustomerRows(rows) {
  const element = () => ({ value: "", textContent: "", hidden: false, innerHTML: "", dataset: {}, classList: { add() {}, remove() {}, toggle() {} }, addEventListener() {}, querySelector() { return null; }, appendChild() {},
    elements: new Proxy({}, { get: (t, k) => (t[k] = t[k] || { value: "", name: String(k), required: false, readOnly: false, removeAttribute() {}, setAttribute() {}, addEventListener() {} }) }) });
  const nodes = { "#master-rows": element(), "#master-search": element() };
  const document = { querySelector: s => (nodes[s] = nodes[s] || element()), querySelectorAll: () => [], addEventListener() {}, createElement: () => element() };
  const context = { document, fetch: async () => ({ ok: true, json: async () => [] }), FormData: class {}, window: {}, setTimeout: () => 0, console };
  vm.runInNewContext(MASTERS + "\n;this.__M=M;this.__render=renderMaster;", context);
  context.__M.tab = "customers";
  context.__M.rows.customers = rows;
  context.__render();
  return nodes["#master-rows"].innerHTML;
}

test("the Address missing badge is its own element after the name block, marked row-flag", () => {
  const html = renderCustomerRows([{ id: 2, code: "LEG-1", name: "Legacy Test", phone: "", gstin: "18AAAAA0000A1Z5", address: null }]);
  assert.match(html, /<div class="mini">Legacy Test<\/div><span class="pill row-flag">Address missing<\/span><\/td>/);
});

test("app.css gives row-flag inline-block and a top margin so it cannot overlap the name", () => {
  const rule = CSS.match(/\.master-table \.row-flag\s*\{([^}]*)\}/);
  assert.ok(rule, "no .master-table .row-flag rule in app.css");
  assert.match(rule[1], /display\s*:\s*inline-block/);
  const margin = rule[1].match(/margin-top\s*:\s*(\d+)px/);
  assert.ok(margin && Number(margin[1]) >= 4, "needs margin-top of at least 4px");
});

test("app.css and masters.js have new cache tokens in index.html", () => {
  const token = file => (INDEX.match(new RegExp(file.replace(".", "\\.") + "\\?v=([A-Za-z0-9-]+)")) || [])[1];
  assert.ok(token("app.css"), "app.css token missing");
  assert.ok(token("masters.js"), "masters.js token missing");
  assert.notEqual(token("app.css"), "gst-20261126");
  assert.notEqual(token("masters.js"), "customer-address-g2-20261202");
});
