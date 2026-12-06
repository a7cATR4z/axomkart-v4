// Priority 1 / group 1: owner-facing Users screen. Written before the code: RED until frontend/users.js exists.
// Contract: users.js defines window.loadUsersView (GET /api/users/admin, render #users-rows), shows #users-nav only to the owner,
// and drives #user-create-form (name, role, pin, pin2) and #user-pin-form (user_id, pin, pin2). Row actions are delegated:
// [data-user-role] (select change), [data-user-unlock], [data-user-deactivate]. PINs are checked as six digits on screen, sent
// once, cleared from the form straight away, and never put in browser storage, notices or the page.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
const read = f => fs.readFileSync(path.join(frontend, f), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));
const PIN = "739205", PIN2 = "482916";

const ROWS = [
  { id: 1, name: "Asha", role: "owner", active: 1, has_pin: true, locked: false },
  { id: 2, name: "Ravi", role: "manager", active: 1, has_pin: true, locked: false },
  { id: 3, name: "Maya <b>M</b>", role: "cashier", active: 1, has_pin: false, locked: false },
  { id: 4, name: "Vik", role: "viewer", active: 1, has_pin: true, locked: true },
  { id: 5, name: "Gone", role: "cashier", active: 0, has_pin: true, locked: false },
];

function load({ me = { id: 1, name: "Asha", role: "owner" }, rows = ROWS, fail = {}, confirmAnswer = true } = {}) {
  const nodes = {}, listeners = {}, calls = [], confirms = [], storageTouched = [];
  const element = sel => ({
    sel, value: "", textContent: "", innerHTML: "", hidden: false, className: "", dataset: {}, disabled: false,
    addEventListener(type, fn) { listeners[sel + ":" + type] = fn; }, reset() { this.resetCalled = true; },
    elements: new Proxy({}, { get: (t, k) => (t[k] = t[k] || { value: "", name: String(k) }) }),
  });
  const document = {
    querySelector: sel => (nodes[sel] = nodes[sel] || element(sel)),
    querySelectorAll: () => [],
    addEventListener(type, fn) { listeners["document:" + type] = fn; },
  };
  const fetch = async (url, opt = {}) => {
    const method = opt.method || "GET";
    calls.push({ url, method, body: opt.body ? JSON.parse(opt.body) : undefined });
    const failure = fail[method + " " + url];
    if (failure) return { ok: false, status: failure.status, json: async () => ({ detail: failure.detail }) };
    if (method === "GET" && url === "/api/users/admin") return { ok: true, status: 200, json: async () => rows };
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };
  const trap = name => new Proxy({}, { get() { storageTouched.push(name); throw new Error(name + " must not be used"); } });
  const window = {
    axomUser: me, axomAuthReady: Promise.resolve(me), confirm: m => { confirms.push(m); return confirmAnswer; },
    localStorage: trap("localStorage"), sessionStorage: trap("sessionStorage"),
  };
  const context = { document, fetch, window, setTimeout: () => 0, clearTimeout() {}, console, JSON, Array, Object, String, Number, Promise };
  vm.runInNewContext(read("users.js"), context, { filename: "users.js" });
  const form = (sel, values) => { const f = document.querySelector(sel); Object.entries(values).forEach(([k, v]) => { f.elements[k].value = v; }); return f; };
  const submit = async sel => { await listeners[sel + ":submit"]({ preventDefault() {}, target: nodes[sel] }); await tick(); await tick(); };
  const click = async (selector, dataset) => {
    const hit = { dataset };
    await listeners["document:click"]({ target: { closest: s => (s === selector ? hit : null) } }); await tick(); await tick();
  };
  const changeRole = async (id, value, current) => {
    const select = { value, dataset: { userRole: String(id), current } };
    await listeners["document:change"]({ target: { closest: s => (s === "[data-user-role]" ? select : null), ...select } }); await tick(); await tick();
    return select;
  };
  return { window, nodes, listeners, calls, confirms, storageTouched, form, submit, click, changeRole, notice: () => nodes["#users-notice"].textContent,
    rows: () => nodes["#users-rows"].innerHTML, show: async () => { await window.loadUsersView(); await tick(); } };
}

