/* Additive owner/manager Cash Movements screen: bank deposit, bank withdrawal, owner drawing.
   The server decides everything (role, cash floor, period lock, dating); this screen only collects, confirms and posts once. */
(function () {
  "use strict";
  var loaded = false, busy = false;
  var pendingKeys = new Map();
  var MAX_PAISE = 100000000000;
  var LABELS = { bank_deposit: "Bank deposit", bank_withdrawal: "Bank withdrawal", owner_drawing: "Owner drawing" };
  var EFFECT = {
    bank_deposit: "Cash goes down, bank goes up.",
    bank_withdrawal: "Bank goes down, cash goes up.",
    owner_drawing: "Cash goes down, charged to Owner Drawings."
  };
  var $ = function (selector) { return document.querySelector(selector); };
  var esc = function (value) { return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
    return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch];
  }); };
  var money = function (paise) { return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format((Number(paise) || 0) / 100); };
  var freshKey = function () { return window.crypto && crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2); };
  function keyFor(payload) {
    var signature = JSON.stringify(payload), key = pendingKeys.get(signature);
    if (!key) { key = freshKey(); pendingKeys.set(signature, key); }
    return { signature: signature, key: key };
  }

  async function api(path, options) {
    var config = Object.assign({}, options || {});
    config.headers = Object.assign({ "Content-Type": "application/json" }, config.headers || {});
    var response;
    try { response = await fetch(path, config); }
    catch (networkError) {
      // No HTTP response at all: the server may or may not have posted, so the caller must not assume either.
      var lost = new Error(networkError && networkError.message ? networkError.message : "Network error");
      lost.noResponse = true;
      throw lost;
    }
    var data = {};
    try { data = await response.json(); } catch (_error) { /* error is shown below */ }
    if (!response.ok) {
      var detail = data.detail;
      if (Array.isArray(detail)) detail = detail.map(function (item) { return item.msg || "Invalid input"; }).join("; ");
      throw new Error(typeof detail === "string" ? detail : "Request failed (" + response.status + ")");
    }
    return data;
  }

  function notice(message, ok) {
    var node = $("#cash-notice");
    node.textContent = message;
    node.hidden = false;
    node.className = "master-notice" + (ok ? " success" : " error");
  }

  function isOwner() { return !!(window.axomUser && window.axomUser.role === "owner"); }

  function fillKinds() {
    var kinds = ["bank_deposit", "bank_withdrawal"];
    if (isOwner()) kinds.push("owner_drawing");
    $("#cash-kind").innerHTML = kinds.map(function (kind) {
      return '<option value="' + kind + '">' + esc(LABELS[kind]) + "</option>";
    }).join("");
  }

  function rows(list) {
    $("#cash-count").textContent = list.length + (list.length === 1 ? " movement" : " movements");
    if (!list.length) {
      $("#cash-rows").innerHTML = '<tr><td colspan="4" class="empty">No cash movements recorded yet.</td></tr>';
      return;
    }
    $("#cash-rows").innerHTML = list.map(function (row) {
      var reference = "<b>" + esc(row.document_no) + '</b><div class="sku">' + esc(row.entry_date) + "</div>";
      var what = "<b>" + esc(LABELS[row.kind] || row.kind) + "</b>" + (row.memo ? '<div class="sku">' + esc(row.memo) + "</div>" : "");
      return "<tr><td>" + reference + "</td><td>" + what + '</td><td><span class="badge">Posted</span></td><td class="amount">' + money(row.amount) + "</td></tr>";
    }).join("");
  }

  async function load() {
    try { rows(await api("/api/cash-movements")); }
    catch (error) { $("#cash-rows").innerHTML = '<tr><td colspan="4" class="empty error">' + esc(error.message) + "</td></tr>"; }
  }

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    var form = event.currentTarget, data = new FormData(form);
    var kind = String(data.get("kind") || "");
    var amount = window.AxomKartMoney.parse(data.get("amount"));
    if (!LABELS[kind]) { notice("Choose the kind of movement."); return; }
    if (kind === "owner_drawing" && !isOwner()) { notice("Only the owner can record an owner drawing."); return; }
    if (!amount || amount < 1 || amount > MAX_PAISE) { notice("Enter an amount from ₹0.01 through ₹1,000,000,000.00."); return; }
    var payload = { kind: kind, amount: amount };
    var memo = String(data.get("memo") || "").trim();
    if (memo) payload.memo = memo;
    if (!window.confirm("Post " + LABELS[kind] + " of " + money(amount) + "?\n" + EFFECT[kind] + "\nThis cannot be edited afterwards.")) return;
    var button = $("#cash-submit");
    busy = true; button.disabled = true;
    try {
      var pending = keyFor(payload);
      var result = await api("/api/cash-movements", { method: "POST", headers: { "Idempotency-Key": pending.key }, body: pending.signature });
      pendingKeys.delete(pending.signature);
      form.reset();
      notice(LABELS[result.kind] + " " + result.document_no + " posted · " + money(result.amount), true);
      await load();
    } catch (error) {
      if (error && error.noResponse) {
        // Key stays in pendingKeys so an unchanged retry replays the same request; check the list before posting again.
        await load();
        notice("Could not confirm. Check Recent movements before posting again.");
      } else notice(error.message);
    }
    finally { busy = false; button.disabled = false; }
  }

  function loadView() {
    if (loaded) { load(); return; }
    loaded = true;
    fillKinds();
    $("#cash-form").addEventListener("submit", submit);
    $("#cash-refresh").addEventListener("click", load);
    load();
  }

  window.loadCashMovementsView = loadView;
  window.axomAuthReady.then(function (user) {
    $("#cash-nav").hidden = !user || (user.role !== "owner" && user.role !== "manager");
  });
})();
