// Other tender reference: warning label, reference capture/payload, sale signature, and bill-detail display.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
const read = (name) => fs.readFileSync(path.join(frontend, name), "utf8");
const OTHER_LABEL = "Other — confirm funds received first.";

function makeNode() {
  const node = {
    id: "", value: "", textContent: "", innerHTML: "", hidden: false, className: "", disabled: false,
    dataset: {}, listeners: {}, classList: { toggle() {}, add() {}, remove() {} },
    addEventListener(type, fn) { (node.listeners[type] ||= []).push(fn); },
    setAttribute() {}, removeAttribute() {}, querySelector: () => null, querySelectorAll: () => [],
    closest: () => null, focus() {}, scrollIntoView() {},
  };
  return node;
}
const ESC = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function appHarness() {
  const nodes = new Map(), listeners = {};
  const node = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, makeNode());
    return nodes.get(selector);
  };
  const document = {
    querySelector: node,
    querySelectorAll: () => [],
    addEventListener: (type, fn) => { listeners[type] = fn; },
  };
  const window = {
    AxomKartMoney: {
      parse: (value) => {
        const text = String(value == null ? "" : value).trim();
        if (!text) return null;
        const amount = Number(text);
        return Number.isFinite(amount) ? Math.round(amount * 100) : null;
      },
    },
    AxomBarcodeScan: { createEnterHandler: () => () => {} },
    axomAuthReady: { then() {} },
    crypto: { randomUUID: () => "sale-key-1" },
    confirm: () => true, open() {}, AudioContext: null, webkitAudioContext: null,
  };
  const context = { window, document, console, setTimeout: () => 0, clearTimeout() {}, Intl, fetch: () => { throw new Error("no network in UI test"); } };
  vm.createContext(context);
  vm.runInContext(read("sale-checkout.js") + "\n" + read("app.js"), context);
  return { nodes, node, listeners, run: (code) => vm.runInContext(code, context) };
}

function billsHarness(bill) {
  const nodes = new Map(), listeners = {}, notices = [];
  const node = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, makeNode());
    return nodes.get(selector);
  };
  const document = {
    querySelector: node,
    querySelectorAll: () => [],
    addEventListener: (type, fn) => { listeners[type] = fn; },
  };
  const window = {
    axomUser: { id: 1, role: "owner", name: "Owner" },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    confirm: () => true, open() {},
  };
  const api = async (url) => {
    if (url === "/api/bills/" + bill.id) return bill;
    if (url === "/api/returns?bill_id=" + bill.id) return [];
    throw new Error("Unexpected API call " + url);
  };
  const context = {
    window, document, api, esc: ESC, notice: (message) => notices.push(message),
    S: { receiptCustomers: [], users: [] },
    money: (paise) => "₹" + (Number(paise || 0) / 100).toFixed(2),
    qtext: (milli) => String(milli), parseQty: (value) => Math.round(Number(value) * 1000),
    FormData: class {}, URLSearchParams, Intl, console, setTimeout: () => 0, clearTimeout() {},
  };
  vm.runInNewContext(read("bills.js"), context);
  return {
    nodes, notices,
    async open() {
      const open = { dataset: { billOpen: String(bill.id) } };
      listeners.click({ target: { dataset: {}, matches: () => false, closest: (selector) => (selector === "[data-bill-open]" ? open : null) } });
      await new Promise((resolve) => setTimeout(resolve, 10));
      assert.deepEqual(notices, []);
      return node("#bill-detail").innerHTML;
    },
  };
}

const baseBill = (payments) => ({
  id: 5, invoice_no: "INV-5", bill_at: "2026-12-01 10:00:00", customer_id: null, status: "posted", voided: false,
  net_total: 27000, credit_due: 0,
  lines: [{ id: 1, product: "Tea Gold", hsn: "0902", qty_milli: 1000, unit: "Pack", line_total: 22000,
            returned_qty_milli: 0, returnable_qty_milli: 1000, igst: 0 }],
  payments,
});