const posts = ui => ui.calls.filter(c => c.method === "POST");

test("the Users nav shows for the owner only", async () => {
  for (const [role, hidden] of [["owner", false], ["manager", true], ["cashier", true], ["viewer", true]]) {
    const ui = load({ me: { id: 9, role } });
    await ui.window.axomAuthReady; await tick();
    assert.equal(ui.nodes["#users-nav"].hidden, hidden, role);
  }
});

test("loading the screen reads the owner-only list and renders every user with role and status", async () => {
  const ui = load();
  await ui.show();
  assert.deepEqual(ui.calls[0], { url: "/api/users/admin", method: "GET", body: undefined });
  const html = ui.rows();
  for (const name of ["Asha", "Ravi", "Vik", "Gone"]) assert.match(html, new RegExp(name));
  assert.match(html, /No PIN set/);
  assert.match(html, /Locked/);
  assert.match(html, /Inactive/);
});

test("names are escaped", async () => {
  const ui = load();
  await ui.show();
  assert.doesNotMatch(ui.rows(), /<b>M<\/b>/);
  assert.match(ui.rows(), /&lt;b&gt;M&lt;\/b&gt;/);
});

test("locked users get Unlock, active users get Deactivate, and inactive users get Reactivate", async () => {
  const ui = load();
  await ui.show();
  const rowOf = id => ui.rows().split("<tr").find(r => r.includes(`data-user-id="${id}"`)) || "";
  assert.match(rowOf(4), /data-user-unlock="4"/);
  assert.doesNotMatch(rowOf(2), /data-user-unlock/);
  assert.match(rowOf(2), /data-user-deactivate="2"/);
  assert.doesNotMatch(rowOf(5), /data-user-deactivate|data-user-unlock/);
  assert.match(rowOf(5), /data-user-reactivate="5"/);
});

test("the owner's own row has no role change and no Deactivate, so they cannot lock themselves out from here", async () => {
  const ui = load();
  await ui.show();
  const own = ui.rows().split("<tr").find(r => r.includes('data-user-id="1"'));
  assert.doesNotMatch(own, /data-user-role|data-user-deactivate/);
  assert.match(own, /You/);
});

test("the PIN form lists active users and names no PIN anywhere in the page", async () => {
  const ui = load();
  await ui.show();
  const options = ui.nodes["#user-pin-user"].innerHTML;
  assert.match(options, /value="2"/);
  assert.doesNotMatch(options, /value="5"/);                      // an inactive user cannot log in, so no PIN to set
});

test("create posts name and role, and a PIN only when one was typed; the PIN fields are cleared at once", async () => {
  const ui = load();
  await ui.show();
  const f = ui.form("#user-create-form", { name: " Asha Two ", role: "cashier", pin: PIN, pin2: PIN });
  await ui.submit("#user-create-form");
  assert.deepEqual(posts(ui)[0], { url: "/api/users", method: "POST", body: { name: "Asha Two", role: "cashier", pin: PIN } });
  assert.equal(f.elements.pin.value, "");
  assert.equal(f.elements.pin2.value, "");
  assert.match(ui.notice(), /Asha Two/);
  assert.equal(ui.notice().includes(PIN), false);
  assert.equal(ui.calls.filter(c => c.method === "GET").length, 2);          // the list reloaded
});

test("create without a PIN sends none and says the user cannot log in until the owner sets one", async () => {
  const ui = load();
  await ui.show();
  ui.form("#user-create-form", { name: "Asha Two", role: "viewer", pin: "", pin2: "" });
  await ui.submit("#user-create-form");
  assert.deepEqual(posts(ui)[0].body, { name: "Asha Two", role: "viewer" });
  assert.match(ui.notice(), /cannot log in until/i);
});

