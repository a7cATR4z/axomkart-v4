const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
const source = () => fs.readFileSync(path.join(frontend, "gst.js"), "utf8");

const KEYS = ["igst_credit_used", "cgst_credit_used", "sgst_credit_used", "payable_igst", "payable_cgst", "payable_sgst"];
const SETOFF = (period_end, n = 1) => ({
  id: n, period_end, igst_credit_used: 0, cgst_credit_used: 10000 * n, sgst_credit_used: 20000 * n,
  payable_igst: 0, payable_cgst: 30000, payable_sgst: 40000, journal_entry_id: n, created_at: "x", created_by: 1,
  journal_no: `JE-GSTSO-${period_end}`, output_cleared: { cgst: 1, sgst: 1, igst: 0 }, corrections: 0,
});
const WORKINGS = {
  period_type: "month", period_key: "2026-11", start_date: "2026-11-01", end_date: "2026-11-30", generated_at_ist: "2026-11-26 10:00:00",
  report_status: "operational_not_filing", filing_readiness: "not_ready_to_file",
  readiness_reasons: ["missing_hsn", "unresolved_gst_opening"],
  warnings: [{ code: "not_ready_to_file", message: "NOT READY TO FILE — operational workings only." }],
  opening: { status: "unresolved", unresolved: true, balances_by_account: { "1201": null, "2200": null } },
  counts: { posted_sales: 3, return_postings: 0, voids: 0, posted_purchases: 1, purchase_returns: 0, draft_purchases: 0 },
  data_gaps: { missing_hsn_lines: 2, orphan_documents: 0 },
  ledger_bridge: [{ account_code: "2100", opening_signed_paise: 0, debit_paise: 0, credit_paise: 12345, closing_signed_paise: -12345 }],
  exceptions: [{ type: "orphan_document", document_ref: "<b>INV-9</b>", account_code: "2100", head: "cgst", difference_paise: 500 }],
  unclassified_movements: [{ source_type: "manual", source_ref: "7", journal_entry_date: "2026-11-02", account_code: "2200", net_paise: -100 }],
  labels: { input_tax: "per_books_eligibility_not_assessed", gstin_history: "uses_current_customer_master_not_sale_time_snapshot" },
};

