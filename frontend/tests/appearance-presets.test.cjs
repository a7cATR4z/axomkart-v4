// Appearance presets: three named palettes x light/dark, semantic CSS variables, fixed status colours,
// price colour independent of the palette, and safe handling of saved browser settings.
// Appearance only: no business logic, data or GST behaviour is read or changed here.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const frontend = path.join(__dirname, "..");
const read = (name) => fs.readFileSync(path.join(frontend, name), "utf8");
const CSS = read("app.css");
const HTML = read("index.html");
const SCRIPT = read("appearance.js");

const PRESETS = ["enterprise", "monochrome", "teal"];
const MODES = ["light", "dark"];
const LABELS = [["enterprise", "Enterprise Blue & Slate"], ["monochrome", "Monochrome & Amber"], ["teal", "Teal & Deep Navy"]];
const DEFAULT_PRESET = "teal";

/* ---------- minimal DOM so appearance.js can run unchanged ---------- */
function makeElement(tag) {
  const el = {
    tagName: String(tag).toUpperCase(), children: [], attributes: {}, listeners: {}, dataset: {}, className: "", id: "", textContent: "", value: "", type: "",
    appendChild(child) { el.children.push(child); return child; },
    insertBefore(child, ref) { const i = ref ? el.children.indexOf(ref) : -1; if (i < 0) el.children.push(child); else el.children.splice(i, 0, child); return child; },
    setAttribute(k, v) { el.attributes[k] = String(v); },
    getAttribute(k) { return k in el.attributes ? el.attributes[k] : null; },
    addEventListener(type, fn) { (el.listeners[type] = el.listeners[type] || []).push(fn); },
    fire(type) { (el.listeners[type] || []).forEach((fn) => fn({ target: el, type })); },
    querySelector(sel) { return el.userStub && sel === ".user" ? el.userStub : null; },
  };
  return el;
}
function walk(el, fn) { fn(el); (el.children || []).forEach((c) => walk(c, fn)); }

