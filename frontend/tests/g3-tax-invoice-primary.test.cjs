// G3: the A5 tax invoice is the first/primary print action after a sale and in bill history.
// Written before the code. Source-level checks in the same style as invoice-a5-ui.test.cjs.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const frontend = path.join(__dirname, "..");
const read = (name) => fs.readFileSync(path.join(frontend, name), "utf8");
const html = read("index.html");
const css = read("app.css");
const bills = read("bills.js");
const PRINT_TOKEN = "a5-invoice-orientation-20261203";

function panel() {
  const start = html.indexOf('id="print-last-sale"');
  assert.ok(start > 0, "#print-last-sale exists");
  const open = html.lastIndexOf("<div", start);
  const end = html.indexOf('<div class="heading">', start);
  return html.slice(open, end);
}

const buttonsIn = (fragment) =>
  [...fragment.matchAll(/<button\b([^>]*)>([^<]*)<\/button>/g)].map((m) => ({ attrs: m[1], label: m[2].trim() }));

function detailActions() {
  const detail = bills.slice(bills.indexOf("bill-detail-actions"));
  return buttonsIn(detail.slice(0, detail.indexOf('<div class="table-wrap">'))).filter((b) => /data-bill-print=/.test(b.attrs));
}

test("POS: landscape and portrait tax invoice actions come before receipts after a sale", () => {
  const found = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs));
  assert.deepEqual(
    found.map((b) => b.attrs.match(/data-print-format="([^"]+)"/)[1]),
    ["invoice_a5", "invoice_a5_portrait", "80mm", "a5"],
  );
  assert.equal(panel().includes('<summary class="print-primary">Print A5 tax invoice</summary>'), true);
  assert.deepEqual(found.slice(0, 2).map((b) => b.label), ["Landscape", "Portrait"]);
  assert.equal(found[2].label, "Print 80 mm slip");
  assert.equal(found[3].label, "Print A5 receipt");
});

test("POS: the tax invoice button is visibly the primary action and the receipts are not", () => {
  const found = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs));
  assert.match(panel(), /<summary class="print-primary">Print A5 tax invoice<\/summary>/);
  assert.equal(found.some((b) => /print-primary/.test(b.attrs)), false);
  assert.match(css, /\.print-last-sale .invoice-print-menu>summary\.print-primary/);
});

test("bill history puts orientation and copy choices under the A5 tax invoice menu", () => {
  const labels = detailActions().map((b) => b.label);
  assert.deepEqual(labels, ["Original", "Duplicate", "Original", "Duplicate", "Print 80 mm", "Print A5 receipt"]);
  assert.match(bills, /<summary class="secondary">Print A5 tax invoice<\/summary>/);
});

test("bill history detail: URLs and copy attributes are unchanged by the reorder", () => {
  const by = Object.fromEntries(detailActions().map((b) => [b.label, b.attrs]));
  const attrs = detailActions().map((b) => b.attrs);
  assert.match(attrs[0], /data-format="invoice_a5"[^>]*data-copy="original"/);
  assert.match(attrs[1], /data-format="invoice_a5"[^>]*data-copy="duplicate"/);
  assert.match(attrs[2], /data-format="invoice_a5_portrait"[^>]*data-copy="original"/);
  assert.match(attrs[3], /data-format="invoice_a5_portrait"[^>]*data-copy="duplicate"/);
  assert.match(by["Print 80 mm"], /data-format="80mm"/);
  assert.match(by["Print A5 receipt"], /data-format="a5"/);
  assert.equal(/data-copy=/.test(by["Print A5 receipt"]), false);
  assert.equal(/data-copy=/.test(by["Print 80 mm"]), false);
});

test("POS and bill history use the same tax-invoice-first order", () => {
  const pos = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs))
    .map((b) => b.attrs.match(/data-print-format="([^"]+)"/)[1]);
  const hist = detailActions().map((b) => b.attrs.match(/data-format="([^"]+)"/)[1]);
  assert.deepEqual(pos, ["invoice_a5", "invoice_a5_portrait", "80mm", "a5"]);
  assert.deepEqual(hist, ["invoice_a5", "invoice_a5", "invoice_a5_portrait", "invoice_a5_portrait", "80mm", "a5"]);
});

test("invoice CSS keeps its orientation token and changed scripts have fresh tokens", () => {
  const tag = (name) => html.match(new RegExp('(?:src|href)="/' + name.replace(".", "\\.") + '\\?v=([^"]+)"'))[1];
  assert.equal(tag("bills.js"), "sales-return-retry-refusal-20261205");
  assert.equal(tag("app.css"), PRINT_TOKEN);
  assert.equal(tag("app.js"), "return-idempotent-replay-20261205");
  assert.equal(tag("sale-checkout.js"), "a5-tax-invoice-20261129");
});
