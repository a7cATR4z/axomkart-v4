const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

// Each bills.js cache token is pinned to the SHA-256 of the file it was issued for (line endings normalised).
// Editing bills.js without issuing a new token in index.html fails here; then add the new token and hash below.
const PINNED_TOKENS = {
  "gst-late-note-20261214": "29d02422a63260e102909fffc3a77b450e8b32df22a51c07139ac246323c6343",
  "credit-balance-display-20261216": "bea0c8e081884bf5f69028d0dc409db3972ccec544e7f91bbbed27e32a5725bc",
  "other-reference-20261217": "bcc27ee4ad7467cfd3e15e2526e10dc42692f5eaf87e181531697fea2624d6ed",
};
const RETIRED_TOKENS = ["bill-history-search-server-names-20261213", "credit-note-print-20261120", "sales-return-recovery-20261205", "sales-return-refusal-20261205", "sales-return-retry-refusal-20261205", "bill-history-search-20261213"];

const read = (name) => fs.readFileSync(path.join(__dirname, "..", name), "utf8");

test("bills.js cache token in index.html matches the current bills.js content", () => {
  const match = read("index.html").match(/<script src="\/bills\.js\?v=([^"]+)"/);
  assert.ok(match, "bills.js script tag with a ?v= token is missing from index.html");
  const token = match[1];
  assert.ok(!RETIRED_TOKENS.includes(token), "bills.js token " + token + " was already used for an older bills.js; issue a new one");
  assert.ok(Object.hasOwn(PINNED_TOKENS, token), "bills.js token " + token + " is not pinned in this test; add it with the new file hash");
  const hash = crypto.createHash("sha256").update(read("bills.js").replace(/\r\n/g, "\n")).digest("hex");
  assert.equal(hash, PINNED_TOKENS[token], "bills.js changed but its cache token " + token + " did not; bump the token in index.html and pin the new pair here");
});
