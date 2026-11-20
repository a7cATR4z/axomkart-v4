/* Daily cash close UI. Ledger amounts and posting decisions come from the server. */
(function () {
  "use strict";
  const D = { closes: [], users: [], preview: null, seq: 0, timer: null, busy: false, loaded: false, idempotencyKey: null, requestBody: null };
  const $ = (s) => document.querySelector(s);
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const money = (n) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format((Number(n) || 0) / 100);
  const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  function parseMoney(v) {
    const s = String(v || "").trim().replace(/[₹,\s]/g, "");
    if (!/^\d+(?:\.\d{0,2})?$/.test(s)) return null;
    const a = s.split("."), n = Number(a[0]) * 100 + Number(((a[1] || "") + "00").slice(0, 2));
    return Number.isSafeInteger(n) && n <= 100_000_000_000 ? n : null;
  }
  async function api(path, options) {
    const init = Object.assign({}, options || {}); init.headers = Object.assign({ "Content-Type": "application/json" }, init.headers || {});
    const r = await window.fetch(path, init);
    let d = {}; try { d = await r.json(); } catch (_) { /* response may be empty */ }
    if (!r.ok) throw new Error(Array.isArray(d.detail) ? d.detail.map((x) => x.msg || "Invalid input").join("; ") : (d.detail || "Request failed (" + r.status + ")"));
    return d;
  }
  function notice(message, ok) {
    const n = $("#day-close-notice"); n.textContent = message; n.hidden = false;
    n.className = "master-notice" + (ok ? " success" : ""); n.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  function displayPreview(p) {
    D.preview = p;
    const variance = p.variance == null ? "Enter the counted cash to calculate variance." : (p.variance > 0 ? "Over by " : p.variance < 0 ? "Short by " : "Matches · ") + money(Math.abs(p.variance || 0));
    $("#dc-preview").innerHTML = '<div><span>Opening cash</span><b>' + money(p.opening_cash) + '</b></div><div><span>Expected cash</span><b>' + money(p.expected_cash) + '</b></div><div><span>Next close</span><b>#' + esc(p.close_no) + '</b></div><div class="variance"><span>Variance</span><b>' + esc(variance) + '</b></div>';
    const approval = p.approval_required;
    $("#dc-approval").hidden = !approval;
    if (approval) {
      const current = window.axomUser || {}, selfCanApprove = current.role === "owner" || current.role === "manager";
      $("#dc-approval-reason").textContent = p.close_no > 1 ? "This is a repeat close and needs owner or manager approval." : "The variance exceeds the configured threshold of " + money(p.approval_threshold) + ". Owner or manager approval is required.";
      const approvers = D.users.filter((u) => u.active && (u.role === "owner" || u.role === "manager"));
      $("#dc-approver").innerHTML = (selfCanApprove ? '<option value="' + current.id + '">Approve as ' + esc(current.name) + ' (logged in)</option>' : '<option value="">Choose owner or manager</option>') + approvers.filter((u) => !selfCanApprove || Number(u.id) !== Number(current.id)).map((u) => '<option value="' + u.id + '">' + esc(u.name) + ' (' + esc(u.role) + ')</option>').join("");
      $("#dc-approver-pin").value = "";
      const selected = Number($("#dc-approver").value), pinNeeded = selected && Number(selected) !== Number(current.id);
      $("#dc-pin-wrap").hidden = !pinNeeded; $("#dc-approver-pin").required = Boolean(pinNeeded);
    } else {
      $("#dc-approver-pin").required = false; $("#dc-approver-pin").value = "";
    }
  }
  async function refreshPreview() {
    const seq = ++D.seq, date = $("#dc-date").value, counted = $("#dc-counted").value.trim();
    if (!date) { $("#dc-preview").innerHTML = '<div class="empty">Choose a business date.</div>'; return; }
    const paise = counted ? parseMoney(counted) : null;
    if (counted && paise === null) { $("#dc-preview").innerHTML = '<div class="empty error">Enter a valid cash amount with up to two decimal places.</div>'; return; }
    $("#dc-preview").innerHTML = '<div class="empty">Refreshing cash preview…</div>';
    try {
      const q = new URLSearchParams({ business_date: date }); if (counted) q.set("counted_cash", String(paise));
      const p = await api("/api/day-close/preview?" + q.toString());
      if (seq === D.seq) displayPreview(p);
    } catch (e) { if (seq === D.seq) { D.preview = null; $("#dc-preview").innerHTML = '<div class="empty error">' + esc(e.message) + '</div>'; $("#dc-approval").hidden = true; } }
  }
  function renderCloses() {
    $("#day-close-count").textContent = D.closes.length + " closes";
    $("#day-close-rows").innerHTML = D.closes.length ? D.closes.map((c) => {
      const user = D.users.find((u) => Number(u.id) === Number(c.approved_by));
      return '<tr><td>' + esc(c.business_date) + '<div class="mini">Close #' + esc(c.close_no) + '</div></td><td>' + esc(c.closed_at) + '</td><td class="amount">' + money(c.expected_cash) + '</td><td class="amount">' + money(c.counted_cash) + '</td><td class="amount">' + (c.variance > 0 ? '+' : '') + money(c.variance) + '</td><td>' + (c.approved_by ? 'Approved · ' + esc(user ? user.name : 'User #' + c.approved_by) : 'Not required') + '</td></tr>';
    }).join("") : '<tr><td colspan="6" class="empty">No day closes recorded.</td></tr>';
  }
  async function loadDayCloseView() {
    if (!D.loaded) $("#dc-date").value = today();
    try {
      const [closes, users] = await Promise.all([api("/api/day-close?limit=100"), api("/api/users?active=1")]);
      D.closes = closes; D.users = users; D.loaded = true; renderCloses(); await refreshPreview();
    } catch (e) { notice("Could not load day-close details: " + e.message, false); }
  }
  async function submitClose(event) {
    event.preventDefault(); if (D.busy) return;
    const date = $("#dc-date").value, counted = parseMoney($("#dc-counted").value);
    if (!date || counted === null) { notice("Choose a date and enter a valid counted cash amount.", false); return; }
    await refreshPreview();
    if (!D.preview || D.preview.counted_cash !== counted) { notice("Cash preview is not ready. Check the date and amount, then try again.", false); return; }
    const p = D.preview, current = window.axomUser || {}, approver = p.approval_required ? Number($("#dc-approver").value) || null : null;
    if (p.approval_required && !approver) { notice("An active owner or manager must approve this close.", false); return; }
    const varianceText = p.variance > 0 ? "cash over by " : p.variance < 0 ? "cash short by " : "no cash variance";
    if (!window.confirm("Close " + date + " with expected cash " + money(p.expected_cash) + " and counted cash " + money(counted) + " (" + varianceText + money(Math.abs(p.variance || 0)) + ")? This close is permanent.")) return;
    const body = { business_date: date, counted_cash: counted, approved_by: approver, approver_pin: approver && approver !== Number(current.id) ? $("#dc-approver-pin").value : null };
    D.busy = true; $("#dc-submit").disabled = true;
    try {
      const requestBody = JSON.stringify(body);
      if (D.requestBody !== requestBody) { D.idempotencyKey = null; D.requestBody = requestBody; }
      if (!D.idempotencyKey) D.idempotencyKey = window.crypto && window.crypto.randomUUID ? window.crypto.randomUUID() : "day-close-" + date + "-" + Date.now();
      const result = await api("/api/day-close", { method: "POST", headers: { "Idempotency-Key": D.idempotencyKey }, body: requestBody });
      D.idempotencyKey = null; D.requestBody = null;
      $("#dc-counted").value = ""; $("#dc-approver-pin").value = "";
      await loadDayCloseView();
      notice("Day close #" + result.close_no + " recorded · variance " + money(result.variance), true);
    } catch (e) { notice("Day close not recorded: " + e.message, false); }
    finally { D.busy = false; $("#dc-submit").disabled = false; }
  }
  document.addEventListener("input", (e) => {
    if (e.target.id === "dc-date" || e.target.id === "dc-counted") { clearTimeout(D.timer); D.timer = setTimeout(refreshPreview, 250); }
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "dc-date") refreshPreview();
    if (e.target.id === "dc-approver") { const self = Number(e.target.value) === Number((window.axomUser || {}).id); $("#dc-pin-wrap").hidden = self; $("#dc-approver-pin").required = !self; $("#dc-approver-pin").value = ""; }
  });
  document.addEventListener("submit", (e) => { if (e.target.id === "day-close-form") submitClose(e); });
  document.addEventListener("click", (e) => { if (e.target.id === "day-close-refresh") loadDayCloseView(); });
  window.loadDayCloseView = loadDayCloseView;
})();
