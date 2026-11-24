const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
function barcodeScan() {
  const window = {};
  new Function("window", fs.readFileSync(path.join(frontend, "barcode-scan.js"), "utf8"))(window);
  return window.AxomBarcodeScan;
}

function handler({ lookupBarcode, addItem = () => {}, showMessage = () => {} }) {
  return barcodeScan().createEnterHandler({ lookupBarcode, addItem, showMessage });
}

test("typing does not look up; Enter trims text, preserves leading zeros, and uses the add-item path once", async () => {
  const item = { id: 7, active: 1 };
  const calls = [];
  const addCalls = [];
  const handle = handler({
    lookupBarcode: async (barcode) => { calls.push(barcode); return { barcode, item }; },
    addItem: (...args) => addCalls.push(args),
  });

  assert.deepEqual(await handle({ key: "0", value: "  000071  " }), { handled: false });
  assert.deepEqual(await handle({ key: "Enter", value: "  000071  " }), { handled: true, outcome: "added" });
  assert.deepEqual(calls, ["000071"]);
  assert.deepEqual(addCalls, [[item]]);
});

test("empty and whitespace-only Enter input does nothing", async () => {
  let lookups = 0;
  let additions = 0;
  const handle = handler({
    lookupBarcode: async () => { lookups += 1; },
    addItem: () => { additions += 1; },
  });

  assert.deepEqual(await handle({ key: "Enter", value: "" }), { handled: false });
  assert.deepEqual(await handle({ key: "Enter", value: " \t " }), { handled: false });
  assert.equal(lookups, 0);
  assert.equal(additions, 0);
});

test("404 is silent, adds nothing, and leaves the typed search text available", async () => {
  const typedText = "  00123  ";
  const error = Object.assign(new Error("Barcode not found"), { status: 404 });
  const messages = [];
  let additions = 0;
  const handle = handler({
    lookupBarcode: async () => { throw error; },
    addItem: () => { additions += 1; },
    showMessage: (message) => messages.push(message),
  });

  assert.deepEqual(await handle({ key: "Enter", value: typedText }), { handled: false, outcome: "not-found" });
  assert.equal(typedText, "  00123  ");
  assert.equal(additions, 0);
  assert.deepEqual(messages, []);
});

test("inactive lookup result shows a visible message, adds nothing, and keeps the input", async () => {
  const typedText = "00007";
  const messages = [];
  let additions = 0;
  const handle = handler({
    lookupBarcode: async () => ({ item: { id: 7, active: 0 } }),
    addItem: () => { additions += 1; },
    showMessage: (message) => messages.push(message),
  });

  assert.deepEqual(await handle({ key: "Enter", value: typedText }), { handled: true, outcome: "blocked" });
  assert.equal(additions, 0);
  assert.equal(messages.length, 1);
  assert.ok(messages[0].trim().length > 0);
  assert.equal(typedText, "00007");
});

test("server or network error shows a message and allows retry", async () => {
  const messages = [];
  const additions = [];
  let calls = 0;
  const item = { id: 9, active: 1 };
  const handle = handler({
    lookupBarcode: async () => {
      calls += 1;
      if (calls === 1) throw new Error("Network unavailable");
      return { item };
    },
    addItem: (value) => additions.push(value),
    showMessage: (message) => messages.push(message),
  });

  assert.deepEqual(await handle({ key: "Enter", value: "00009" }), { handled: true, outcome: "error" });
  assert.equal(additions.length, 0);
  assert.equal(messages.length, 1);
  assert.ok(messages[0].trim().length > 0);
  assert.deepEqual(await handle({ key: "Enter", value: "00009" }), { handled: true, outcome: "added" });
  assert.deepEqual(additions, [item]);
  assert.equal(calls, 2);
});

test("duplicate handling of one in-flight Enter adds no more than once", async () => {
  let finishLookup;
  let lookups = 0;
  const additions = [];
  const item = { id: 10, active: 1 };
  const pending = new Promise((resolve) => { finishLookup = resolve; });
  const handle = handler({
    lookupBarcode: () => { lookups += 1; return pending; },
    addItem: (value) => additions.push(value),
  });

  const first = handle({ key: "Enter", value: "00010" });
  const duplicate = handle({ key: "Enter", value: "00010" });
  finishLookup({ item });
  await Promise.all([first, duplicate]);
  assert.equal(lookups, 1);
  assert.deepEqual(additions, [item]);
});

test("different barcode values are both looked up while the first is pending and added in scan order", async () => {
  let resolveFirst;
  let resolveSecond;
  const firstPending = new Promise((resolve) => { resolveFirst = resolve; });
  const secondPending = new Promise((resolve) => { resolveSecond = resolve; });
  const lookedUp = [];
  const additions = [];
  const firstItem = { id: 11, active: 1 };
  const secondItem = { id: 12, active: 1 };
  const handle = handler({
    lookupBarcode: (barcode) => {
      lookedUp.push(barcode);
      return barcode === "00011" ? firstPending : secondPending;
    },
    addItem: (item) => additions.push(item.id),
  });

  const first = handle({ key: "Enter", value: "00011" });
  const second = handle({ key: "Enter", value: "00012" });
  assert.deepEqual(lookedUp, ["00011", "00012"]);
  resolveSecond({ item: secondItem });
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(additions, [], "later scan waits to add until the earlier scan is resolved");
  resolveFirst({ item: firstItem });
  assert.deepEqual(await Promise.all([first, second]), [
    { handled: true, outcome: "added" },
    { handled: true, outcome: "added" },
  ]);
  assert.deepEqual(additions, [11, 12]);
});

test("separate Enter scans are handled independently", async () => {
  const lookedUp = [];
  const additions = [];
  const handle = handler({
    lookupBarcode: async (barcode) => {
      lookedUp.push(barcode);
      return { item: { id: lookedUp.length, active: 1 } };
    },
    addItem: (item) => additions.push(item.id),
  });

  assert.deepEqual(await handle({ key: "Enter", value: "00011" }), { handled: true, outcome: "added" });
  assert.deepEqual(await handle({ key: "Enter", value: "00011" }), { handled: true, outcome: "added" });
  assert.deepEqual(lookedUp, ["00011", "00011"]);
  assert.deepEqual(additions, [1, 2]);
});
