// Master-record reactivation UI (Data setup: products, customers, suppliers). RED until the change exists.
// Pinned design: a "Show inactive" checkbox (#master-show-inactive) switches the list between GET <root>?active=1 (today's
// behaviour, unchanged) and GET <root>?active=0. Inactive rows offer one button, data-reactivate, that POSTs <root>/<id>/reactivate,
// reloads the list, refreshes the sales-side master data, and shows the server's message if the server refuses.
// Inactive rows offer no Edit or Deactivate button. The base-item dropdown for packs must still list ACTIVE items only.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const read = f => fs.readFileSync(path.join(__dirname, "..", f), "utf8");
const MASTERS = read("masters.js"), INDEX = read("index.html");
const tick = () => new Promise(resolve => setImmediate(resolve));

function element() {
  return { value: "", textContent: "", hidden: false, innerHTML: "", className: "", checked: false, dataset: {}, options: [],
    classList: { add() {}, remove() {}, toggle() {} }, addEventListener() {}, appendChild() {}, querySelector() { return null; }, closest() { return null; },
    scrollIntoView() {}, reset() {}, setAttribute() {}, removeAttribute() {},
    elements: new Proxy({}, { get: (t, k) => (t[k] = t[k] || { value: "", name: String(k), required: false, readOnly: false, disabled: false, checked: false, options: [], tagName: "INPUT", closest: () => null, addEventListener() {}, removeAttribute() {}, setAttribute() {} }) }) };
}

// data: { "/api/customers?active=0": [...], ... }. Anything not listed answers [].  fail: { "/api/items/5/reactivate": {status, detail} }
function load({ data = {}, fail = {} } = {}) {
  const nodes = {};
  const handlers = {};
  const document = {
    querySelector: s => (nodes[s] = nodes[s] || element()),
    querySelectorAll: () => [],
    addEventListener(type, fn) { handlers[type] = fn; },
    createElement: () => element(),
  };
  const calls = [];
  const fetch = async (url, opt) => {
    const method = (opt && opt.method) || "GET";
    calls.push({ url, method });
    const failure = fail[url];
    if (failure) return { ok: false, status: failure.status, json: async () => ({ detail: failure.detail }) };
    return { ok: true, status: 200, json: async () => (url in data ? data[url] : []) };
  };
  let refreshed = 0;
  const window = { AxomKartMoney: { parse: () => 0 }, refreshAxomMasterData: async () => { refreshed++; }, axomUser: { id: 1, role: "owner" } };   // P1G1: only owner or manager is offered Deactivate/Reactivate
  const context = { document, fetch, window, money: v => "Rs " + v, FormData: class {}, setTimeout: () => 0, clearTimeout() {}, console };
  vm.runInNewContext(MASTERS + "\n;this.__M=M;this.__load=loadMaster;this.__render=renderMaster;", context);
  const click = async dataset => {                                // a click on an element carrying one data-* attribute
    const [name, value] = Object.entries(dataset)[0];
    const hit = { dataset: { [name]: value } };
    await handlers.click({ target: { closest: sel => (sel === `[data-${name.replace(/[A-Z]/g, c => "-" + c.toLowerCase())}]` ? hit : null) } });
  };
  const toggle = async checked => { handlers.change({ target: { id: "master-show-inactive", checked } }); await tick(); await tick(); };
  return { context, nodes, calls, click, toggle, refreshed: () => refreshed, M: context.__M, load: context.__load, rows: () => nodes["#master-rows"].innerHTML };
}

const get = (calls, url) => calls.filter(c => c.method === "GET" && c.url === url).length;
const CUSTOMER = { id: 5, code: "C005", name: "Old Customer", phone: "999", gstin: null, address: null, active: 0 };

test("default view is unchanged: active=1 list with Edit and Deactivate, no Reactivate", async () => {
  const ui = load({ data: { "/api/customers?active=1": [{ ...CUSTOMER, active: 1 }] } });
  ui.M.tab = "customers";
  await ui.load();
  assert.equal(get(ui.calls, "/api/customers?active=1"), 1);
  assert.equal(get(ui.calls, "/api/customers?active=0"), 0);
  assert.match(ui.rows(), /data-deactivate="5"/);
  assert.match(ui.rows(), /data-master-edit="5"/);
  assert.doesNotMatch(ui.rows(), /data-reactivate/);
  assert.match(ui.nodes["#master-subtitle"].textContent, /^Active customers/);
});

for (const [tab, root, row] of [
  ["customers", "/api/customers", CUSTOMER],
  ["suppliers", "/api/suppliers", { id: 5, code: "S005", name: "Old Supplier", phone: "1", active: 0 }],
  ["products", "/api/items", { id: 5, sku: "OLD-SKU", name: "Old Product", unit: "Bag", sell_price: 100, active: 0 }],
]) {
  test(`${tab}: Show inactive lists active=0 rows with only a Reactivate button`, async () => {
    const ui = load({ data: { [`${root}?active=0`]: [row] } });
    ui.M.tab = tab;
    await ui.toggle(true);
    assert.equal(get(ui.calls, `${root}?active=0`), 1);
    assert.equal(get(ui.calls, `${root}?active=1`), 0);
    assert.match(ui.rows(), /data-reactivate="5"/);
    assert.match(ui.rows(), />Reactivate</);
    assert.doesNotMatch(ui.rows(), /data-deactivate/);
    assert.doesNotMatch(ui.rows(), /data-master-edit/);
    assert.match(ui.nodes["#master-subtitle"].textContent, /^Inactive /);
    assert.equal(ui.nodes["#master-count"].textContent, "1 records");
  });
}