test("POS labels Other with the funds-received warning and renders a reference field only for Other", () => {
  const app = appHarness();
  app.run(`
    S.tenders = [
      { mode: "other", amountText: "220", tenderedText: "", refText: 'UTR-<&>"1', automatic: false },
      { mode: "cash", amountText: "50", tenderedText: "", refText: "not shown", automatic: false }
    ];
    renderTenderRows();
  `);
  const html = app.node("#tender-rows").innerHTML;
  assert.equal((html.match(/Other — confirm funds received first\./g) || []).length, 2);
  assert.ok(html.includes('<option value="other" selected>Other — confirm funds received first.</option>'));
  assert.ok(html.includes('<option value="cash" selected>Cash</option>'));
  assert.ok(html.includes('data-tender-ref="0"'));
  assert.ok(!html.includes('data-tender-ref="1"'), "reference input is only rendered for the Other row");
  assert.ok(html.includes('maxlength="100"'));
  assert.ok(html.includes('value="UTR-&lt;&amp;&gt;&quot;1"'));
  assert.ok(!html.includes("not shown"), "non-Other rows never render a reference input");
});

test("Other tender payload trims the reference and only sends ref for Other", () => {
  const app = appHarness();
  const result = JSON.parse(app.run(`
    S.tenders = [
      { mode: "other", amountText: "220", tenderedText: "", refText: "  UTR-123  ", automatic: false },
      { mode: "cash", amountText: "50", tenderedText: "60", refText: "STRAY", automatic: false }
    ];
    const rows = tenderRowsFor({ net_total: 27000 });
    JSON.stringify({ rows, preview: previewModes(), body: paymentBody(rows) });
  `));
  assert.deepEqual(result.rows, [
    { mode: "other", amount: 22000, tendered: null, ref: "UTR-123" },
    { mode: "cash", amount: 5000, tendered: 6000 },
  ]);
  assert.deepEqual(result.preview, [{ mode: "other", amount: 1 }, { mode: "cash", amount: 1 }]);
  assert.deepEqual(result.body, [
    { mode: "other", amount: 22000, ref: "UTR-123" },
    { mode: "cash", amount: 5000, tendered: 6000 },
  ]);
});

test("sale signature tracks the reference text and draft reset clears it", () => {
  const app = appHarness();
  const result = JSON.parse(app.run(`
    S.cart.clear();
    S.tenders = [{ mode: "other", amountText: "220", tenderedText: "", refText: "UTR-1", automatic: false }];
    const before = saleInputSignature();
    const same = saleInputSignature();
    S.tenders[0].refText = "UTR-2";
    const changed = saleInputSignature();
    resetSaleDraft();
    JSON.stringify({ before, same, changed, afterReset: S.tenders });
  `));
  assert.equal(result.before, result.same);
  assert.notEqual(result.before, result.changed);
  assert.ok(result.before.includes('"refText":"UTR-1"'));
  assert.ok(result.changed.includes('"refText":"UTR-2"'));
  assert.deepEqual(result.afterReset, [{ mode: "cash", amountText: "", tenderedText: "", refText: "", automatic: true }]);
});

test("typing a reference updates the row and clears stale review; changing method clears the reference", () => {
  const app = appHarness();
  app.run(`S.tenders = [{ mode: "other", amountText: "220", tenderedText: "", refText: "", automatic: false }]; S.reviewedPreview = { net_total: 22000 };`);
  app.listeners.input({ target: { dataset: { tenderRef: "0" }, value: "  UTR-9  ", matches: () => false } });
  assert.equal(app.run("S.tenders[0].refText"), "  UTR-9  ");
  assert.equal(app.run("S.reviewedPreview"), null);
  app.listeners.change({ target: { dataset: { tenderMode: "0" }, value: "cash", matches: (selector) => selector === "[data-tender-mode]" } });
  assert.deepEqual(JSON.parse(app.run("JSON.stringify(S.tenders[0])")), {
    mode: "cash", amountText: "", tenderedText: "", refText: "", automatic: true,
  });
});