// Builds the screen inside a vm with a mocked DOM, fetch and window.
function build({ role = "owner", confirmAnswer = true, setoffs = [], payments = [], forms = {}, failNextPost = false,
  postStatus = 201, postDetail = "Refused by server", replay200 = false, workings = WORKINGS, workings422 = false, draftFail = false, draftHsnBlocker = false, draftGstinBlocker = false } = {}) {
  const listeners = new Map(), elements = new Map();
  const getElement = (selector) => {
    if (!elements.has(selector)) {
      elements.set(selector, {
        id: selector.replace(/^#/, ""), hidden: false, value: "", textContent: "", innerHTML: "", className: "", dataset: {}, disabled: false,
        addEventListener(type, handler) { listeners.set(`${selector}:${type}`, handler); },
        reset() { this.resetCalled = true; },
      });
    }
    return elements.get(selector);
  };
  const posts = [], gets = [], confirms = [];
  const hooks = {};   // a test may take over any request: hooks.fetch(url, options) returns a response, or null to fall through
  let failures = failNextPost ? 1 : 0;
  let draftReclassified = false;
  const state = { setoffs, payments };
  const window = {
    axomUser: { role }, axomAuthReady: Promise.resolve({ role }),
    AxomKartMoney: { parse: (value) => { const raw = String(value).trim(); return /^\d+(\.\d{0,2})?$/.test(raw) ? Math.round(Number(raw) * 100) : null; } },
    crypto: { randomUUID: (() => { let n = 0; return () => `key-${++n}`; })() },
    confirm: (message) => { confirms.push(message); return confirmAnswer; },
  };
  class MockFormData { constructor(form) { this.v = forms[form.id] || {}; } get(name) { return this.v[name] == null ? "" : this.v[name]; } }
  async function fetch(url, options = {}) {
    if (hooks.fetch) { const taken = await hooks.fetch(url, options); if (taken) return taken; }
    if (options.method === "POST") {
      posts.push({ url, headers: options.headers, body: JSON.parse(options.body) });
      if (url === "/api/gst/reclassifications" || url === "/api/gst/draft-corrections" || url === "/api/gst/draft-bill-corrections") draftReclassified = true;
      if (url === "/api/gst/gstr1-preview") {
        if (draftGstinBlocker && !draftReclassified) return { ok: true, status: 200, json: async () => ({ ready_to_download: false, payload: null, meta: { filing_readiness: "not_ready_to_file" }, draft_corrections: [], blockers: [{ code: "invalid_recipient_gstin", category: "correctable_in_app", message: "invoice V4/26-27/000009: recipient GSTIN '18BAD' is not valid", invoice_no: "V4/26-27/000009", line_id: null, current_value: { recipient_gstin: "18BAD" }, correction: { type: "draft_bill_field", bill_id: 9, field: "recipient_gstin", route: "Correct the buyer GSTIN in the return DRAFT below" } }] }) };
        if (draftHsnBlocker && !draftReclassified) return { ok: true, status: 200, json: async () => ({ ready_to_download: false, payload: null, meta: { filing_readiness: "not_ready_to_file" }, draft_corrections: [], blockers: [{ code: "hsn_missing_or_short", category: "correctable_in_app", message: "invoice V4/26-27/000001 line 7: HSN '' missing/invalid", invoice_no: "V4/26-27/000001", line_id: 7, current_value: { hsn: "" }, correction: { type: "draft_field", bill_line_id: 7, field: "hsn", route: "Correct this field in the return DRAFT below" } }] }) };
        if (draftFail && !draftReclassified) return { ok: true, status: 200, json: async () => ({ ready_to_download: false, payload: null, meta: { filing_readiness: "not_ready_to_file" }, draft_corrections: [], blockers: [{ code: "unresolved_zero_line", category: "correctable_in_app", message: "invoice V4/26-27/000001: unresolved 0% line 7 (Sugar) - classify before export", invoice_no: "V4/26-27/000001", line_id: 7, current_value: { tax_class: null, taxable_paise: 5000 }, correction: { type: "reclassify", bill_line_id: 7, classes: ["nil_rated", "exempt", "non_gst"], route: "Reclassify via POST /api/gst/reclassifications" } }] }) };
        return { ok: true, status: 200, json: async () => ({ ready_to_download: true, payload: { gstin: "18TEST", fp: "122026", b2b: [] }, meta: { filing_readiness: "not_ready_to_file" }, blockers: [], draft_corrections: draftReclassified ? [draftGstinBlocker ? { at: "2026-12-15 10:00:00", actor_name: "Owner", invoice_no: "V4/26-27/000009", line_no: null, field_name: "recipient_gstin", old_value: "18BAD", new_value: "18GOODGSTIN1Z5", reason: "invoice copy" } : { at: "2026-12-15 10:00:00", actor_name: "Owner", invoice_no: "V4/26-27/000001", line_no: 1, field_name: "hsn", old_value: "", new_value: "1702", reason: "schedule check" }] : [] }) };
      }
      if (url === "/api/gst/gstr1-draft") {
        if (draftFail && !draftReclassified) return { ok: false, status: 409, headers: { get: () => null }, json: async () => ({ detail: "GSTR-1 draft blocked: unresolved 0% line(s)" }) };
        return { ok: true, status: 200, headers: { get: (n) => (String(n).toLowerCase() === "content-disposition" ? 'attachment; filename="gstr1-DRAFT-122026-18TEST-NOT-UPLOAD-READY.json"' : null) }, blob: async () => "{}", json: async () => ({}) };
      }
      if (failures > 0) { failures -= 1; throw new Error("connection lost after submit"); }
      if (postStatus >= 400) return { ok: false, status: postStatus, json: async () => ({ detail: postDetail }) };
      return { ok: true, status: replay200 ? 200 : 201, json: async () => ({ document_no: "x", payment_no: "GP-1", period_end: "2026-11-30", correction_no: 1, amount: 1 }) };
    }
    gets.push(url);
    if (url.startsWith("/api/reports/gst-workings")) {
      if (workings422) return { ok: false, status: 422, json: async () => ({ detail: "Future periods are not available" }) };
      return { ok: true, status: 200, json: async () => workings };
    }
    if (url.startsWith("/api/gst/setoffs")) return { ok: true, status: 200, json: async () => state.setoffs };
    if (url.startsWith("/api/gst/payments")) return { ok: true, status: 200, json: async () => state.payments };
    return { ok: false, status: 404, json: async () => ({}) };
  }
  const anchors = [];
  const revokes = [];
  const documentMock = {
    querySelector: getElement,
    createElement: (tag) => { const anchor = { tag, href: "", download: "", clicked: false, removed: false, click() { this.clicked = true; }, remove() { this.removed = true; } }; anchors.push(anchor); return anchor; },
    body: { appendChild() {} },
  };
  vm.runInNewContext(source(), {
    window, document: documentMock, fetch, crypto: window.crypto, FormData: MockFormData,
    URL: { createObjectURL: () => "blob:mock", revokeObjectURL: (u) => revokes.push(u) },
    Intl, Date, Math, String, Number, Object, Array, Promise, JSON, encodeURIComponent, Map, Set, RegExp,
  });
  return { window, getElement, listeners, posts, gets, confirms, forms, state, hooks, anchors, revokes };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
const evt = (ctx, id) => ({ preventDefault() {}, currentTarget: ctx.getElement(id) });
async function open(ctx) { await settle(); ctx.window.loadGstView(); await settle(); }
const submit = (ctx, id) => ctx.listeners.get(`${id}:submit`)(evt(ctx, id));
const soForm = (over = {}) => ({ period_end: "2026-11-30", igst_credit_used: "0", cgst_credit_used: "100.00", sgst_credit_used: "200",
  payable_igst: "0", payable_cgst: "300.50", payable_sgst: "400", ...over });
const payForm = (over = {}) => ({ amount: "1,250.50".replace(",", ""), mode: "upi", challan_reference: "", ...over });

test("nav is shown to owner and manager, hidden from a cashier", async () => {
  for (const [role, hidden] of [["owner", false], ["manager", false], ["cashier", true]]) {
    const ctx = build({ role });
    await settle();
    assert.equal(ctx.getElement("#gst-nav").hidden, hidden, role);
  }
});

test("opening the view loads set-offs and payments with limit 50, but not workings", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-10-31")], payments: [] });
  await open(ctx);
  assert.ok(ctx.gets.includes("/api/gst/setoffs"));
  assert.ok(ctx.gets.includes("/api/gst/payments?limit=50"));
  assert.equal(ctx.gets.some((u) => u.includes("gst-workings")), false);
});

test("workings: loads the chosen period, shows readiness, escapes text, and always carries the not-ready banner", async () => {
  const ctx = build();
  await open(ctx);
  ctx.forms["gst-wk-form"] = { period_type: "month", period_key: " 2026-11 " };
  await submit(ctx, "#gst-wk-form");
  assert.ok(ctx.gets.includes("/api/reports/gst-workings?period_type=month&period_key=2026-11"));
  const html = ctx.getElement("#gst-wk-result").innerHTML;
  assert.match(html, /NOT READY TO FILE/);
  assert.match(html, /missing hsn/i);
  assert.match(html, /unresolved gst opening/i);
  assert.doesNotMatch(html, /<b>INV-9/);
  assert.match(html, /&lt;b&gt;INV-9/);
  assert.match(html, /123\.45/);
  assert.match(html, /2100/);
  const page = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  assert.match(page, /<div class="master-notice" role="status"><b>NOT READY TO FILE — operational workings only<\/b><\/div>/);
});

test("workings: a server refusal is shown as returned and nothing is posted", async () => {
  const ctx = build({ workings422: true });
  await open(ctx);
  ctx.forms["gst-wk-form"] = { period_type: "month", period_key: "2099-01" };
  await submit(ctx, "#gst-wk-form");
  assert.match(ctx.getElement("#gst-wk-result").innerHTML, /Future periods are not available/);
  assert.equal(ctx.posts.length, 0);
});

test("set-off: posts six paise figures and the period end after a confirmation that lists them", async () => {
  const ctx = build({ forms: { "gst-so-form": soForm() } });
  await open(ctx);
  await submit(ctx, "#gst-so-form");
  assert.equal(ctx.posts.length, 1);
  assert.equal(ctx.posts[0].url, "/api/gst/setoffs");
  assert.deepEqual(ctx.posts[0].body, {
    period_end: "2026-11-30", igst_credit_used: 0, cgst_credit_used: 10000, sgst_credit_used: 20000,
    payable_igst: 0, payable_cgst: 30050, payable_sgst: 40000,
  });
  assert.ok(ctx.posts[0].headers["Idempotency-Key"]);
  assert.equal(ctx.confirms.length, 1);
  assert.match(ctx.confirms[0], /2026-11-30/);
  assert.match(ctx.confirms[0], /300\.50/);
});

test("set-off: bad date or any bad figure is refused before a confirmation or request", async () => {
  for (const over of [{ period_end: "" }, { period_end: "30-11-2026" }, { cgst_credit_used: "" }, { payable_sgst: "abc" },
    { payable_igst: "-1" }, { sgst_credit_used: "1000000001" }]) {
    const ctx = build({ forms: { "gst-so-form": soForm(over) } });
    await open(ctx);
    await submit(ctx, "#gst-so-form");
    assert.equal(ctx.posts.length, 0, JSON.stringify(over));
    assert.equal(ctx.confirms.length, 0, JSON.stringify(over));
  }
});

test("set-off: cancelling the confirmation posts nothing", async () => {
  const ctx = build({ confirmAnswer: false, forms: { "gst-so-form": soForm() } });
  await open(ctx);
  await submit(ctx, "#gst-so-form");
  assert.equal(ctx.confirms.length, 1);
  assert.equal(ctx.posts.length, 0);
});

test("set-off: zero figures are allowed", async () => {
  const zero = Object.fromEntries(KEYS.map((k) => [k, "0"]));
  const ctx = build({ forms: { "gst-so-form": soForm(zero) } });
  await open(ctx);
  await submit(ctx, "#gst-so-form");
  assert.equal(ctx.posts.length, 1);
  assert.deepEqual(KEYS.map((k) => ctx.posts[0].body[k]), [0, 0, 0, 0, 0, 0]);
});

test("a server refusal (409) is shown as returned, the key is not reused for a changed body", async () => {
  const ctx = build({ postStatus: 409, postDetail: "Credit used plus payable must equal the GST output in the ledger", forms: { "gst-so-form": soForm() } });
  await open(ctx);
  await submit(ctx, "#gst-so-form");
  assert.equal(ctx.getElement("#gst-notice").textContent, "Credit used plus payable must equal the GST output in the ledger");
  ctx.forms["gst-so-form"] = soForm({ payable_cgst: "301" });
  await submit(ctx, "#gst-so-form");
  assert.equal(ctx.posts.length, 2);
  assert.notEqual(ctx.posts[0].headers["Idempotency-Key"], ctx.posts[1].headers["Idempotency-Key"]);
});

test("lost response: history reloads, Set-offs warning shown, unchanged retry reuses the key", async () => {
  const ctx = build({ failNextPost: true, forms: { "gst-so-form": soForm() } });
  await open(ctx);
  const before = ctx.gets.filter((u) => u === "/api/gst/setoffs").length;
  await submit(ctx, "#gst-so-form");
  assert.equal(ctx.gets.filter((u) => u === "/api/gst/setoffs").length, before + 1);
  assert.equal(ctx.getElement("#gst-notice").textContent, "Could not confirm. Check Set-offs before posting again.");
  assert.equal(ctx.getElement("#gst-so-submit").disabled, false);
  await submit(ctx, "#gst-so-form");
  assert.equal(ctx.posts.length, 2);
  assert.equal(ctx.posts[0].headers["Idempotency-Key"], ctx.posts[1].headers["Idempotency-Key"]);
});

test("after a success the same form gets a new key (a new posting, not a replay)", async () => {
  const ctx = build({ forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  await submit(ctx, "#gst-pay-form");
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.posts.length, 2);
  assert.notEqual(ctx.posts[0].headers["Idempotency-Key"], ctx.posts[1].headers["Idempotency-Key"]);
});

test("an idempotent replay (200) is treated as success", async () => {
  const ctx = build({ replay200: true, forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  await submit(ctx, "#gst-pay-form");
  assert.match(ctx.getElement("#gst-notice").className, /success/);
  assert.match(ctx.getElement("#gst-notice").textContent, /Already posted earlier, nothing new was posted/);
  const fresh = build({ forms: { "gst-pay-form": payForm() } });
  await open(fresh);
  await submit(fresh, "#gst-pay-form");
  assert.doesNotMatch(fresh.getElement("#gst-notice").textContent, /Already posted/);
});

test("one in-flight request across all three actions: double click and cross-action clicks post once", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-10-31")], forms: { "gst-so-form": soForm(), "gst-pay-form": payForm(),
    "gst-co-form": { ...soForm(), reason: "fix", cgst_credit_used: "999" } } });
  await open(ctx);
  const a = submit(ctx, "#gst-so-form");
  const b = submit(ctx, "#gst-so-form");
  const c = submit(ctx, "#gst-pay-form");
  const d = submit(ctx, "#gst-co-form");
  await Promise.all([a, b, c, d]);
  assert.equal(ctx.posts.length, 1);
});

