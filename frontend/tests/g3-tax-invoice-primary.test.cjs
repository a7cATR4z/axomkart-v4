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
const G3_TOKEN = "g3-tax-invoice-primary-20261203";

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
  return buttonsIn(detail.slice(0, detail.indexOf("</div>") + 6)).filter((b) => /data-bill-print=/.test(b.attrs));
}

test("POS: the A5 tax invoice action comes before every receipt action after a sale", () => {
  const found = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs));
  assert.deepEqual(
    found.map((b) => b.attrs.match(/data-print-format="([^"]+)"/)[1]),
    ["invoice_a5", "80mm", "a5"],
  );
  assert.equal(found[0].label, "Print A5 tax invoice");
  assert.equal(found[1].label, "Print 80 mm slip");
  assert.equal(found[2].label, "Print A5 receipt");
});

test("POS: the tax invoice button is visibly the primary action and the receipts are not", () => {
  const found = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs));
  assert.match(found[0].attrs, /class="[^"]*\bprint-primary\b/);
  assert.equal(found.slice(1).some((b) => /print-primary/.test(b.attrs)), false);
  assert.match(css, /\.print-last-sale button\.print-primary\{[^}]*font-weight/);
});

test("bill history detail: tax invoice (original, then duplicate) comes before both receipt buttons", () => {
  const labels = detailActions().map((b) => b.label);
  assert.deepEqual(labels, [
    "Print A5 tax invoice",
    "Print A5 tax invoice (duplicate)",
    "Print 80 mm",
    "Print A5 receipt",
  ]);
});

test("bill history detail: URLs and copy attributes are unchanged by the reorder", () => {
  const by = Object.fromEntries(detailActions().map((b) => [b.label, b.attrs]));
  assert.match(by["Print A5 tax invoice"], /data-format="invoice_a5"[^>]*data-copy="original"/);
  assert.match(by["Print A5 tax invoice (duplicate)"], /data-format="invoice_a5"[^>]*data-copy="duplicate"/);
  assert.match(by["Print 80 mm"], /data-format="80mm"/);
  assert.match(by["Print A5 receipt"], /data-format="a5"/);
  assert.equal(/data-copy=/.test(by["Print A5 receipt"]), false);
  assert.equal(/data-copy=/.test(by["Print 80 mm"]), false);
});

test("POS and bill history use the same tax-invoice-first order", () => {
  const pos = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs))
    .map((b) => b.attrs.match(/data-print-format="([^"]+)"/)[1]);
  const hist = detailActions().map((b) => b.attrs.match(/data-format="([^"]+)"/)[1]);
  assert.equal(pos[0], "invoice_a5");
  assert.equal(hist[0], "invoice_a5");
  assert.deepEqual(pos.filter((f) => f !== "invoice_a5"), hist.filter((f) => f !== "invoice_a5"));
});

test("changed files (bills.js, app.css) carry the new cache token; untouched scripts keep theirs", () => {
  const tag = (name) => html.match(new RegExp('(?:src|href)="/' + name.replace(".", "\\.") + '\\?v=([^"]+)"'))[1];
  assert.equal(tag("bills.js"), G3_TOKEN);
  assert.equal(tag("app.css"), G3_TOKEN);
  assert.equal(tag("app.js"), "a5-tax-invoice-20261129");
  assert.equal(tag("sale-checkout.js"), "a5-tax-invoice-20261129");
});
