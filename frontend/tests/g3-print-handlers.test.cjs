// G3 A5 invoice print handlers: runs the REAL click-handler code from app.js (POS panel) and bills.js (bill history)
// and checks the URL passed to window.open. Original/Duplicate is bill-wide across landscape and portrait.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const read = (name) => fs.readFileSync(path.join(__dirname, "..", name), "utf8");
const app = read("app.js");
const bills = read("bills.js");

function posHarness() {
  const line = app.split("\n").find((l) => l.startsWith('document.addEventListener("click",e=>{const n=e.target.closest("[data-view]")'));
  assert.ok(line, "POS click handler line found in app.js");
  let listener;
  const panel = { dataset: { billId: "7", invoiceOpened: "" } };
  const opened = [];
  const context = {
    document: { addEventListener: (type, fn) => { if (type === "click") listener = fn; } },
    window: { open: (...args) => opened.push(args) },
    $: (selector) => { assert.equal(selector, "#print-last-sale"); return panel; },
  };
  vm.runInNewContext(line, context);
  assert.equal(typeof listener, "function");
  const click = (format, copy) => {
    const menu = { open: true };
    const button = { dataset: copy ? { printFormat: format, printCopy: copy } : { printFormat: format }, closest: (s) => (s === "details" ? menu : null) };
    const target = { id: "", closest: (s) => (s === "[data-print-format]" ? button : null), matches: () => false };
    listener({ target });
    return { url: opened[opened.length - 1][0], flags: opened[opened.length - 1].slice(1), menuOpen: menu.open };
  };
  return { click, panel, opened };
}

const P = (fmt, copy) => `/api/bills/7/print?format=${fmt}` + (copy ? `&copy=${copy}` : "");

test("POS: each tax invoice button opens the copy it is labelled with, in both orientations", () => {
  const h = posHarness();
  for (const fmt of ["invoice_a5", "invoice_a5_portrait"]) {
    assert.equal(h.click(fmt, "original").url, P(fmt, "original"));
    assert.equal(h.click(fmt, "duplicate").url, P(fmt, "duplicate"));
  }
});

test("POS: Original can be printed again after a jam or cancel; no automatic switch to Duplicate", () => {
  const h = posHarness();
  assert.equal(h.click("invoice_a5", "original").url, P("invoice_a5", "original"));
  assert.equal(h.click("invoice_a5", "original").url, P("invoice_a5", "original"));
  assert.equal(h.click("invoice_a5_portrait", "original").url, P("invoice_a5_portrait", "original"));
});

test("POS: receipts never carry a copy flag and never use up the Original", () => {
  const h = posHarness();
  assert.equal(h.click("80mm").url, P("80mm"));
  assert.equal(h.click("a5").url, P("a5"));
  assert.equal(h.click("invoice_a5_portrait").url, P("invoice_a5_portrait", "original"));
});

test("POS: a new sale starts with a fresh Original; popup opens safely and the menu closes", () => {
  const h = posHarness();
  h.click("invoice_a5");
  h.panel.dataset.billId = "8"; h.panel.dataset.invoiceOpened = "";
  const r = h.click("invoice_a5_portrait");
  assert.equal(r.url, "/api/bills/8/print?format=invoice_a5_portrait&copy=original");
  assert.deepEqual(r.flags, ["_blank", "noopener"]);
  assert.equal(r.menuOpen, false);
});

test("bill history: the real handler builds portrait and landscape Original/Duplicate URLs", () => {
  const all = bills.split("\n");
  const at = all.findIndex((l) => l.includes('closest("[data-bill-print]")'));
  assert.ok(at >= 0, "bill-history print handler found in bills.js");
  const line = all[at] + "\n" + all[at + 1];            // the lookup line and the `if (print) {...}` line
  const opened = [];
  const run = vm.runInNewContext(`(function(event, window){ ${line.trim()} })`, {
    encodeURIComponent, Number,
  });
  const attrs = (html) => Object.fromEntries([...html.matchAll(/(data-[a-z-]+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));
  const menu = bills.slice(bills.indexOf("bill-detail-actions"));
  const buttons = [...menu.slice(0, menu.indexOf('<div class="table-wrap">')).matchAll(/<button\b([^>]*data-bill-print=[^>]*)>/g)]
    .map((m) => attrs(m[1]));
  assert.equal(buttons.length, 6);
  const out = [];
  for (const a of buttons) {
    const button = { dataset: { billPrint: "7", format: a["data-format"], copy: a["data-copy"] }, closest: () => ({ open: true }) };
    run({ target: { closest: (s) => (s === "[data-bill-print]" ? button : null) } }, { open: (...x) => opened.push(x) });
    out.push(opened[opened.length - 1][0]);
  }
  assert.deepEqual(out, [
    P("invoice_a5", "original"), P("invoice_a5", "duplicate"),
    P("invoice_a5_portrait", "original"), P("invoice_a5_portrait", "duplicate"),
    P("80mm"), P("a5"),
  ]);
});
