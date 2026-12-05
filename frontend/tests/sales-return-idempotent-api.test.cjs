const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

test("API keeps JSON content type beside Idempotency-Key and marks replay responses", async () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "app.js"), "utf8");
  const apiSource = source.match(/^async function api\(path,opt\)\{[^\n]+\}$/m)?.[0];
  assert.ok(apiSource, "app.js api helper was not found");
  let request;
  const response = { ok: true, status: 200, headers: { get: (name) => name === "Idempotent-Replay" ? "true" : null },
    json: async () => ({ return_no: "SR-1" }) };
  const context = { fetch: async (_url, options) => { request = options; return response; },
    apiErrorText: (_detail, fallback) => fallback, Error, Object };
  vm.runInNewContext(apiSource + "\nglobalThis.testApi = api;", context);
  const result = await context.testApi("/api/returns", { method: "POST", headers: { "Idempotency-Key": "retry-1" }, body: "{}" });
  assert.equal(request.headers["Content-Type"], "application/json");
  assert.equal(request.headers["Idempotency-Key"], "retry-1");
  assert.equal(result._idempotentReplay, true);
  assert.equal(result.return_no, "SR-1");
});