test("create refuses a blank name, a malformed PIN or two PINs that differ, before anything is sent", async () => {
  const ui = load();
  await ui.show();
  for (const [values, message] of [
    [{ name: "  ", role: "cashier", pin: "", pin2: "" }, /name/i],
    [{ name: "X", role: "cashier", pin: "12345", pin2: "12345" }, /6 digits/i],
    [{ name: "X", role: "cashier", pin: "12ab56", pin2: "12ab56" }, /6 digits/i],
    [{ name: "X", role: "cashier", pin: PIN, pin2: PIN2 }, /do not match/i],
  ]) {
    const f = ui.form("#user-create-form", values);
    await ui.submit("#user-create-form");
    assert.match(ui.notice(), message);
    assert.equal(f.elements.pin.value, "", "PIN cleared even when refused");
    assert.equal(f.elements.pin2.value, "");
  }
  assert.equal(posts(ui).length, 0);
});

test("the server's refusal is shown, and the PIN is still cleared", async () => {
  const ui = load({ fail: { "POST /api/users": { status: 409, detail: "A user with this name already exists." } } });
  await ui.show();
  const f = ui.form("#user-create-form", { name: "Ravi", role: "cashier", pin: PIN, pin2: PIN });
  await ui.submit("#user-create-form");
  assert.match(ui.notice(), /already exists/);
  assert.equal(f.elements.pin.value, "");
});

test("PIN reset posts to the user's pin route, clears the fields and says their sessions ended", async () => {
  const ui = load();
  await ui.show();
  const f = ui.form("#user-pin-form", { user_id: "3", pin: PIN2, pin2: PIN2 });
  await ui.submit("#user-pin-form");
  assert.deepEqual(posts(ui)[0], { url: "/api/users/3/pin", method: "POST", body: { pin: PIN2 } });
  assert.equal(f.elements.pin.value, "");
  assert.match(ui.notice(), /signed out/i);
  assert.equal(ui.notice().includes(PIN2), false);
});

test("PIN reset needs a user, six digits and matching entries", async () => {
  const ui = load();
  await ui.show();
  for (const [values, message] of [
    [{ user_id: "", pin: PIN, pin2: PIN }, /choose a user/i],
    [{ user_id: "3", pin: "1234", pin2: "1234" }, /6 digits/i],
    [{ user_id: "3", pin: PIN, pin2: PIN2 }, /do not match/i],
  ]) {
    const f = ui.form("#user-pin-form", values);
    await ui.submit("#user-pin-form");
    assert.match(ui.notice(), message);
    assert.equal(f.elements.pin.value, "");
  }
  assert.equal(posts(ui).length, 0);
});

test("a weak PIN refused by the server shows the server's reason and leaves nothing behind", async () => {
  const ui = load({ fail: { "POST /api/users/3/pin": { status: 422, detail: "That PIN is too easy to guess." } } });
  await ui.show();
  const f = ui.form("#user-pin-form", { user_id: "3", pin: "121212", pin2: "121212" });
  await ui.submit("#user-pin-form");
  assert.match(ui.notice(), /too easy to guess/);
  assert.equal(f.elements.pin.value, "");
});

test("changing a role asks first, posts the role, and reloads", async () => {
  const ui = load();
  await ui.show();
  await ui.changeRole(3, "manager", "cashier");
  assert.equal(ui.confirms.length, 1);
  assert.match(ui.confirms[0], /Maya/);
  assert.match(ui.confirms[0], /manager/);
  assert.deepEqual(posts(ui)[0], { url: "/api/users/3/role", method: "POST", body: { role: "manager" } });
  assert.match(ui.notice(), /manager/);
});

test("declining the role confirmation sends nothing and puts the old role back", async () => {
  const ui = load({ confirmAnswer: false });
  await ui.show();
  const select = await ui.changeRole(3, "owner", "cashier");
  assert.equal(posts(ui).length, 0);
  assert.equal(select.value, "cashier");
});

test("a refused role change (last owner) shows the server's reason and reloads the real state", async () => {
  const ui = load({ fail: { "POST /api/users/2/role": { status: 409, detail: "The last active owner cannot be changed." } } });
  await ui.show();
  await ui.changeRole(2, "cashier", "manager");
  assert.match(ui.notice(), /last active owner/);
  assert.equal(ui.calls.filter(c => c.method === "GET").length, 2);
});

