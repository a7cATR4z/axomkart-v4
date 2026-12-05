// Priority 1 / group 1: Data setup shows Deactivate and Reactivate only to an owner or manager. The server enforces the same
// rule (403); the screen just does not offer a button that would be refused. Written before the code: RED until masters.js checks the role.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
const MASTERS = fs.readFileSync(path.join(frontend, "masters.js"), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));

function load(role, rowsByUrl, refuseWith) {
  const nodes = {}, handlers = {}, calls = [];
  const element = () => ({ value: "", textContent: "", hidden: false, innerHTML: "", className: "", checked: false, dataset: {}, options: [],
    classList: { add() {}, remove() {}, toggle() {} }, addEventListener() {}, appendChild() {}, querySelector() { return null; }, closest() { return null; },
    scrollIntoView() {}, reset() {}, setAttribute() {}, removeAttribute() {},
    elements: new Proxy({}, { get: (t, k) => (t[k] = t[k] || { value: "", name: String(k), options: [], tagName: "INPUT", closest: () => null, addEventListener() {}, removeAttribute() {}, setAttribute() {} }) }) });
  const document = { querySelector: s => (nodes[s] = nodes[s] || element()), querySelectorAll: () => [], addEventListener(t, fn) { handlers[t] = fn; }, createElement: () => element() };
  const fetch = async (url, opt) => {
    const method = (opt && opt.method) || "GET";
    calls.push({ url, method });
    if (method === "POST" && refuseWith) return { ok: false, status: 403, json: async () => ({ detail: refuseWith }) };
    return { ok: true, status: 200, json: async () => (url in rowsByUrl ? rowsByUrl[url] : []) };
  };
  const window = { AxomKartMoney: { parse: () => 0 }, refreshAxomMasterData: async () => {}, axomUser: role ? { id: 9, role } : undefined };
  const context = { document, fetch, window, money: v => "Rs " + v, FormData: class {}, setTimeout: () => 0, clearTimeout() {}, console };
  vm.runInNewContext(MASTERS + "\n;this.__M=M;this.__load=loadMaster;", context);
  return { nodes, calls, M: context.__M, load: context.__load, handlers, rows: () => nodes["#master-rows"].innerHTML };
}
const LIVE = { id: 7, code: "C007", name: "Live", phone: "1", active: 1 };
const DEAD = { id: 8, code: "C008", name: "Dead", phone: "2", active: 0 };

for (const role of ["owner", "manager"]) {
  test(`${role}: active rows offer Edit and Deactivate; inactive rows offer Reactivate`, async () => {
    const ui = load(role, { "/api/customers?active=1": [LIVE], "/api/customers?active=0": [DEAD] });
    ui.M.tab = "customers";
    await ui.load();
    assert.match(ui.rows(), /data-deactivate="7"/);
    assert.match(ui.rows(), /data-master-edit="7"/);
    ui.M.showInactive = true;
    await ui.load();
    assert.match(ui.rows(), /data-reactivate="8"/);
  });
}

for (const role of ["cashier", "viewer", undefined]) {
  test(`${role || "unknown role"}: no Deactivate and no Reactivate button is offered`, async () => {
    const ui = load(role, { "/api/customers?active=1": [LIVE], "/api/customers?active=0": [DEAD] });
    ui.M.tab = "customers";
    await ui.load();
    assert.doesNotMatch(ui.rows(), /data-deactivate/);
    ui.M.showInactive = true;
    await ui.load();
    assert.doesNotMatch(ui.rows(), /data-reactivate/);
    assert.match(ui.rows(), /Dead/);                                       // the row itself is still listed
  });
}

test("a cashier still sees Edit on active rows (editing masters is not changed by this slice)", async () => {
  const ui = load("cashier", { "/api/items?active=1": [{ id: 7, sku: "A", name: "A", unit: "Pc", sell_price: 1, active: 1 }] });
  ui.M.tab = "products";
  await ui.load();
  assert.match(ui.rows(), /data-master-edit="7"/);
  assert.doesNotMatch(ui.rows(), /data-deactivate/);
});

test("when the server refuses a deactivate with 403 the screen shows the server's message and changes nothing", async () => {
  const message = "Only the owner or a manager can deactivate or reactivate records.";
  const ui = load("manager", { "/api/customers?active=1": [LIVE] }, message);   // e.g. the role changed after this page loaded
  ui.M.tab = "customers";
  await ui.load();
  ui.calls.length = 0;
  await ui.handlers.click({ target: { closest: sel => (sel === "[data-deactivate]" ? { dataset: { deactivate: "7" } } : null) } });
  await tick(); await tick();
  assert.deepEqual(ui.calls, [{ url: "/api/customers/7/deactivate", method: "POST" }]);     // no reload after a refusal
  assert.equal(ui.nodes["#master-notice"].textContent, message);
  assert.equal(ui.nodes["#master-notice"].className.includes("success"), false);
});

test("index.html loads a new masters.js token", () => {
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  assert.match(html, /masters\.js\?v=p1g1-approvals-20261206/);
});
