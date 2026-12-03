const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
const masters = fs.readFileSync(path.join(__dirname, "..", "masters.js"), "utf8");

test("new product purchase cost starts empty with zero shown as a placeholder", () => {
  const match = html.match(/<input name="cost_price"[^>]*>/);
  assert.ok(match, "purchase cost input exists");
  assert.match(match[0], /placeholder="0\.00"/);
  assert.doesNotMatch(match[0], /\bvalue=/);
  assert.match(masters, /elements\.cost_price\.value=""/);
});

test("leaving the new product purchase cost blank still saves zero", () => {
  assert.match(masters, /masterMoney\(o\.cost_price\|\|"0"\)/);
});

test("index.html changes the masters.js cache token for the updated reset behavior", () => {
  const match = html.match(/<script src="\/masters\.js\?v=([^"]+)"/);
  assert.ok(match, "masters.js script tag exists");
  assert.equal(match[1], "product-cost-input-20261203");
});