function boot({ stored = {}, getThrows = false, setThrows = false, noStorage = false } = {}) {
  const store = { ...stored };
  const writes = [];
  const localStorage = {
    getItem(k) { if (getThrows) throw new Error("blocked"); return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { if (setThrows) throw new Error("quota"); store[k] = String(v); writes.push([k, String(v)]); },
  };
  const header = makeElement("header");
  const user = makeElement("span"); header.userStub = user; header.children.push(user);
  const root = makeElement("html");
  const doc = {
    readyState: "complete", documentElement: root,
    createElement: makeElement, createTextNode: (t) => ({ textNode: t }),
    querySelector: (sel) => (sel === "main > header" ? header : null),
    getElementById: (id) => { let found = null; walk(header, (e) => { if (e.id === id) found = e; }); return found; },
    addEventListener() {},
  };
  const win = noStorage ? {} : { localStorage };
  vm.runInNewContext(SCRIPT, { window: win, document: doc });
  let select = null, toggle = null;
  walk(header, (e) => { if (e.tagName === "SELECT") select = e; if (e.tagName === "BUTTON") toggle = e; });
  return { root, header, store, writes, select, toggle };
}

/* ---------- CSS reader with a small cascade for the <html> element ---------- */
function parseRules(css) {
  css = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = []; let i = 0;
  (function parse(at) {
    while (i < css.length) {
      const open = css.indexOf("{", i), close = css.indexOf("}", i);
      if (close !== -1 && (open === -1 || close < open)) { i = close + 1; return; }
      if (open === -1) { i = css.length; return; }
      const sel = css.slice(i, open).trim(); i = open + 1;
      if (sel.startsWith("@")) { parse(sel); continue; }
      const end = css.indexOf("}", i);
      rules.push({ selector: sel, body: css.slice(i, end), at, order: rules.length });
      i = end + 1;
    }
  })(null);
  return rules;
}
const RULES = parseRules(CSS);
function decls(body) {
  return body.split(";").map((d) => d.trim()).filter(Boolean).map((d) => { const k = d.indexOf(":"); return [d.slice(0, k).trim(), d.slice(k + 1).trim()]; });
}
// Specificity of selectors that target <html> alone; null for anything else (descendants, other elements).
function htmlMatch(selector, attrs) {
  if (/[\s>+~]/.test(selector.replace(/\[[^\]]*\]/g, ""))) return null;
  let rest = selector, spec = 0, ok = true;
  if (rest.startsWith("html")) { rest = rest.slice(4); spec += 1; }
  while (rest.length) {
    let m;
    if ((m = rest.match(/^:root/))) { spec += 10; }
    else if ((m = rest.match(/^\[([a-z-]+)="([^"]*)"\]/))) { spec += 10; if (attrs[m[1]] !== m[2]) ok = false; }
    else return null;
    rest = rest.slice(m[0].length);
  }
  return ok ? spec : false;
}
function tokens(preset, mode) {
  const attrs = { "data-theme": mode, "data-preset": preset };
  const hits = [];
  for (const r of RULES) {
    if (r.at) continue;
    for (const sel of r.selector.split(",").map((s) => s.trim())) {
      const spec = htmlMatch(sel, attrs);
      if (spec === null || spec === false) continue;
      for (const [k, v] of decls(r.body)) if (k.startsWith("--")) hits.push({ k, v, spec, order: r.order });
    }
  }
  hits.sort((a, b) => a.spec - b.spec || a.order - b.order);
  const map = {}; hits.forEach((h) => { map[h.k] = h.v; });
  const resolve = (name, depth = 0) => {
    const v = map[name]; if (v === undefined || depth > 8) return undefined;
    const m = v.match(/^var\((--[a-z0-9-]+)\)$/);
    return m ? resolve(m[1], depth + 1) : v;
  };
  return { raw: map, get: (n) => resolve(n) };
}
function lum(hex) {
  const f = (c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  const [r, g, b] = [1, 3, 5].map((i) => f(parseInt(hex.slice(i, i + 2), 16) / 255));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(a, b) { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); }
const combos = PRESETS.flatMap((p) => MODES.map((m) => [p, m]));

const ROLE_VARS = [
  "--bg", "--surface", "--surface-alt", "--hover-bg", "--ink", "--ink-2", "--ink-3", "--line-soft", "--line", "--control-bg", "--control-line",
  "--accent", "--on-accent", "--accent-ink", "--accent-soft", "--accent-soft-ink", "--accent-line", "--focus",
  "--side-bg", "--side-ink", "--side-ink-strong", "--side-dim", "--side-active-bg", "--side-line", "--side-indicator", "--side-mark", "--side-mark-ink",
  "--ok-bg", "--ok-ink", "--ok-line", "--ok-solid", "--warn-bg", "--warn-ink", "--warn-line", "--warn-solid", "--bad-bg", "--bad-ink", "--bad-line",
  "--price-ink", "--disabled-bg", "--disabled-ink", "--overlay", "--shadow-panel", "--shadow-pop", "--shadow-modal", "--scroll-thumb", "--scroll-thumb-hover",
];
const STATUS_VARS = ROLE_VARS.filter((v) => /^--(ok|warn|bad)-/.test(v));
// Set once per light/dark mode, never inside a preset block.
const MODE_VARS = [...STATUS_VARS, "--price-ink", "--disabled-bg", "--disabled-ink", "--shadow-panel", "--shadow-pop", "--shadow-modal"];

/* =========================== appearance.js =========================== */
test("selector offers exactly the three named presets, in order, with an accessible name", () => {
  const { select } = boot();
  assert.ok(select, "a <select> is installed in the header");
  assert.equal(select.getAttribute("aria-label"), "Appearance preset");
  assert.deepEqual(select.children.map((o) => [o.value, o.textContent]), LABELS);
});

test("first run: light mode and the default preset; the old accent attribute is no longer set", () => {
  const { root, select } = boot();
  assert.equal(root.dataset.theme, "light");
  assert.equal(root.dataset.preset, DEFAULT_PRESET);
  assert.equal(select.value, DEFAULT_PRESET);
  assert.equal("accent" in root.dataset, false);
});

test("a saved preset is applied and shown as selected", () => {
  for (const id of PRESETS) {
    const { root, select } = boot({ stored: { "axomkart.preset": id } });
    assert.equal(root.dataset.preset, id);
    assert.equal(select.value, id);
  }
});

test("saved light/dark preference is preserved under its existing key, independent of the preset", () => {
  for (const mode of MODES) for (const id of PRESETS) {
    const { root } = boot({ stored: { "axomkart.theme": mode, "axomkart.preset": id } });
    assert.equal(root.dataset.theme, mode);
    assert.equal(root.dataset.preset, id);
  }
});

test("legacy accent setting migrates: blue, orange and green map to the nearest preset; purple and anything else use the default", () => {
  const cases = { blue: "enterprise", orange: "monochrome", green: "teal", purple: DEFAULT_PRESET, magenta: DEFAULT_PRESET, "": DEFAULT_PRESET };
  for (const [legacy, expected] of Object.entries(cases)) {
    const { root, select } = boot({ stored: { "axomkart.accent": legacy } });
    assert.equal(root.dataset.preset, expected, "legacy accent " + JSON.stringify(legacy));
    assert.equal(select.value, expected);
  }
});

test("a valid new preset wins over a legacy accent; an invalid new preset falls back to the legacy one, then the default", () => {
  assert.equal(boot({ stored: { "axomkart.preset": "monochrome", "axomkart.accent": "blue" } }).root.dataset.preset, "monochrome");
  assert.equal(boot({ stored: { "axomkart.preset": "nonsense", "axomkart.accent": "blue" } }).root.dataset.preset, "enterprise");
  assert.equal(boot({ stored: { "axomkart.preset": "nonsense" } }).root.dataset.preset, DEFAULT_PRESET);
});

test("hostile or odd stored values never select a preset or crash (prototype names, markup, case, whitespace, long strings)", () => {
  const junk = ["__proto__", "constructor", "toString", "hasOwnProperty", "<script>", "Teal", " teal", "teal ", "enterprise\n", "x".repeat(5000), "0", "null", "undefined"];
  for (const value of junk) {
    for (const key of ["axomkart.preset", "axomkart.accent"]) {
      const { root, select } = boot({ stored: { [key]: value } });
      assert.equal(root.dataset.preset, DEFAULT_PRESET, key + "=" + JSON.stringify(value).slice(0, 30));
      assert.equal(select.value, DEFAULT_PRESET);
    }
    assert.equal(boot({ stored: { "axomkart.theme": value } }).root.dataset.theme, "light");
  }
});

test("blocked or missing browser storage: defaults apply, choosing still works for the session, nothing throws", () => {
  for (const opts of [{ getThrows: true }, { setThrows: true }, { getThrows: true, setThrows: true }, { noStorage: true }]) {
    const { root, select, toggle } = boot(opts);
    assert.equal(root.dataset.theme, "light");
    assert.equal(root.dataset.preset, DEFAULT_PRESET);
    select.value = "monochrome"; select.fire("change");
    assert.equal(root.dataset.preset, "monochrome");
    toggle.fire("click");
    assert.equal(root.dataset.theme, "dark");
    assert.equal(root.dataset.preset, "monochrome");
  }
});

test("choosing a preset saves only axomkart.preset; the legacy accent key is left untouched so an older build still works", () => {
  const { root, select, store, writes } = boot({ stored: { "axomkart.accent": "blue", "axomkart.theme": "dark" } });
  select.value = "monochrome"; select.fire("change");
  assert.equal(root.dataset.preset, "monochrome");
  assert.deepEqual(writes, [["axomkart.preset", "monochrome"]]);
  assert.equal(store["axomkart.accent"], "blue");
  assert.equal(store["axomkart.theme"], "dark");
  assert.equal(root.dataset.theme, "dark");
});

test("an unknown option value from the control is ignored rather than applied", () => {
  const { root, select, writes } = boot({ stored: { "axomkart.preset": "enterprise" } });
  select.value = "<img onerror=1>"; select.fire("change");
  assert.equal(root.dataset.preset, DEFAULT_PRESET);
  assert.equal(select.value, DEFAULT_PRESET, "the control is put back in step with what is applied");
  assert.ok(writes.every(([k, v]) => k === "axomkart.preset" && PRESETS.includes(v)), "only a known preset id is ever stored");
});

test("the light/dark toggle keeps its key, flips the mode and keeps the preset", () => {
  const { root, toggle, writes } = boot({ stored: { "axomkart.preset": "enterprise" } });
  assert.equal(toggle.textContent, "Dark mode");
  toggle.fire("click");
  assert.equal(root.dataset.theme, "dark");
  assert.equal(root.dataset.preset, "enterprise");
  assert.equal(toggle.textContent, "Light mode");
  assert.equal(toggle.getAttribute("aria-pressed"), "true");
  assert.deepEqual(writes, [["axomkart.theme", "dark"]]);
  toggle.fire("click");
  assert.equal(root.dataset.theme, "light");
  assert.deepEqual(writes[1], ["axomkart.theme", "light"]);
});

test("controls are installed once", () => {
  const { header } = boot();
  let groups = 0; walk(header, (e) => { if (e.id === "appearance-controls") groups += 1; });
  assert.equal(groups, 1);
});

/* ============================== app.css ============================== */
test("every role variable resolves to a plain #rrggbb or a fixed token in all six preset/mode combinations", () => {
  for (const [preset, mode] of combos) {
    const t = tokens(preset, mode);
    for (const name of ROLE_VARS) {
      const v = t.get(name);
      assert.ok(v !== undefined, `${name} undefined for ${preset}/${mode}`);
      if (!/^--(overlay|shadow-)/.test(name)) assert.match(v, /^#[0-9a-f]{6}$/i, `${name} for ${preset}/${mode} is ${v}`);
    }
  }
});

test("the page still renders with the default palette when no data attributes are set", () => {
  const t = tokens(undefined, undefined);
  for (const name of ROLE_VARS) assert.ok(t.get(name) !== undefined, name + " missing from the attribute-free fallback");
  const teal = tokens(DEFAULT_PRESET, "light");
  assert.equal(t.get("--accent"), teal.get("--accent"));
});

test("dark and light differ for each preset (the mode switch is not a no-op)", () => {
  for (const p of PRESETS) {
    const l = tokens(p, "light"), d = tokens(p, "dark");
    for (const name of ["--bg", "--surface", "--ink"]) assert.notEqual(l.get(name), d.get(name), `${p} ${name}`);
  }
});

test("presets differ from each other in both modes (accent and sidebar)", () => {
  for (const mode of MODES) {
    const accents = new Set(PRESETS.map((p) => tokens(p, mode).get("--accent")));
    const sides = new Set(PRESETS.map((p) => tokens(p, mode).get("--side-bg")));
    assert.equal(accents.size, 3, "accent " + mode);
    assert.equal(sides.size, 3, "sidebar " + mode);
  }
});

test("text, accent, sidebar and focus colours meet WCAG AA contrast in every preset and mode", () => {
  const failures = [];
  const need = (label, fg, bg, min, t) => { const c = contrast(t.get(fg), t.get(bg)); if (c < min) failures.push(`${label} ${fg} on ${bg} = ${c.toFixed(2)} < ${min}`); };
  for (const [preset, mode] of combos) {
    const t = tokens(preset, mode), L = (s) => `${preset}/${mode}: ${s}`;
    for (const bg of ["--bg", "--surface", "--surface-alt", "--hover-bg", "--control-bg"]) {
      need(L("body text"), "--ink", bg, 7, t); need(L("secondary text"), "--ink-2", bg, 4.5, t); need(L("muted text"), "--ink-3", bg, 4.5, t);
      need(L("accent text"), "--accent-ink", bg, 4.5, t); need(L("focus ring"), "--focus", bg, 3, t);
    }
    need(L("button label"), "--on-accent", "--accent", 4.5, t);
    need(L("accent as control edge"), "--accent", "--surface", 3, t);
    need(L("selected tab"), "--accent-soft-ink", "--accent-soft", 4.5, t);
    need(L("sidebar text"), "--side-ink", "--side-bg", 7, t); need(L("sidebar dim"), "--side-dim", "--side-bg", 4.5, t);
    need(L("sidebar active"), "--side-ink-strong", "--side-active-bg", 7, t); need(L("sidebar active dim"), "--side-ink", "--side-active-bg", 4.5, t);
    need(L("sidebar indicator"), "--side-indicator", "--side-bg", 3, t); need(L("brand mark"), "--side-mark-ink", "--side-mark", 3, t);
    need(L("disabled label is still legible"), "--disabled-ink", "--disabled-bg", 3, t);
  }
  assert.deepEqual(failures, []);
});

test("each preset declares every preset-level role itself in its own light and dark block, so nothing is silently inherited from the other mode", () => {
  const declared = (predicate) => { const keys = new Set(); RULES.filter((r) => !r.at && predicate(r.selector)).forEach((r) => decls(r.body).forEach(([k]) => k.startsWith("--") && keys.add(k))); return keys; };
  for (const p of PRESETS) {
    const light = declared((s) => s.split(",").some((x) => x.trim() === `html[data-preset="${p}"]` || (p === DEFAULT_PRESET && x.trim() === ":root" && s.includes("data-preset"))));
    const dark = declared((s) => s.split(",").some((x) => x.trim() === `html[data-theme="dark"][data-preset="${p}"]`));
    const needLight = ROLE_VARS.filter((v) => !MODE_VARS.includes(v) && !v.startsWith("--scroll-"));
    const needDark = ROLE_VARS.filter((v) => !MODE_VARS.includes(v));
    assert.deepEqual(needLight.filter((v) => !light.has(v)), [], `${p} light block is missing roles`);
    assert.deepEqual(needDark.filter((v) => !dark.has(v)), [], `${p} dark block is missing roles`);
    assert.deepEqual([...light].filter((v) => !ROLE_VARS.includes(v)), [], `${p} light block has unknown variables`);
    assert.deepEqual([...dark].filter((v) => !ROLE_VARS.includes(v)), [], `${p} dark block has unknown variables`);
  }
});

test("status colours are identical in all three presets, differ by mode only, and are defined outside the preset blocks", () => {
  for (const mode of MODES) {
    const base = tokens("teal", mode);
    for (const name of STATUS_VARS) for (const p of PRESETS) assert.equal(tokens(p, mode).get(name), base.get(name), `${name} ${p}/${mode}`);
  }
  for (const r of RULES) {
    if (r.at || !/data-preset/.test(r.selector)) continue;
    for (const [k] of decls(r.body)) assert.ok(!STATUS_VARS.includes(k) && k !== "--price-ink", `${k} must not be set inside a preset block (${r.selector})`);
  }
});

test("status colours keep their meaning: green success, amber warning, red error, readable on their own backgrounds", () => {
  const hue = (hex) => { const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255); const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn; if (!d) return -1; let h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4; return (h * 60 + 360) % 360; };
  for (const [preset, mode] of combos) {
    const t = tokens(preset, mode);
    for (const k of ["ok", "warn", "bad"]) for (const bg of [`--${k}-bg`, "--surface"]) {
      assert.ok(contrast(t.get(`--${k}-ink`), t.get(bg)) >= 4.5, `${k}-ink on ${bg} ${preset}/${mode}`);
    }
    const [g, a, r] = ["ok", "warn", "bad"].map((k) => hue(t.get(`--${k}-solid`) || t.get(`--${k}-ink`)));
    assert.ok(g >= 90 && g <= 170, "ok is green, hue " + g);
    assert.ok(a >= 25 && a <= 50, "warn is amber, hue " + a);
    assert.ok(r <= 15 || r >= 345, "bad is red, hue " + r);
  }
});

test("POS prices use one fixed token, independent of palette, with strong contrast on every card background", () => {
  const priceRules = RULES.filter((r) => !r.at && /(^|[\s,])(html\s+)?\.product\s+\.price\b/.test(r.selector) || (!r.at && /(^|,)\s*\.price\b/.test(r.selector)));
  assert.ok(priceRules.length >= 1, "a .product .price rule exists");
  for (const r of priceRules) for (const [k, v] of decls(r.body)) if (k === "color") assert.equal(v, "var(--price-ink)", `${r.selector} colour must be var(--price-ink)`);
  assert.ok(priceRules.some((r) => decls(r.body).some(([k]) => k === "color")), "price colour is set explicitly");
  for (const mode of MODES) {
    const ref = tokens("teal", mode).get("--price-ink");
    for (const p of PRESETS) {
      const t = tokens(p, mode);
      assert.equal(t.get("--price-ink"), ref, `${p}/${mode} price colour must not change with the palette`);
      for (const bg of ["--surface", "--surface-alt", "--hover-bg"]) assert.ok(contrast(ref, t.get(bg)) >= 7, `price on ${bg} ${p}/${mode} = ${contrast(ref, t.get(bg)).toFixed(2)}`);
    }
  }
  assert.ok(!/\.price[^{}]*\{[^}]*var\(--(accent|green)/.test(CSS), "no .price rule may use the accent");
});

test("palette colours live only in token blocks: no hex, rgb() or named colours elsewhere in app.css", () => {
  const offenders = [];
  for (const r of RULES) {
    const ds = decls(r.body);
    if (ds.every(([k]) => k.startsWith("--") || k === "color-scheme")) continue;
    for (const [k, v] of ds) if (/#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(|\b(white|black)\b/.test(v)) offenders.push(`${r.selector} { ${k}: ${v} }`);
  }
  assert.deepEqual(offenders, []);
});

test("legacy accent plumbing is gone: no data-accent selectors, no --green/--navy/--muted variables", () => {
  assert.ok(!/data-accent/.test(CSS));
  assert.ok(!/--(green|navy|muted)\b/.test(CSS));
  assert.ok(!/data-accent|dataset\.accent/.test(SCRIPT));
});

test("dark mode is driven by tokens, not per-component colour overrides", () => {
  for (const r of RULES) {
    if (r.at || !/data-theme/.test(r.selector)) continue;
    const ds = decls(r.body);
    const tokenOnly = ds.every(([k]) => k.startsWith("--") || k === "color-scheme");
    const isNativeControl = /^html\[data-theme="dark"\]\s+(\*|option|optgroup|select)/.test(r.selector) || /^html\[data-theme="dark"\]\s+\*::/.test(r.selector);
    assert.ok(tokenOnly || isNativeControl, `unexpected dark-only component rule: ${r.selector}`);
  }
});

test("both appearance assets carry fresh cache tokens so browsers do not mix old CSS with new script", () => {
  const tag = (name) => (HTML.match(new RegExp('(?:src|href)="?/' + name.replace(".", "\\.") + '\\?v=([^"\\s>]+)')) || [])[1];
  assert.ok(tag("app.css"), "app.css token present");
  assert.notEqual(tag("app.css"), "pos-stock-card-fix-20261210");
  assert.ok(tag("appearance.js"), "appearance.js token present");
  assert.notEqual(tag("appearance.js"), "appearance-20261120");
});