test("correction panel is offered only for the newest set-off and is pre-filled from it", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2), SETOFF("2026-10-31", 1)] });
  await open(ctx);
  assert.equal(ctx.getElement("#gst-co-panel").hidden, false);
  assert.match(ctx.getElement("#gst-co-period").textContent, /2026-11-30/);
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "200.00");
  assert.equal(ctx.getElement("#gst-co-payable_sgst").value, "400.00");
  const empty = build({ setoffs: [] });
  await open(empty);
  assert.equal(empty.getElement("#gst-co-panel").hidden, true);
});

test("correction: unchanged figures or missing reason are blocked client-side; a valid one posts to the latest period", async () => {
  const same = { period_end: "x", igst_credit_used: "0", cgst_credit_used: "200.00", sgst_credit_used: "400.00",
    payable_igst: "0", payable_cgst: "300.00", payable_sgst: "400.00", reason: "typo" };
  const unchanged = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": same } });
  await open(unchanged);
  await submit(unchanged, "#gst-co-form");
  assert.equal(unchanged.posts.length, 0);
  assert.equal(unchanged.confirms.length, 0);
  const noReason = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": { ...same, cgst_credit_used: "201.00", reason: "  " } } });
  await open(noReason);
  await submit(noReason, "#gst-co-form");
  assert.equal(noReason.posts.length, 0);
  const longReason = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": { ...same, cgst_credit_used: "201.00", reason: "x".repeat(201) } } });
  await open(longReason);
  await submit(longReason, "#gst-co-form");
  assert.equal(longReason.posts.length, 0);
  const ok = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": { ...same, cgst_credit_used: "201.00", reason: " fix cgst " } } });
  await open(ok);
  await submit(ok, "#gst-co-form");
  assert.equal(ok.posts.length, 1);
  assert.equal(ok.posts[0].url, "/api/gst/setoffs/2026-11-30/corrections");
  assert.equal(ok.posts[0].body.reason, "fix cgst");
  assert.equal(ok.posts[0].body.cgst_credit_used, 20100);
  assert.equal("period_end" in ok.posts[0].body, false, "the period is in the URL, extra fields are forbidden");
  assert.match(ok.confirms[0], /fix cgst/);
  assert.match(ok.confirms[0], /200\.00/);
  assert.match(ok.confirms[0], /201\.00/);
});

test("correction lost response uses the Set-offs warning", async () => {
  const ctx = build({ failNextPost: true, setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": {
    igst_credit_used: "0", cgst_credit_used: "201.00", sgst_credit_used: "400.00", payable_igst: "0", payable_cgst: "300.00", payable_sgst: "400.00", reason: "r" } } });
  await open(ctx);
  await submit(ctx, "#gst-co-form");
  assert.equal(ctx.getElement("#gst-notice").textContent, "Could not confirm. Check Set-offs before posting again.");
});

test("payment: posts paise amount, mode and trimmed challan; omits an empty challan; confirmation says dated today", async () => {
  const ctx = build({ forms: { "gst-pay-form": payForm({ challan_reference: " CPIN123 " }) } });
  await open(ctx);
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.posts[0].url, "/api/gst/payments");
  assert.deepEqual(ctx.posts[0].body, { amount: 125050, mode: "upi", challan_reference: "CPIN123" });
  assert.match(ctx.confirms[0], /today/i);
  assert.match(ctx.confirms[0], /1,250\.50/);
  assert.match(ctx.confirms[0], /UPI/);
  assert.match(ctx.confirms[0], /CPIN123/);
  const bare = build({ forms: { "gst-pay-form": payForm() } });
  await open(bare);
  await submit(bare, "#gst-pay-form");
  assert.equal("challan_reference" in bare.posts[0].body, false);
});

test("payment: bad amount, bad mode or long challan are refused before any request", async () => {
  for (const over of [{ amount: "" }, { amount: "0" }, { amount: "abc" }, { amount: "1000000001" }, { mode: "cheque" }, { challan_reference: "x".repeat(101) }]) {
    const ctx = build({ forms: { "gst-pay-form": payForm(over) } });
    await open(ctx);
    await submit(ctx, "#gst-pay-form");
    assert.equal(ctx.posts.length, 0, JSON.stringify(over));
    assert.equal(ctx.confirms.length, 0, JSON.stringify(over));
  }
});

test("payment lost response says to check GST payments", async () => {
  const ctx = build({ failNextPost: true, forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.getElement("#gst-notice").textContent, "Could not confirm. Check GST payments before posting again.");
});

test("history tables escape server text and show the figures", async () => {
  const ctx = build({
    setoffs: [{ ...SETOFF("2026-11-30"), journal_no: "<img src=x onerror=1>" }],
    payments: [{ payment_no: "GP-1", payment_date: "2026-11-26", amount: 250000, mode: "bank", challan_reference: "<script>x</script>", journal_no: "JE" }],
  });
  await open(ctx);
  const so = ctx.getElement("#gst-so-rows").innerHTML, pay = ctx.getElement("#gst-pay-rows").innerHTML;
  assert.doesNotMatch(so, /<img/);
  assert.match(so, /2026-11-30/);
  assert.doesNotMatch(pay, /<script>/);
  assert.match(pay, /GP-1/);
  assert.match(pay, /2,500\.00/);
});

test("the screen is wired into the page, the nav label and the cache tokens", () => {
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  const app = fs.readFileSync(path.join(frontend, "app.js"), "utf8");
  assert.match(html, /data-view="gst"[^>]*id="gst-nav"|id="gst-nav"[^>]*data-view="gst"/);
  assert.match(html, /id="gst-view"/);
  assert.match(html, /<script src="\/gst\.js\?v=[^"]+"/);
  const appScript = html.match(/<script src="\/app\.js\?v=([^"]+)"/);
  assert.ok(appScript);
  assert.equal(appScript[1], "sales-return-credit-20261216");
  assert.match(app, /gst:"GST"/);
  assert.match(app, /if\(v==="gst"&&window\.loadGstView\)window\.loadGstView\(\)/);
  assert.match(html, /\(100 paise = ₹1\)/);
  const ids = [...html.matchAll(/ id="(gst-[a-z_-]+)"/g)].map((m) => m[1]);
  for (const id of ["gst-nav", "gst-view", "gst-notice", "gst-refresh", "gst-wk-form", "gst-wk-type", "gst-wk-key", "gst-wk-result", "gst-so-form", "gst-so-submit",
    "gst-so-rows", "gst-so-count", "gst-co-panel", "gst-co-form", "gst-co-period", "gst-co-reason", "gst-co-submit", "gst-pay-form", "gst-pay-submit", "gst-pay-rows", "gst-pay-count"])
    assert.ok(ids.includes(id), `index.html is missing #${id}`);
  for (const k of KEYS) for (const pre of ["gst-so", "gst-co"]) assert.ok(ids.includes(`${pre}-${k}`), `index.html is missing #${pre}-${k}`);
  assert.equal(new Set(ids).size, ids.length, "duplicate gst ids");
});