test("deactivate asks first, warns it cannot be undone from this screen, then posts", async () => {
  const ui = load();
  await ui.show();
  await ui.click("[data-user-deactivate]", { userDeactivate: "2" });
  assert.match(ui.confirms[0], /Ravi/);
  assert.match(ui.confirms[0], /signed out/i);
  assert.match(ui.confirms[0], /owner reactivates|owner can reactivate/i);
  assert.deepEqual(posts(ui)[0], { url: "/api/users/2/deactivate", method: "POST", body: undefined });
});

test("declining the deactivate confirmation sends nothing", async () => {
  const ui = load({ confirmAnswer: false });
  await ui.show();
  await ui.click("[data-user-deactivate]", { userDeactivate: "2" });
  assert.equal(posts(ui).length, 0);
});

test("reactivate asks for confirmation, posts to the owner route, and reloads the user list", async () => {
  const ui = load();
  await ui.show();
  await ui.click("[data-user-reactivate]", { userReactivate: "5" });
  assert.match(ui.confirms[0], /Gone/);
  assert.match(ui.confirms[0], /existing PIN/i);
  assert.deepEqual(posts(ui)[0], { url: "/api/users/5/reactivate", method: "POST", body: undefined });
  assert.match(ui.notice(), /reactivated/i);
  assert.equal(ui.calls.filter(c => c.method === "GET").length, 2);
});

test("unlock posts to the unlock route and reloads", async () => {
  const ui = load();
  await ui.show();
  await ui.click("[data-user-unlock]", { userUnlock: "4" });
  assert.deepEqual(posts(ui)[0], { url: "/api/users/4/unlock", method: "POST", body: undefined });
  assert.match(ui.notice(), /unlocked/i);
});

test("nothing on this screen touches browser storage", async () => {
  const ui = load();
  await ui.show();
  ui.form("#user-create-form", { name: "A", role: "cashier", pin: PIN, pin2: PIN });
  await ui.submit("#user-create-form");
  ui.form("#user-pin-form", { user_id: "3", pin: PIN2, pin2: PIN2 });
  await ui.submit("#user-pin-form");
  assert.deepEqual(ui.storageTouched, []);
  assert.equal(JSON.stringify(ui.nodes).includes(PIN), false);
  assert.equal(JSON.stringify(ui.nodes).includes(PIN2), false);
});

test("a 403 from the server (a role changed since login) is shown plainly", async () => {
  const ui = load({ fail: { "GET /api/users/admin": { status: 403, detail: "Only the owner can do this." } } });
  await ui.show();
  assert.match(ui.notice(), /Only the owner/);
});

test("the source never uses browser storage and PIN inputs are password fields", () => {
  const source = read("users.js"), html = read("index.html");
  for (const bad of ["localStorage", "sessionStorage", "indexedDB"]) assert.equal(source.includes(bad), false);
  const section = html.slice(html.indexOf('id="users-view"'), html.indexOf('id="expenses-view"'));
  assert.ok(section.length > 100, "users-view section missing");
  for (const name of ["pin", "pin2"]) {
    const inputs = section.match(new RegExp('<input[^>]*name="' + name + '"[^>]*>', "g")) || [];
    assert.equal(inputs.length, 2, name + " appears in both forms");
    inputs.forEach(i => { assert.match(i, /type="password"/); assert.match(i, /autocomplete="off"/); assert.match(i, /maxlength="6"/); });
  }
});

test("index.html has the nav button, the section, the forms and the script", () => {
  const html = read("index.html");
  assert.match(html, /<button[^>]*class="nav"[^>]*data-view="users"[^>]*id="users-nav"[^>]*hidden|<button[^>]*id="users-nav"[^>]*data-view="users"[^>]*hidden/);
  for (const id of ["users-view", "users-notice", "users-rows", "user-create-form", "user-pin-form", "user-pin-user", "users-refresh"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  assert.match(html, /<script src="\/users\.js\?v=p1g1-user-reactivation-20261206" defer><\/script>/);
  assert.match(read("app.js"), /users:"Users"/);
  assert.match(read("app.js"), /v==="users"&&window\.loadUsersView/);
});
