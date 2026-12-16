// A5 GST tax invoice (V4 GST invoice step 3), frontend: written before the code (design v3, tests 36-38, 41, 42).
// Source-level checks in the same style as place-of-supply-ui.test.cjs: the scripts are classic browser scripts.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const frontend = path.join(__dirname, "..");
const read = (name) => fs.readFileSync(path.join(frontend, name), "utf8");
const html = read("index.html");
const app = read("app.js");
const bills = read("bills.js");
const NEW_TOKEN = "pos-add-sound-20261210";        // sale-checkout.js (changed by P1G1: stock override helpers)
const PRINT_TOKEN = "appearance-presets-20261213"; // app.css

function panel() {
  const start = html.indexOf('id="print-last-sale"');
  assert.ok(start > 0, "#print-last-sale exists");
  const open = html.lastIndexOf("<div", start);
  const end = html.indexOf('<div class="heading">', start);
  return html.slice(open, end);
}

const buttonsIn = (fragment) =>
  [...fragment.matchAll(/<button\b([^>]*)>([^<]*)<\/button>/g)].map((m) => ({ attrs: m[1], label: m[2].trim() }));

// ---------- 36. buttons ----------
test("POS panel offers A5 tax invoices in landscape and portrait before the receipts", () => {
  const found = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs));
  assert.deepEqual(
    found.map((b) => [b.attrs.match(/data-print-format="([^"]+)"/)[1], b.label]),
    [["invoice_a5", "Original"], ["invoice_a5", "Duplicate"], ["invoice_a5_portrait", "Original"], ["invoice_a5_portrait", "Duplicate"],
      ["80mm", "Print 80 mm slip"], ["a5", "Print A5 receipt"]],
  );
  assert.match(panel(), /<summary class="print-primary">Print A5 tax invoice<\/summary>/);
});

test("the old A5 label is gone from every script and page", () => {
  for (const [name, text] of [["index.html", html], ["app.js", app], ["bills.js", bills]]) {
    assert.equal(/Print A5 copy/.test(text), false, name);
    assert.equal(/>Print A5</.test(text), false, `${name}: bare "Print A5" label`);
  }
});

test("the POS panel starts hidden and keeps the bill id in the page, never in storage", () => {
  assert.match(panel(), /id="print-last-sale"[^>]*\shidden[\s>]|\shidden[^>]*id="print-last-sale"/);
  assert.equal(/localStorage|sessionStorage|indexedDB/.test(app), false);
  assert.match(app, /\$\("#print-last-sale"\)\.dataset\.billId=b\.id/);
});

test("the POS click handler takes the copy from the button pressed", () => {
  assert.match(app, /invoice_a5/);
  assert.match(app, /invoice_a5_portrait/);
  assert.match(app, /print\.dataset\.printCopy\|\|"original"/);
  assert.match(app, /closest\("\[data-print-format\]"\)/);
});

test("bill history detail offers both A5 tax invoice orientations under one menu; list row stays 80 mm", () => {
  const detail = bills.slice(bills.indexOf("bill-detail-actions"));
  const actions = buttonsIn(detail.slice(0, detail.indexOf('<div class="table-wrap">')));
  const labelled = Object.fromEntries(actions.map((b) => [b.label, b.attrs]));
  assert.match(labelled["Print 80 mm"], /data-format="80mm"/);
  assert.match(labelled["Print A5 receipt"], /data-format="a5"/);
  assert.equal(/data-copy=/.test(labelled["Print A5 receipt"]), false);
  const invoiceOptions = actions.slice(0, 4);
  assert.deepEqual(invoiceOptions.map((b) => b.label), ["Original", "Duplicate", "Original", "Duplicate"]);
  assert.match(invoiceOptions[0].attrs, /data-format="invoice_a5"[^>]*data-copy="original"/);
  assert.match(invoiceOptions[1].attrs, /data-format="invoice_a5"[^>]*data-copy="duplicate"/);
  assert.match(invoiceOptions[2].attrs, /data-format="invoice_a5_portrait"[^>]*data-copy="original"/);
  assert.match(invoiceOptions[3].attrs, /data-format="invoice_a5_portrait"[^>]*data-copy="duplicate"/);
  assert.match(detail, /<summary class="secondary">Print A5 tax invoice<\/summary>/);
  const row = bills.match(/data-bill-print="' \+ b\.id \+ '" data-format="80mm">Print<\/button>/);
  assert.ok(row, "the list-row Print button still opens the 80 mm slip");
});

test("bill history builds the copy parameter only for the invoice format", () => {
  assert.match(bills, /data-bill-print\]/);
  assert.match(bills, /dataset\.copy/);
  assert.match(bills, /"&copy="/);
});

// ---------- 37. cache tokens ----------
test("changed print scripts carry the orientation token; checkout keeps its existing token", () => {
  const checkout = html.match(/<script src="\/sale-checkout\.js\?v=([^"]+)"/);
  const appTag = html.match(/<script src="\/app\.js\?v=([^"]+)"/);
  const billsTag = html.match(/<script src="\/bills\.js\?v=([^"]+)"/);
  assert.ok(checkout && appTag && billsTag);
  assert.equal(checkout[1], NEW_TOKEN);
  assert.equal(appTag[1], "sales-return-credit-20261216");
  assert.equal(billsTag[1], "credit-balance-display-20261216");
  assert.notEqual(billsTag[1], "credit-note-print-20261120");
});

// ---------- 38. Company screen wording ----------
test("the Company screen no longer says the details never reach a tax invoice and names the A5 tax invoice", () => {
  assert.equal(html.includes("this does not make operational receipts GST tax invoices"), false);
  assert.equal(html.includes("remains labelled as an operational copy, not a GST tax invoice"), false);
  const gstinHint = html.match(/name="shop_gstin"[^]*?<small>([^<]*)<\/small>/)[1];
  assert.match(gstinHint, /A5 tax invoice/);
  const formHint = html.match(/<p class="form-hint">You can update these details later\.([^<]*)<\/p>/);
  assert.ok(formHint, "the form hint still starts with the same sentence");
  assert.match(formHint[1], /A5 tax invoice/);
  assert.match(formHint[1], /operational/i);
  assert.match(formHint[1], /older invoices/i);
});

// ---------- 41. walk-in hint ----------
test("the POS panel has a hidden walk-in note that app.js shows only for a sale saved without a customer", () => {
  const fragment = panel();
  assert.match(fragment, /id="print-walkin-note"[^>]*hidden|hidden[^>]*id="print-walkin-note"/);
  assert.match(fragment, /Walk-in sale: the tax invoice will not show buyer details\. Choose a customer before saving the sale\./);
  assert.match(app, /print-walkin-note[^;]*customer_id|customer_id[^;]*print-walkin-note/);
});

// ---------- 42. no way to change a saved bill's customer ----------
test("no script offers a way to change a saved bill's customer", () => {
  for (const [name, text] of [["bills.js", bills], ["app.js", app]]) {
    assert.equal(/method:\s*"(PUT|PATCH)"[^;]{0,80}\/api\/bills/.test(text), false, name);
    assert.equal(/\/api\/bills\/[^"']*"[^;]{0,60}method:\s*"(PUT|PATCH)"/.test(text), false, name);
    assert.equal(/change customer|reassign customer|edit customer on bill/i.test(text), false, name);
  }
  assert.equal(/<select[^>]*id="bill-customer-edit"/.test(html), false);
});