test("a key left by a lost response is not reused later for the same body (audit finding 1)", async () => {
  const ctx = build({ failNextPost: true, forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  await submit(ctx, "#gst-pay-form");                                  // body B: response lost, key stays pending
  ctx.forms["gst-pay-form"] = payForm({ amount: "999" });
  await submit(ctx, "#gst-pay-form");                                  // body C succeeds
  ctx.forms["gst-pay-form"] = payForm();
  await submit(ctx, "#gst-pay-form");                                  // body B again, as a new posting
  const keys = ctx.posts.map((q) => q.headers["Idempotency-Key"]);
  assert.equal(keys.length, 3);
  assert.equal(new Set(keys).size, 3, "B-again must not reuse the lost attempt's key: " + keys.join(","));
});

test("correction: a changed latest set-off is caught before confirmation, nothing posts, the form is refreshed (audit finding 3)", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2)] });
  await open(ctx);
  ctx.forms["gst-co-form"] = { igst_credit_used: "0", cgst_credit_used: "201.00", sgst_credit_used: "400.00", payable_igst: "0", payable_cgst: "300.00", payable_sgst: "400.00", reason: "fix" };
  ctx.state.setoffs = [{ ...SETOFF("2026-11-30", 2), cgst_credit_used: 30000, sgst_credit_used: 30000, corrections: 1 }];   // someone else corrected it
  await submit(ctx, "#gst-co-form");
  assert.equal(ctx.posts.length, 0);
  assert.equal(ctx.confirms.length, 0);
  assert.match(ctx.getElement("#gst-notice").textContent, /changed since this form was filled/);
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "300.00", "form re-prefilled from the new latest");
  assert.equal(ctx.getElement("#gst-co-submit").disabled, false);
});

test("correction: an unchanged baseline passes the re-check and keeps the user's edits across a reload", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2)] });
  await open(ctx);
  ctx.getElement("#gst-co-cgst_credit_used").value = "201.00";      // user edit
  ctx.window.loadGstView();                                          // refresh with no server change
  await settle();
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "201.00", "edit kept");
  ctx.forms["gst-co-form"] = { igst_credit_used: "0", cgst_credit_used: "201.00", sgst_credit_used: "400.00", payable_igst: "0", payable_cgst: "300.00", payable_sgst: "400.00", reason: "fix" };
  await submit(ctx, "#gst-co-form");
  assert.equal(ctx.posts.length, 1);
});

