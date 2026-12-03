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
const NEW_TOKEN = "a5-tax-invoice-20261129";        // app.js and sale-checkout.js (unchanged by G3)
const G3_TOKEN = "g3-tax-invoice-primary-20261203"; // bills.js (changed by G3)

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
test("POS panel holds the A5 tax invoice first, then the 80 mm slip and the A5 receipt (G3 order)", () => {
  const found = buttonsIn(panel()).filter((b) => /data-print-format=/.test(b.attrs));
  assert.deepEqual(
    found.map((b) => [b.attrs.match(/data-print-format="([^"]+)"/)[1], b.label]),
    [["invoice_a5", "Print A5 tax invoice"], ["80mm", "Print 80 mm slip"], ["a5", "Print A5 receipt"]],
  );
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

test("the POS click handler opens invoice_a5 as original first, then as duplicate for the same bill", () => {
  assert.match(app, /invoice_a5/);
  assert.match(app, /copy=original/);
  assert.match(app, /copy=duplicate/);
  assert.match(app, /closest\("\[data-print-format\]"\)/);
});

test("bill history detail: 80 mm, A5 receipt, A5 tax invoice and the duplicate button; list row stays 80 mm", () => {
  const detail = bills.slice(bills.indexOf("bill-detail-actions"));
  const actions = buttonsIn(detail.slice(0, detail.indexOf("</div>") + 6));
  const labelled = Object.fromEntries(actions.map((b) => [b.label, b.attrs]));
  assert.match(labelled["Print 80 mm"], /data-format="80mm"/);
  assert.match(labelled["Print A5 receipt"], /data-format="a5"/);
  assert.equal(/data-copy=/.test(labelled["Print A5 receipt"]), false);
  assert.match(labelled["Print A5 tax invoice"], /data-format="invoice_a5"/);
  assert.match(labelled["Print A5 tax invoice"], /data-copy="original"/);
  assert.match(labelled["Print A5 tax invoice (duplicate)"], /data-format="invoice_a5"/);
  assert.match(labelled["Print A5 tax invoice (duplicate)"], /data-copy="duplicate"/);
  const row = bills.match(/data-bill-print="' \+ b\.id \+ '" data-format="80mm">Print<\/button>/);
  assert.ok(row, "the list-row Print button still opens the 80 mm slip");
});

test("bill history builds the copy parameter only for the invoice format", () => {
  assert.match(bills, /data-bill-print\]/);
  assert.match(bills, /dataset\.copy/);
  assert.match(bills, /"&copy="/);
});

// ---------- 37. cache tokens ----------
test("app.js and sale-checkout.js share one token; bills.js carries the G3 token", () => {
  const checkout = html.match(/<script src="\/sale-checkout\.js\?v=([^"]+)"/);
  const appTag = html.match(/<script src="\/app\.js\?v=([^"]+)"/);
  const billsTag = html.match(/<script src="\/bills\.js\?v=([^"]+)"/);
  assert.ok(checkout && appTag && billsTag);
  assert.equal(checkout[1], NEW_TOKEN);
  assert.equal(appTag[1], NEW_TOKEN);
  assert.equal(checkout[1], appTag[1]);
  assert.equal(billsTag[1], G3_TOKEN);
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