test("adding, removing and customer changes keep tender rows initialized with refText", () => {
  const app = appHarness();
  app.run(`S.tenders = [
    { mode: "cash", amountText: "100", tenderedText: "", refText: "", automatic: false },
    { mode: "upi", amountText: "100", tenderedText: "", refText: "", automatic: false },
    { mode: "card", amountText: "100", tenderedText: "", refText: "", automatic: false }
  ];`);
  app.listeners.click({ target: { id: "add-tender-row", dataset: {}, matches: () => false, closest: () => null } });
  assert.deepEqual(JSON.parse(app.run("JSON.stringify(S.tenders[3])")), {
    mode: "other", amountText: "", tenderedText: "", refText: "", automatic: false,
  });
  app.listeners.click({ target: { dataset: { tenderRemove: "3" }, matches: (selector) => selector === "[data-tender-remove]", closest: () => null } });
  assert.equal(app.run("S.tenders.length"), 3);

  app.run(`S.tenders = [{ mode: "credit", amountText: "", tenderedText: "", refText: "", automatic: true }];`);
  app.node("#sale-customer").listeners.change[0]();
  assert.deepEqual(JSON.parse(app.run("JSON.stringify(S.tenders)")), [
    { mode: "cash", amountText: "", tenderedText: "", refText: "", automatic: true },
  ]);

  app.run(`S.tenders = [{ mode: "other", amountText: "220", tenderedText: "", refText: "UTR-1", automatic: false }];`);
  app.listeners.click({ target: { dataset: { tenderRemove: "0" }, matches: (selector) => selector === "[data-tender-remove]", closest: () => null } });
  assert.deepEqual(JSON.parse(app.run("JSON.stringify(S.tenders)")), [
    { mode: "cash", amountText: "", tenderedText: "", refText: "", automatic: true },
  ]);
});

test("bill detail shows the saved Other reference trimmed and escaped, and omits non-Other references", async () => {
  const html = await billsHarness(baseBill([
    { id: 1, mode: "other", amount: 22000, ref: '  UTR-<&>"42  ', tendered: null, change: null },
    { id: 2, mode: "upi", amount: 5000, ref: "UPI-SECRET", tendered: null, change: null },
  ])).open();
  assert.ok(html.includes('<small>Reference UTR-&lt;&amp;&gt;&quot;42</small>'));
  assert.ok(!html.includes('UTR-<&>"42'));
  assert.ok(html.includes('<div><span>upi</span><b>₹50.00</b></div>'));
  assert.ok(!html.includes("UPI-SECRET"));
  assert.equal((html.match(/<small>Reference/g) || []).length, 1);
});

test("bill detail shows the exact fallback for legacy Other payments with a missing or blank reference", async () => {
  for (const payment of [
    { id: 1, mode: "other", amount: 22000, ref: null },
    { id: 1, mode: "other", amount: 22000, ref: "   " },
    { id: 1, mode: "other", amount: 22000 },
  ]) {
    const html = await billsHarness(baseBill([payment])).open();
    assert.ok(html.includes('<div><span>other</span><b>₹220.00</b><small>Reference not recorded.</small></div>'), JSON.stringify(payment));
    assert.ok(!html.includes("Reference   "));
  }
  const legacySaved = await billsHarness(baseBill([{ id: 1, mode: "other", amount: 22000, ref: "  LEGACY-9  " }])).open();
  assert.ok(legacySaved.includes('<small>Reference LEGACY-9</small>'));
});

test("changed checkout and bill-history scripts carry the new cache token and helper order", () => {
  const html = read("index.html");
  const tag = (name) => html.match(new RegExp('(?:src|href)="/' + name.replace(".", "\\.") + '\\?v=([^"]+)"'));
  assert.equal(tag("app.js")[1], "other-reference-20261217");
  assert.equal(tag("sale-checkout.js")[1], "other-reference-20261217");
  assert.equal(tag("bills.js")[1], "other-reference-20261217");
  assert.ok(html.indexOf("/sale-checkout.js?v=") < html.indexOf("/app.js?v="));
});