test("a refused request (not a lost response) does not claim the result is unknown", async () => {
  const ctx = build({ postStatus: 409, postDetail: "Refused", forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  const before = ctx.gets.filter((u) => u.startsWith("/api/gst/payments")).length;
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.getElement("#gst-notice").textContent, "Refused");
  assert.equal(ctx.gets.filter((u) => u.startsWith("/api/gst/payments")).length, before);
});

test("exactly ₹1,000,000,000.00 is accepted and one paise more is refused", async () => {
  const ok = build({ forms: { "gst-pay-form": payForm({ amount: "1000000000.00" }) } });
  await open(ok);
  await submit(ok, "#gst-pay-form");
  assert.equal(ok.posts.length, 1);
  assert.equal(ok.posts[0].body.amount, 100000000000);
  const over = build({ forms: { "gst-pay-form": payForm({ amount: "1000000000.01" }) } });
  await open(over);
  await submit(over, "#gst-pay-form");
  assert.equal(over.posts.length, 0);
});

test("buttons are disabled while a request is in flight and re-enabled after", async () => {
  const ctx = build({ forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  const pending = submit(ctx, "#gst-pay-form");
  for (const id of ["#gst-so-submit", "#gst-co-submit", "#gst-pay-submit"]) assert.equal(ctx.getElement(id).disabled, true, id);
  await pending;
  for (const id of ["#gst-so-submit", "#gst-co-submit", "#gst-pay-submit"]) assert.equal(ctx.getElement(id).disabled, false, id);
});

test("the workings request URL-encodes the type and period", async () => {
  const ctx = build();
  await open(ctx);
  ctx.forms["gst-wk-form"] = { period_type: "quarter", period_key: "2026-27-Q3&x=1" };
  await submit(ctx, "#gst-wk-form");
  assert.ok(ctx.gets.includes("/api/reports/gst-workings?period_type=quarter&period_key=2026-27-Q3%26x%3D1"));
});

test("every server string in the workings output is escaped", async () => {
  const evil = "<img src=x onerror=1>";
  const ctx = build({ workings: { ...WORKINGS, warnings: [{ message: evil }], readiness_reasons: [evil], opening: { status: evil },
    counts: { [evil]: 1 }, data_gaps: { [evil]: 1 }, ledger_bridge: [{ ...WORKINGS.ledger_bridge[0], account_code: evil }],
    exceptions: [{ type: evil, document_ref: evil, account_code: evil, head: evil, difference_paise: 1 }],
    unclassified_movements: [{ source_type: evil, source_ref: evil, journal_entry_date: evil, account_code: evil, net_paise: 1 }] } });
  await open(ctx);
  ctx.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(ctx, "#gst-wk-form");
  assert.doesNotMatch(ctx.getElement("#gst-wk-result").innerHTML, /<img/);
});

test("workings show the report's own caveat labels, escaped", async () => {
  const ctx = build();
  await open(ctx);
  ctx.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(ctx, "#gst-wk-form");
  const html = ctx.getElement("#gst-wk-result").innerHTML;
  assert.match(html, /do not cover/);
  assert.match(html, /eligibility not assessed/);
  assert.match(html, /uses current customer master not sale time snapshot/);
  const evil = build({ workings: { ...WORKINGS, labels: { "<b>k</b>": "<i>v</i>" } } });
  await open(evil);
  evil.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(evil, "#gst-wk-form");
  assert.doesNotMatch(evil.getElement("#gst-wk-result").innerHTML, /<b>k|<i>v/);
});

// ---------- re-audit additions ----------
const coForm = (over = {}) => ({ igst_credit_used: "0", cgst_credit_used: "201.00", sgst_credit_used: "400.00", payable_igst: "0",
  payable_cgst: "300.00", payable_sgst: "400.00", reason: "fix", ...over });
const gate = () => { let release; const wait = new Promise((resolve) => { release = resolve; }); return { wait, release }; };

test("correction: a Refresh clicked during the re-check cannot move the baseline; nothing is confirmed or posted (audit R1)", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": coForm() } });
  await open(ctx);
  const g = gate();
  let armed = true;
  ctx.hooks.fetch = async (url, o) => { if (armed && url === "/api/gst/setoffs" && !o.method) { armed = false; await g.wait; } return null; };
  const pending = submit(ctx, "#gst-co-form");
  await settle();
  ctx.state.setoffs = [{ ...SETOFF("2026-11-30", 2), cgst_credit_used: 30000, sgst_credit_used: 30000, corrections: 1 }];
  ctx.listeners.get("#gst-refresh:click")();
  await settle();
  g.release();
  await pending; await settle();
  assert.equal(ctx.posts.length, 0);
  assert.equal(ctx.confirms.length, 0);
  assert.match(ctx.getElement("#gst-notice").textContent, /changed since this form was filled/);
  assert.equal(ctx.getElement("#gst-co-submit").disabled, false);
});

test("the Refresh button is disabled while a post is in flight and enabled after", async () => {
  const ctx = build({ forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  const pending = submit(ctx, "#gst-pay-form");
  assert.equal(ctx.getElement("#gst-refresh").disabled, true);
  await pending;
  assert.equal(ctx.getElement("#gst-refresh").disabled, false);
});

test("replay notice survives a history read that finishes right after the POST (audit R2)", async () => {
  const ctx = build({ forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  const post = gate(), read = gate();
  ctx.hooks.fetch = async (url, o) => {
    if (o.method === "POST") return { ok: true, status: 200, headers: { get: () => "true" }, json: async () => { await post.wait; return { payment_no: "GP-1", amount: 1 }; } };
    if (url.startsWith("/api/gst/setoffs")) return { ok: true, status: 200, json: async () => { await read.wait; return []; } };
    return null;
  };
  const pending = submit(ctx, "#gst-pay-form");
  await settle();
  ctx.listeners.get("#gst-refresh:click")();     // the button is disabled in the page; calling the handler stands for any other history read
  await settle();                                // the history read is now waiting on its body, like the POST
  post.release(); read.release();
  await pending; await settle();
  assert.match(ctx.getElement("#gst-notice").textContent, /Already posted earlier, nothing new was posted/);
});

test("a replay is recognised from the Idempotent-Replay header alone, and a 201 without it is not one", async () => {
  const header = build({ forms: { "gst-pay-form": payForm() } });
  await open(header);
  header.hooks.fetch = async (url, o) => o.method === "POST"
    ? { ok: true, status: 201, headers: { get: (n) => (n === "Idempotent-Replay" ? "true" : null) }, json: async () => ({ payment_no: "GP-1", amount: 1 }) } : null;
  await submit(header, "#gst-pay-form");
  assert.match(header.getElement("#gst-notice").textContent, /Already posted earlier/);
  const plain = build({ forms: { "gst-pay-form": payForm() } });
  await open(plain);
  plain.hooks.fetch = async (url, o) => o.method === "POST"
    ? { ok: true, status: 201, headers: { get: () => null }, json: async () => ({ payment_no: "GP-1", amount: 1 }) } : null;
  await submit(plain, "#gst-pay-form");
  assert.doesNotMatch(plain.getElement("#gst-notice").textContent, /Already posted/);
});

test("correction: a failed re-check shows the real error, posts nothing, and re-enables the buttons", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": coForm() } });
  await open(ctx);
  ctx.hooks.fetch = async (url, o) => { if (url === "/api/gst/setoffs" && !o.method) throw new Error("offline"); return null; };
  await submit(ctx, "#gst-co-form");
  assert.equal(ctx.getElement("#gst-notice").textContent, "offline");
  assert.equal(ctx.posts.length, 0);
  assert.equal(ctx.confirms.length, 0);
  for (const id of ["#gst-so-submit", "#gst-co-submit", "#gst-pay-submit"]) assert.equal(ctx.getElement(id).disabled, false, id);
});

test("correction: cancelling the confirmation posts nothing, and an emptied set-off list posts nothing", async () => {
  const cancel = build({ confirmAnswer: false, setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": coForm() } });
  await open(cancel);
  await submit(cancel, "#gst-co-form");
  assert.equal(cancel.confirms.length, 1);
  assert.equal(cancel.posts.length, 0);
  const empty = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": coForm() } });
  await open(empty);
  empty.state.setoffs = [];
  await submit(empty, "#gst-co-form");
  assert.equal(empty.posts.length, 0);
  assert.equal(empty.confirms.length, 0);
  assert.equal(empty.getElement("#gst-co-panel").hidden, true);
});

test("payment: cancelling the confirmation posts nothing; confirming afterwards posts", async () => {
  const ctx = build({ confirmAnswer: false, forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.confirms.length, 1);
  assert.equal(ctx.posts.length, 0);
  ctx.window.confirm = () => true;      // the screen reads window.confirm at call time
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.posts.length, 1);
});

test("a 5xx on a POST is treated as an unknown outcome: history reloads, warning shown, unchanged retry reuses the key", async () => {
  const ctx = build({ postStatus: 504, forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  const before = ctx.gets.filter((u) => u.startsWith("/api/gst/payments")).length;
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.getElement("#gst-notice").textContent, "Could not confirm. Check GST payments before posting again.");
  assert.equal(ctx.gets.filter((u) => u.startsWith("/api/gst/payments")).length, before + 1);
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.posts[0].headers["Idempotency-Key"], ctx.posts[1].headers["Idempotency-Key"]);
});

test("known limitation: after a lost response, the same body entered again reuses the key (server replays it)", async () => {
  const ctx = build({ failNextPost: true, forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  await submit(ctx, "#gst-pay-form");
  await submit(ctx, "#gst-pay-form");
  assert.equal(ctx.posts[0].headers["Idempotency-Key"], ctx.posts[1].headers["Idempotency-Key"]);
});

test("server error text is escaped in the workings error, the set-off load error and key/value pairs", async () => {
  const evil = "<img src=x onerror=1>";
  const wk = build({ workings422: true });
  await open(wk);
  wk.hooks.fetch = async (url) => (url.startsWith("/api/reports/gst-workings") ? { ok: false, status: 422, json: async () => ({ detail: evil }) } : null);
  wk.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(wk, "#gst-wk-form");
  assert.doesNotMatch(wk.getElement("#gst-wk-result").innerHTML, /<img/);
  const so = build();
  so.hooks.fetch = async (url, o) => (url === "/api/gst/setoffs" && !o.method ? { ok: false, status: 500, json: async () => ({ detail: evil }) } : null);
  await open(so);
  assert.doesNotMatch(so.getElement("#gst-so-rows").innerHTML, /<img/);
  assert.match(so.getElement("#gst-so-rows").innerHTML, /&lt;img/);
  const pairs = build({ workings: { ...WORKINGS, counts: { posted_sales: evil }, data_gaps: { missing_hsn_lines: evil }, opening: { status: "unresolved", balances_by_account: { "1201": evil } } } });
  await open(pairs);
  pairs.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(pairs, "#gst-wk-form");
  assert.doesNotMatch(pairs.getElement("#gst-wk-result").innerHTML, /<img/);
});

// ---------- backlog: stale responses, hostile text, header alignment ----------
const reply = (data) => ({ ok: true, status: 200, json: async () => data });
const failure = (status, detail) => ({ ok: false, status, json: async () => ({ detail }) });
const refresh = (ctx) => ctx.listeners.get("#gst-refresh:click")();
// The first matching GET waits on `held` and then answers with `response`; every later GET falls through to the mock's current state.
function slowFirst(ctx, matches, held, response) {
  let calls = 0;
  ctx.hooks.fetch = async (url, o) => {
    if (o.method || !matches(url)) return null;
    calls += 1;
    if (calls === 1) { await held.wait; return response; }
    return null;
  };
}
const isSetoffs = (url) => url === "/api/gst/setoffs";
const isPayments = (url) => url.startsWith("/api/gst/payments");
const isWorkings = (url) => url.startsWith("/api/reports/gst-workings");
const PAY = (no, date, amount) => ({ payment_no: no, payment_date: date, amount, mode: "cash", challan_reference: "", journal_no: "JE" });

test("stale set-off history: a slow older response after a newer one changes neither the table nor the correction form (backlog 1a)", async () => {
  const OLDER = [SETOFF("2026-10-31", 1)];
  const NEWER = [SETOFF("2026-11-30", 2), SETOFF("2026-10-31", 1)];
  const ctx = build({ setoffs: NEWER });
  await open(ctx);
  const held = gate();
  slowFirst(ctx, isSetoffs, held, reply(OLDER));
  refresh(ctx); await settle();                       // older request, slow
  refresh(ctx); await settle();                       // newer request, answers first
  ctx.getElement("#gst-co-cgst_credit_used").value = "250.00";   // the user edits after the newer data arrived
  ctx.getElement("#gst-co-reason").value = "typed";
  const rows = ctx.getElement("#gst-so-rows").innerHTML;
  held.release(); await settle();                     // the stale answer arrives now
  assert.equal(ctx.getElement("#gst-so-rows").innerHTML, rows, "table unchanged");
  assert.equal(ctx.getElement("#gst-so-count").textContent, "2 set-offs");
  assert.equal(ctx.getElement("#gst-co-period").textContent, "2026-11-30");
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "250.00", "user edit kept");
  assert.equal(ctx.getElement("#gst-co-reason").value, "typed", "reason kept");
  assert.equal(ctx.getElement("#gst-co-panel").hidden, false);
});

test("stale payments history: a slow older response after a newer one does not change the table (backlog 1b)", async () => {
  const NEWER = [PAY("GP-2", "2026-11-27", 200000), PAY("GP-1", "2026-11-20", 100000)];
  const ctx = build({ payments: NEWER });
  await open(ctx);
  const held = gate();
  slowFirst(ctx, isPayments, held, reply([PAY("GP-1", "2026-11-20", 100000)]));
  refresh(ctx); await settle();
  refresh(ctx); await settle();
  const rows = ctx.getElement("#gst-pay-rows").innerHTML;
  assert.match(rows, /GP-2/);
  held.release(); await settle();
  assert.equal(ctx.getElement("#gst-pay-rows").innerHTML, rows, "table unchanged");
  assert.equal(ctx.getElement("#gst-pay-count").textContent, "2 payments");
});

test("stale workings: a slow older report after a newer one does not replace it (backlog 1b)", async () => {
  const stale = { ...WORKINGS, start_date: "2026-10-01", end_date: "2026-10-31", ledger_bridge: [{ ...WORKINGS.ledger_bridge[0], credit_paise: 99999 }] };
  const ctx = build();
  await open(ctx);
  const held = gate();
  slowFirst(ctx, isWorkings, held, reply(stale));
  ctx.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-10" };
  const first = submit(ctx, "#gst-wk-form"); await settle();
  ctx.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(ctx, "#gst-wk-form");
  const html = ctx.getElement("#gst-wk-result").innerHTML;
  assert.match(html, /2026-11-01 to 2026-11-30/);
  held.release(); await first; await settle();
  assert.equal(ctx.getElement("#gst-wk-result").innerHTML, html, "report unchanged");
  assert.doesNotMatch(ctx.getElement("#gst-wk-result").innerHTML, /2026-10-01|999\.99/);
});

test("a stale error is discarded silently too: it does not replace newer data (backlog 1)", async () => {
  const so = build({ setoffs: [SETOFF("2026-11-30", 2)] });
  await open(so);
  const g1 = gate();
  slowFirst(so, isSetoffs, g1, failure(500, "Old failure"));
  refresh(so); await settle(); refresh(so); await settle();
  const soRows = so.getElement("#gst-so-rows").innerHTML;
  g1.release(); await settle();
  assert.equal(so.getElement("#gst-so-rows").innerHTML, soRows);
  assert.doesNotMatch(so.getElement("#gst-so-rows").innerHTML, /Old failure/);
  const pay = build({ payments: [PAY("GP-1", "2026-11-20", 100000)] });
  await open(pay);
  const g2 = gate();
  slowFirst(pay, isPayments, g2, failure(500, "Old failure"));
  refresh(pay); await settle(); refresh(pay); await settle();
  const payRows = pay.getElement("#gst-pay-rows").innerHTML;
  g2.release(); await settle();
  assert.equal(pay.getElement("#gst-pay-rows").innerHTML, payRows);
  assert.doesNotMatch(pay.getElement("#gst-pay-rows").innerHTML, /Old failure/);
  const wk = build();
  await open(wk);
  const g3 = gate();
  slowFirst(wk, isWorkings, g3, failure(422, "Old failure"));
  wk.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-10" };
  const first = submit(wk, "#gst-wk-form"); await settle();
  wk.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(wk, "#gst-wk-form");
  const html = wk.getElement("#gst-wk-result").innerHTML;
  g3.release(); await first; await settle();
  assert.equal(wk.getElement("#gst-wk-result").innerHTML, html);
  assert.doesNotMatch(wk.getElement("#gst-wk-result").innerHTML, /Old failure/);
});

test("a stale set-off response arriving during a correction post changes neither the confirm text, the posted body nor the form (backlog 1c)", async () => {
  const OLDER = [SETOFF("2026-10-31", 1)];
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2), SETOFF("2026-10-31", 1)], forms: { "gst-co-form": coForm() } });
  await open(ctx);
  const staleGate = gate(), postGate = gate();
  let loads = 0;
  ctx.hooks.fetch = async (url, o) => {
    if (o.method === "POST") { await postGate.wait; return null; }        // hold the POST, then let the mock record and answer it
    if (isSetoffs(url)) { loads += 1; if (loads === 1) { await staleGate.wait; return reply(OLDER); } }
    return null;
  };
  refresh(ctx); await settle();                         // older history request, slow
  refresh(ctx); await settle();                         // newer history request, applied
  ctx.getElement("#gst-co-cgst_credit_used").value = "201.00";
  ctx.getElement("#gst-co-reason").value = "fix";
  const pending = submit(ctx, "#gst-co-form");          // preflight passes, confirm is shown, the POST is now in flight
  await settle();
  assert.equal(ctx.confirms.length, 1);
  assert.equal(ctx.posts.length, 0, "the POST is still held");
  const rows = ctx.getElement("#gst-so-rows").innerHTML;
  staleGate.release(); await settle();                  // the stale response arrives during the post
  assert.equal(ctx.getElement("#gst-so-rows").innerHTML, rows, "table unchanged");
  assert.equal(ctx.getElement("#gst-co-period").textContent, "2026-11-30", "form period unchanged");
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "201.00", "form value unchanged");
  assert.equal(ctx.getElement("#gst-co-reason").value, "fix", "reason unchanged");
  postGate.release(); await pending; await settle();
  assert.equal(ctx.posts.length, 1);
  assert.equal(ctx.posts[0].url, "/api/gst/setoffs/2026-11-30/corrections");
  assert.deepEqual(ctx.posts[0].body, { igst_credit_used: 0, cgst_credit_used: 20100, sgst_credit_used: 40000, payable_igst: 0, payable_cgst: 30000, payable_sgst: 40000, reason: "fix" });
  assert.match(ctx.confirms[0], /Correct the set-off for 2026-11-30\?\nPREVIOUS\n/);
  assert.match(ctx.confirms[0], /CGST credit used: .*200\.00/);
  assert.match(ctx.confirms[0], /NEW\n[\s\S]*CGST credit used: .*201\.00/);
});

test("a stale payments response arriving during a payment post changes neither the confirm text, the posted body nor the table (backlog 1c)", async () => {
  const NEWER = [PAY("GP-2", "2026-11-27", 200000), PAY("GP-1", "2026-11-20", 100000)];
  const ctx = build({ payments: NEWER, forms: { "gst-pay-form": payForm() } });
  await open(ctx);
  const staleGate = gate(), postGate = gate();
  let loads = 0;
  ctx.hooks.fetch = async (url, o) => {
    if (o.method === "POST") { await postGate.wait; return null; }
    if (isPayments(url)) { loads += 1; if (loads === 1) { await staleGate.wait; return reply([PAY("GP-1", "2026-11-20", 100000)]); } }
    return null;
  };
  refresh(ctx); await settle(); refresh(ctx); await settle();
  const pending = submit(ctx, "#gst-pay-form"); await settle();
  assert.equal(ctx.confirms.length, 1);
  const rows = ctx.getElement("#gst-pay-rows").innerHTML;
  staleGate.release(); await settle();
  assert.equal(ctx.getElement("#gst-pay-rows").innerHTML, rows, "table unchanged during the post");
  postGate.release(); await pending; await settle();
  assert.equal(ctx.posts.length, 1);
  assert.deepEqual(ctx.posts[0].body, { amount: 125050, mode: "upi" });
  assert.match(ctx.confirms[0], /1,250\.50/);
  assert.match(ctx.confirms[0], /UPI/);
});

// Each hostile test makes exactly one field hostile, so dropping esc on that one sink is caught.
const EVIL = "<img src=x onerror=1>", EVIL_ESC = "&lt;img src=x onerror=1&gt;";
const assertEscaped = (html, escaped, label) => {
  assert.doesNotMatch(html, /<img/i, `${label}: raw tag present`);
  assert.ok(html.includes(escaped), `${label}: escaped form missing`);
};

test("workings: hostile report dates, generated time, status and readiness text are escaped (backlog 2)", async () => {
  for (const field of ["start_date", "end_date", "generated_at_ist", "report_status", "filing_readiness"]) {
    const ctx = build({ workings: { ...WORKINGS, [field]: EVIL } });
    await open(ctx);
    ctx.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
    await submit(ctx, "#gst-wk-form");
    assertEscaped(ctx.getElement("#gst-wk-result").innerHTML, EVIL_ESC, field);
  }
});

test("set-off history: hostile period_end and corrections are escaped (backlog 2)", async () => {
  for (const field of ["period_end", "corrections"]) {
    const ctx = build({ setoffs: [{ ...SETOFF("2026-11-30"), [field]: EVIL }] });
    await open(ctx);
    assertEscaped(ctx.getElement("#gst-so-rows").innerHTML, EVIL_ESC, field);
  }
});

test("payment history: hostile payment_no, payment_date and mode are escaped (backlog 2)", async () => {
  for (const [field, escaped] of [["payment_no", EVIL_ESC], ["payment_date", EVIL_ESC], ["mode", "&lt;IMG SRC=X ONERROR=1&gt;"]]) {
    const ctx = build({ payments: [{ ...PAY("GP-1", "2026-11-26", 250000), [field]: EVIL }] });
    await open(ctx);
    assertEscaped(ctx.getElement("#gst-pay-rows").innerHTML, escaped, field);
  }
});

test("payments-load error message is escaped (backlog 2)", async () => {
  const ctx = build();
  ctx.hooks.fetch = async (url, o) => (isPayments(url) && !o.method ? failure(500, EVIL) : null);
  await open(ctx);
  assertEscaped(ctx.getElement("#gst-pay-rows").innerHTML, EVIL_ESC, "payments load error");
});

test("workings tables: every th above a td.amount column carries the amount class, including DIFFERENCE and NET (backlog 4)", async () => {
  const ctx = build();
  await open(ctx);
  ctx.forms["gst-wk-form"] = { period_type: "month", period_key: "2026-11" };
  await submit(ctx, "#gst-wk-form");
  const html = ctx.getElement("#gst-wk-result").innerHTML;
  const tables = html.match(/<table[\s\S]*?<\/table>/g) || [];
  assert.equal(tables.length, 5, "counts, data gaps, ledger bridge, exceptions, unclassified movements");
  const amountHeaders = [];
  for (const t of tables) {
    const heads = [...t.matchAll(/<th([^>]*)>([\s\S]*?)<\/th>/g)].map((m) => ({ text: m[2], amount: /class="amount"/.test(m[1]) }));
    const rows = [...t.match(/<tbody>([\s\S]*?)<\/tbody>/)[1].matchAll(/<tr>([\s\S]*?)<\/tr>/g)]
      .map((r) => [...r[1].matchAll(/<td([^>]*)>/g)].map((c) => /class="amount"/.test(c[1])));
    assert.ok(rows.length > 0, "every table has a data row in this fixture");
    heads.forEach((h, i) => {
      if (rows.some((cells) => cells[i])) { assert.ok(h.amount, `header ${h.text} sits above a td.amount column but lacks the amount class`); amountHeaders.push(h.text); }
    });
  }
  for (const name of ["COUNT", "OPENING", "DEBIT", "CREDIT", "CLOSING", "DIFFERENCE", "NET"]) assert.ok(amountHeaders.includes(name), `${name} was not exercised`);
});

// ---------- follow-up: the correction preflight's own history read takes part in the sequence (audit note E2) ----------
test("an older loader answering after the preflight, during the post, does not revert the table or the form (E2)", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2), SETOFF("2026-10-31", 1)], forms: { "gst-co-form": coForm() } });
  await open(ctx);
  const staleGate = gate(), postGate = gate();
  let loads = 0;
  ctx.hooks.fetch = async (url, o) => {
    if (o.method === "POST") { await postGate.wait; return null; }
    if (isSetoffs(url)) { loads += 1; if (loads === 1) { await staleGate.wait; return reply([SETOFF("2026-10-31", 1)]); } }
    return null;
  };
  refresh(ctx); await settle();                         // older loader, slow; no newer loader is started
  ctx.getElement("#gst-co-cgst_credit_used").value = "201.00";
  ctx.getElement("#gst-co-reason").value = "fix";
  const pending = submit(ctx, "#gst-co-form");          // the preflight reads newer data, confirm shows, the POST is held
  await settle();
  assert.equal(ctx.confirms.length, 1);
  const rows = ctx.getElement("#gst-so-rows").innerHTML;
  staleGate.release(); await settle();
  assert.equal(ctx.getElement("#gst-so-rows").innerHTML, rows, "table unchanged");
  assert.equal(ctx.getElement("#gst-so-count").textContent, "2 set-offs");
  assert.equal(ctx.getElement("#gst-co-period").textContent, "2026-11-30");
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "201.00", "user edit kept");
  assert.equal(ctx.getElement("#gst-co-reason").value, "fix");
  postGate.release(); await pending; await settle();
  assert.equal(ctx.posts.length, 1);
  assert.equal(ctx.posts[0].url, "/api/gst/setoffs/2026-11-30/corrections");
  assert.equal(ctx.posts[0].body.cgst_credit_used, 20100);
});

