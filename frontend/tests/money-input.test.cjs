const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const window = {};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "money-input.js"), "utf8"), { window });
const parse = window.AxomKartMoney.parse;

test("parses plain decimals and valid Indian digit grouping into paise", () => {
  assert.equal(parse("12.50"), 1250);
  assert.equal(parse("₹1,23,456.78"), 12345678);
  assert.equal(parse("1,234"), 123400);
});

test("rejects malformed comma grouping instead of silently changing the amount", () => {
  assert.equal(parse("12,50"), null);
  assert.equal(parse("123,456"), null);
  assert.equal(parse("1,234,567"), null);
  assert.equal(parse("-12.50"), null);
});

test("rejects paise values that cannot be represented safely", () => {
  assert.equal(parse("90071992547409.92"), null);
});

test("billing, product setup, purchases and supplier ledger use the shared parser", () => {
  for (const file of ["app.js", "masters.js", "purchases.js", "supplier-ledger.js"]) {
    const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
    assert.match(source, /(?:parseMoney|masterMoney)\([^)]*\)\s*\{\s*return window\.AxomKartMoney\.parse\(/, file);
  }
});

test("shared parser loads before screens that use it", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
  const shared = html.indexOf("/money-input.js");
  for (const screen of ["/app.js", "/masters.js", "/purchases.js", "/supplier-ledger.js"]) {
    assert.ok(shared >= 0 && html.indexOf(screen) > shared, screen);
  }
});
