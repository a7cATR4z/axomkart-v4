"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const read = (name) => fs.readFileSync(path.join(__dirname, "..", name), "utf8");
const SOURCE = read("gst-supply.js");

function load(active) {
  const fields = {};
  const field = (id) => (fields[id] ||= { value: "", checked: false, hidden: false });
  let built = false, html = "";
  const box = { addEventListener() {}, querySelectorAll: () => [] };
  const anchor = { closest: () => ({ insertAdjacentHTML: (_, h) => { built = true; html = h; field("#gs-route").value = "pickup"; } }) };
  const window = {
    document: {
      querySelector: (s) => (s === "#sale-customer" ? anchor : s === "#gst-supply" ? (built ? box : null) : field(s)),
      querySelectorAll: () => [],
    },
  };
  vm.runInNewContext(SOURCE, { window });
  const gst = window.AxomGstSupply;
  const ready = gst.load(async () => ({ active, states: [{ code: "27", name: "Maharashtra" }] }), () => {});
  return { gst, ready, fields, field, panel: () => html };
}

test("before the cutover there is no panel and nothing is added to a sale", async () => {
  const page = load(false); await page.ready;
  assert.equal(page.panel(), "");
  assert.equal(page.gst.value(), null);
});

test("pickup sends no customer address on its own", async () => {
  const page = load(true); await page.ready;
  page.gst.setCustomer({ id: 1, address: "Master address", delivery_address: "Saved", delivery_state_code: "27" });
  assert.deepEqual({ ...page.gst.value() }, { route: "pickup" });
});

test("delivery is prefilled from the saved delivery address and a GSTIN buyer's billing fields are never sent", async () => {
  const page = load(true); await page.ready;
  page.field("#gs-route").value = "delivery";
  page.gst.setCustomer({ id: 2, gstin: "27XXXXXXXXXXXXX", address: "Billing", delivery_address: "Depot", delivery_state_code: "27" });
  page.field("#gs-name").value = "ignored";
  assert.deepEqual({ ...page.gst.value() }, { route: "delivery", delivery_address: "Depot", delivery_state_code: "27" });
});

test("the screen never sends a tax type, and loads before app.js", () => {
  assert.doesNotMatch(SOURCE, /supply_type\s*:|cgst\s*:|igst\s*:/);
  const html = read("index.html");
  assert.ok(html.indexOf("/gst-supply.js") > 0 && html.indexOf("/gst-supply.js") < html.indexOf("/app.js?v="));
});

test("billing details are only a hint: they are not copied into the delivery fields", async () => {
  const page = load(true); await page.ready;
  page.field("#gs-route").value = "delivery";
  page.gst.setCustomer({ id: 3, address: "Billing only" });
  assert.deepEqual({ ...page.gst.value() }, { route: "delivery" });
  assert.match(page.field("#gs-hint").textContent, /Billing only/);
});

test("the void form states the round-off and a late credit note before confirming", () => {
  const source = read("bills.js");
  assert.match(source, /A void refunds the line amounts only; the round-off is not reversed\./);
  assert.match(source, /late_credit_note_warning/);
});