test("an older loader answering after a refused preflight does not undo the refreshed form (E2)", async () => {
  const ctx = build({ setoffs: [SETOFF("2026-11-30", 2)], forms: { "gst-co-form": coForm() } });
  await open(ctx);
  const staleGate = gate();
  let loads = 0;
  const original = [SETOFF("2026-11-30", 2)];
  ctx.hooks.fetch = async (url, o) => {
    if (!o.method && isSetoffs(url)) { loads += 1; if (loads === 1) { await staleGate.wait; return reply(original); } }
    return null;
  };
  refresh(ctx); await settle();                         // older loader, slow, will answer with the original snapshot
  ctx.state.setoffs = [{ ...SETOFF("2026-11-30", 2), cgst_credit_used: 30000, sgst_credit_used: 30000, corrections: 1 }];   // corrected elsewhere
  await submit(ctx, "#gst-co-form");                    // the preflight refuses and refreshes the form
  assert.match(ctx.getElement("#gst-notice").textContent, /changed since this form was filled/);
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "300.00");
  assert.equal(ctx.posts.length, 0);
  staleGate.release(); await settle();
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "300.00", "form not reverted to the old snapshot");
  assert.match(ctx.getElement("#gst-so-rows").innerHTML, /corrected 1×/, "table not reverted");
});

