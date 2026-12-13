const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

// Each bills.js cache token is pinned to the SHA-256 of the file it was issued for (line endings normalised).
// Editing bills.js without issuing a new token in index.html fails here; then add the new token and hash below.
const PINNED_TOKENS = {
  "bill-history-search-server-names-20261213": "0a834b7e557f1e51353815c37d084dc4085bf871e669eae5f8550b510056ba34",
};
const RETIRED_TOKENS = ["credit-note-print-20261120", "sales-return-recovery-20261205", "sales-return-refusal-20261205", "sales-return-retry-refusal-20261205", "bill-history-search-20261213"];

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