test("an empty inactive list says so", async () => {
  const ui = load();
  ui.M.tab = "suppliers";
  await ui.toggle(true);
  assert.match(ui.rows(), /No matching inactive records\./);
});

test("switching Show inactive off goes back to the active list", async () => {
  const ui = load({ data: { "/api/customers?active=1": [{ ...CUSTOMER, active: 1 }], "/api/customers?active=0": [CUSTOMER] } });
  ui.M.tab = "customers";
  await ui.toggle(true);
  await ui.toggle(false);
  assert.equal(get(ui.calls, "/api/customers?active=1"), 1);
  assert.match(ui.rows(), /data-deactivate="5"/);
  assert.doesNotMatch(ui.rows(), /data-reactivate/);
});

test("clicking Reactivate POSTs the reactivate route, reloads the inactive list, refreshes sales data and reports success", async () => {
  const ui = load({ data: { "/api/customers?active=0": [CUSTOMER] } });
  ui.M.tab = "customers";
  await ui.toggle(true);
  ui.calls.length = 0;
  await ui.click({ reactivate: "5" });
  assert.deepEqual(ui.calls[0], { url: "/api/customers/5/reactivate", method: "POST" });
  assert.equal(get(ui.calls, "/api/customers?active=0"), 1, "list reloaded from the inactive view");
  assert.equal(ui.refreshed(), 1);
  const notice = ui.nodes["#master-notice"];
  assert.match(notice.textContent, /reactivated/i);
  assert.match(notice.className, /success/);
  assert.equal(ui.calls.filter(c => c.method !== "GET").length, 1, "exactly one write");
});

test("products use /api/items for the reactivate route", async () => {
  const ui = load({ data: { "/api/items?active=0": [{ id: 5, sku: "X", name: "X", unit: "Pc", sell_price: 1, active: 0 }] } });
  ui.M.tab = "products";
  await ui.toggle(true);
  ui.calls.length = 0;
  await ui.click({ reactivate: "5" });
  assert.deepEqual(ui.calls[0], { url: "/api/items/5/reactivate", method: "POST" });
});

test("a refusal shows the server's message, is not reported as success, and does not refresh sales data", async () => {
  const detail = "Reactivate the base item OLD-BASE first; a pack cannot be active while its base is inactive.";
  const ui = load({ data: { "/api/items?active=0": [{ id: 5, sku: "PACK", name: "Pack", unit: "Pc", sell_price: 1, active: 0 }] },
                    fail: { "/api/items/5/reactivate": { status: 409, detail } } });
  ui.M.tab = "products";
  await ui.toggle(true);
  await ui.click({ reactivate: "5" });
  const notice = ui.nodes["#master-notice"];
  assert.equal(notice.textContent, detail);
  assert.doesNotMatch(notice.className, /success/);
  assert.equal(ui.refreshed(), 0);
});

test("the pack base-item dropdown still lists ACTIVE items only while the inactive view is open", async () => {
  const all = [{ id: 1, sku: "ACT", name: "Active base", active: 1, base_item_id: null }, { id: 2, sku: "OLD", name: "Old base", active: 0, base_item_id: null }];
  const ui = load({ data: { "/api/items?active=0": [all[1]], "/api/items": all } });
  ui.M.tab = "products";
  await ui.toggle(true);
  assert.deepEqual(ui.M.items.map(x => x.id), [1]);
  assert.deepEqual(ui.M.allItems.map(x => x.id), [1, 2]);                   // SKU suggestions still see every SKU
  assert.match(ui.nodes["#base-item"].innerHTML, /ACT/);
  assert.doesNotMatch(ui.nodes["#base-item"].innerHTML, /OLD/);
});

test("index.html has the Show inactive checkbox inside Data setup and a new masters.js cache token", () => {
  assert.match(INDEX, /<input[^>]*type="checkbox"[^>]*id="master-show-inactive"|<input[^>]*id="master-show-inactive"[^>]*type="checkbox"/);
  const setup = INDEX.slice(INDEX.indexOf('id="setup-view"'), INDEX.indexOf('id="expenses-view"'));
  assert.ok(setup.includes('id="master-show-inactive"'), "checkbox must be inside #setup-view");
  const token = (INDEX.match(/masters\.js\?v=([A-Za-z0-9-]+)/) || [])[1];
  assert.ok(token, "masters.js token missing");
  assert.notEqual(token, "customer-badge-20261202");
});

test("existing deactivate flow still posts to the deactivate route", async () => {
  const ui = load({ data: { "/api/suppliers?active=1": [{ id: 9, code: "S009", name: "Live", phone: "", active: 1 }] } });
  ui.M.tab = "suppliers";
  await ui.load();
  ui.calls.length = 0;
  await ui.click({ deactivate: "9" });
  assert.deepEqual(ui.calls[0], { url: "/api/suppliers/9/deactivate", method: "POST" });
});