test("a preflight answer that a newer loader has overtaken does not overwrite the newer table, and still decides from its own list (E2)", async () => {
  const BASE = [SETOFF("2026-11-30", 2)];
  const NEWER = [{ ...SETOFF("2026-11-30", 2), cgst_credit_used: 30000, sgst_credit_used: 30000, corrections: 1 }];
  const ctx = build({ confirmAnswer: false, setoffs: BASE, forms: { "gst-co-form": coForm() } });
  await open(ctx);
  const held = gate();
  let loads = 0;
  ctx.hooks.fetch = async (url, o) => {
    if (!o.method && isSetoffs(url)) { loads += 1; if (loads === 1) { await held.wait; return reply(BASE); } return reply(NEWER); }   // call 1 is the preflight
    return null;
  };
  const pending = submit(ctx, "#gst-co-form"); await settle();   // preflight in flight, slow
  refresh(ctx); await settle();                                   // a newer load answers first with the corrected data
  const rows = ctx.getElement("#gst-so-rows").innerHTML;
  assert.match(rows, /corrected 1×/);
  held.release(); await pending; await settle();                  // the preflight's older answer arrives; it matches the baseline
  assert.equal(ctx.getElement("#gst-so-rows").innerHTML, rows, "newer table kept");
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "300.00", "newer form kept");
  assert.equal(ctx.confirms.length, 1, "the unchanged baseline still passes the re-check, so the confirm is reached");
});

test("a refused preflight that a newer loader has overtaken does not refresh the form from its older answer, but still refuses (E2)", async () => {
  const BASE = [SETOFF("2026-11-30", 2)];
  const OLDER_ANSWER = [{ ...SETOFF("2026-11-30", 2), cgst_credit_used: 30000, corrections: 1 }];     // differs from the baseline: a refusal
  const NEWEST = [{ ...SETOFF("2026-11-30", 2), cgst_credit_used: 40000, corrections: 2 }];
  const ctx = build({ setoffs: BASE, forms: { "gst-co-form": coForm() } });
  await open(ctx);
  const held = gate();
  let loads = 0;
  ctx.hooks.fetch = async (url, o) => {
    if (!o.method && isSetoffs(url)) { loads += 1; if (loads === 1) { await held.wait; return reply(OLDER_ANSWER); } return reply(NEWEST); }   // call 1 is the preflight
    return null;
  };
  const pending = submit(ctx, "#gst-co-form"); await settle();
  refresh(ctx); await settle();
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "400.00");
  held.release(); await pending; await settle();
  assert.match(ctx.getElement("#gst-notice").textContent, /changed since this form was filled/);
  assert.equal(ctx.getElement("#gst-co-cgst_credit_used").value, "400.00", "form keeps the newest data");
  assert.match(ctx.getElement("#gst-so-rows").innerHTML, /corrected 2×/);
  assert.equal(ctx.posts.length, 0);
  assert.equal(ctx.confirms.length, 0);
});

// ---------- draft GSTR-1 JSON download ----------
const DRAFT_ATTS = {
  att_no_reverse_charge_supplies: "on", att_no_sez_or_deemed_export_supplies: "on", att_no_ecommerce_supplies: "on",
  att_no_differential_percent_supplies: "on", att_no_export_supplies: "on", att_no_cess_supplies: "on", aato_band: "up_to_5cr",
};

test("draft preview: posts period + attestations, unlocks download, downloads the DRAFT-labelled file", async () => {
  const ctx = build({ forms: { "gst-draft-form": { ...DRAFT_ATTS } } });
  await open(ctx);
  ctx.getElement("#gst-wk-type").value = "month";
  ctx.getElement("#gst-wk-key").value = "2026-12";
  await submit(ctx, "#gst-draft-form");
  const post = ctx.posts.find((p) => p.url === "/api/gst/gstr1-preview");
  assert.ok(post, "preview endpoint was posted");
  assert.deepEqual(post.body, {
    period_type: "month", period_key: "2026-12",
    attestations: {
      no_reverse_charge_supplies: true, no_sez_or_deemed_export_supplies: true, no_ecommerce_supplies: true,
      no_differential_percent_supplies: true, no_export_supplies: true, no_cess_supplies: true, aato_band: "up_to_5cr",
    },
  });
  assert.equal(ctx.getElement("#gst-draft-download").disabled, false);
  assert.match(ctx.getElement("#gst-draft-result").innerHTML, /Preview ready/);
  assert.match(ctx.getElement("#gst-draft-result").innerHTML, /NOT READY TO FILE/);
  let revokeTimer = null;
  ctx.window.setTimeout = (fn, ms) => { revokeTimer = { fn, ms }; return 1; };
  await ctx.listeners.get("#gst-draft-download:click")();
  assert.equal(ctx.revokes.length, 0, "blob URL must not be revoked immediately");
  assert.equal(ctx.anchors[0].removed, false, "anchor must not be removed immediately");
  assert.ok(revokeTimer && revokeTimer.ms >= 30000, "cleanup is delayed");
  revokeTimer.fn();
  assert.equal(ctx.revokes.length, 1);
  assert.equal(ctx.anchors[0].removed, true);
  assert.equal(ctx.anchors.length, 1);
  assert.equal(ctx.anchors[0].download, "gstr1-DRAFT-122026-18TEST-NOT-UPLOAD-READY.json");
  assert.equal(ctx.anchors[0].clicked, true);
  assert.match(ctx.getElement("#gst-draft-result").innerHTML, /DRAFT ONLY/);
});

test("draft preview: blocker shows invoice/line + reclassify action, download stays locked, correction unlocks it", async () => {
  const ctx = build({ draftFail: true, forms: { "gst-draft-form": { ...DRAFT_ATTS } } });
  await open(ctx);
  ctx.getElement("#gst-wk-type").value = "month";
  ctx.getElement("#gst-wk-key").value = "2026-12";
  await submit(ctx, "#gst-draft-form");
  let html = ctx.getElement("#gst-draft-result").innerHTML;
  assert.match(html, /Correctable in app/);
  assert.match(html, /unresolved 0% line 7/);
  assert.match(html, /V4\/26-27\/000001/);
  assert.match(html, /gst-reclass-btn/);
  assert.match(html, /data-line-id="7"/);
  assert.equal(ctx.getElement("#gst-draft-download").disabled, true);
  assert.equal(ctx.anchors.length, 0);
  // Correct in-app via the existing audited reclassification workflow, then preview refreshes.
  ctx.getElement("#gst-reclass-class-7").value = "exempt";
  ctx.getElement("#gst-reclass-reason-7").value = "schedule check";
  ctx.getElement("#gst-reclass-confirm-7").checked = true;
  await ctx.listeners.get("#gst-draft-result:click")({ target: { className: "secondary gst-reclass-btn", dataset: { lineId: "7" } } });
  await settle(); await settle();
  const reclass = ctx.posts.find((p) => p.url === "/api/gst/reclassifications");
  assert.ok(reclass, "reclassification was posted");
  assert.deepEqual(reclass.body, { bill_line_ids: [7], new_class: "exempt", reason: "schedule check", confirm: true });
  assert.equal(ctx.getElement("#gst-draft-download").disabled, false);
  assert.match(ctx.getElement("#gst-draft-result").innerHTML, /Preview ready/);
});

test("draft preview: unticked attestations are sent as false (server refuses)", async () => {
  const ctx = build({ forms: { "gst-draft-form": { aato_band: "above_5cr" } } });
  await open(ctx);
  ctx.getElement("#gst-wk-type").value = "month";
  ctx.getElement("#gst-wk-key").value = "2026-12";
  await submit(ctx, "#gst-draft-form");
  const post = ctx.posts.find((p) => p.url === "/api/gst/gstr1-preview");
  assert.equal(post.body.attestations.no_cess_supplies, false);
  assert.equal(post.body.attestations.aato_band, "above_5cr");
});

test("draft preview: HSN blocker offers a draft correction, saving it refreshes preview + history and unlocks download", async () => {
  const ctx = build({ draftHsnBlocker: true, forms: { "gst-draft-form": { ...DRAFT_ATTS } } });
  await open(ctx);
  ctx.getElement("#gst-wk-type").value = "month";
  ctx.getElement("#gst-wk-key").value = "2026-12";
  await submit(ctx, "#gst-draft-form");
  let html = ctx.getElement("#gst-draft-result").innerHTML;
  assert.match(html, /Correctable in app/);
  assert.match(html, /HSN .* missing\/invalid/);
  assert.match(html, /gst-draftcorr-btn/);
  assert.match(html, /data-field="hsn"/);
  assert.equal(ctx.getElement("#gst-draft-download").disabled, true);
  ctx.getElement("#gst-draftcorr-value-hsn-7").value = "1702";
  ctx.getElement("#gst-draftcorr-reason-hsn-7").value = "schedule check";
  ctx.getElement("#gst-draftcorr-confirm-hsn-7").checked = true;
  await ctx.listeners.get("#gst-draft-result:click")({ target: { className: "secondary gst-draftcorr-btn", dataset: { lineId: "7", field: "hsn" } } });
  await settle(); await settle();
  const correction = ctx.posts.find((p) => p.url === "/api/gst/draft-corrections");
  assert.ok(correction, "draft correction was posted");
  assert.deepEqual(correction.body, { bill_line_id: 7, field: "hsn", new_value: "1702", reason: "schedule check" });
  html = ctx.getElement("#gst-draft-result").innerHTML;
  assert.match(html, /Preview ready/);
  assert.match(html, /Draft correction history/);
  assert.match(html, /1702/);
  assert.equal(ctx.getElement("#gst-draft-download").disabled, false);
});

test("draft preview: invalid buyer GSTIN offers an audited draft bill correction and unlocks download", async () => {
  const ctx = build({ draftGstinBlocker: true, forms: { "gst-draft-form": { ...DRAFT_ATTS } } });
  await open(ctx);
  ctx.getElement("#gst-wk-type").value = "month";
  ctx.getElement("#gst-wk-key").value = "2026-12";
  await submit(ctx, "#gst-draft-form");
  let html = ctx.getElement("#gst-draft-result").innerHTML;
  assert.match(html, /Correctable in app/);
  assert.match(html, /recipient GSTIN/);
  assert.match(html, /gst-draftbill-btn/);
  assert.match(html, /data-bill-id="9"/);
  assert.equal(ctx.getElement("#gst-draft-download").disabled, true);
  ctx.getElement("#gst-draftbill-value-recipient_gstin-9").value = "18GOODGSTIN1Z5";
  ctx.getElement("#gst-draftbill-reason-recipient_gstin-9").value = "invoice copy";
  ctx.getElement("#gst-draftbill-confirm-recipient_gstin-9").checked = true;
  await ctx.listeners.get("#gst-draft-result:click")({ target: { className: "secondary gst-draftbill-btn", dataset: { billId: "9", field: "recipient_gstin" } } });
  await settle(); await settle();
  const correction = ctx.posts.find((p) => p.url === "/api/gst/draft-bill-corrections");
  assert.ok(correction, "draft bill correction was posted");
  assert.deepEqual(correction.body, { bill_id: 9, field: "recipient_gstin", new_value: "18GOODGSTIN1Z5", reason: "invoice copy" });
  html = ctx.getElement("#gst-draft-result").innerHTML;
  assert.match(html, /Preview ready/);
  assert.match(html, /Draft correction history/);
  assert.match(html, /recipient_gstin/);
  assert.equal(ctx.getElement("#gst-draft-download").disabled, false);
});

test("the draft panel is wired into the page with labelled attestations and a bumped cache token", () => {
  const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
  assert.match(html, /id="gst-draft-form"/);
  assert.match(html, /id="gst-draft-preview"/);
  assert.match(html, /id="gst-draft-download" disabled/);
  assert.match(html, /Preview draft GSTR-1/);
  assert.match(html, /NOT READY TO FILE/);
  assert.match(html, /<script src="\/gst\.js\?v=gst-draftcorr2-20261215" defer><\/script>/);
  for (const key of ["no_reverse_charge_supplies", "no_sez_or_deemed_export_supplies", "no_ecommerce_supplies",
    "no_differential_percent_supplies", "no_export_supplies", "no_cess_supplies"])
    assert.ok(html.includes(`name="att_${key}"`), `missing attestation checkbox ${key}`);
});
