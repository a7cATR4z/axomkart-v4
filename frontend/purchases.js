/* Purchase entry and stock receiving. All bill amounts are returned by the server in paise. */
(function () {
  "use strict";
  var state = { suppliers: [], items: [], purchases: [], editingId: null, loading: false };
  var $ = function (s) { return document.querySelector(s); };
  var esc = function (v) { return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) { return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]; }); };
  var money = function (n) { return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format((Number(n) || 0) / 100); };
  function request(path, options) {
    return window.fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, options || {})).then(async function (r) {
      var d = {}; try { d = await r.json(); } catch (_) { /* response may be empty */ }
      if (!r.ok) throw new Error(Array.isArray(d.detail) ? d.detail.map(function (x) { return x.msg || "Invalid input"; }).join("; ") : (d.detail || "Request failed (" + r.status + ")"));
      return d;
    });
  }
  function notice(message, ok) {
    var n = $("#purchase-notice"); n.textContent = message; n.hidden = false;
    n.className = "master-notice" + (ok ? " success" : "");
  }
  function parseMoney(value) {
    var s = String(value || "").trim().replace(/[₹,\s]/g, "");
    if (!/^\d+(?:\.\d{0,2})?$/.test(s)) return null;
    var a = s.split("."), n = Number(a[0]) * 100 + Number(((a[1] || "") + "00").slice(0, 2));
    return Number.isSafeInteger(n) ? n : null;
  }
  function parseQty(value) {
    var s = String(value || "").trim(); if (!/^\d+(?:\.\d{0,3})?$/.test(s)) return null;
    var a = s.split("."), n = Number(a[0]) * 1000 + Number(((a[1] || "") + "000").slice(0, 3));
    return Number.isSafeInteger(n) ? n : null;
  }
  function parseRate(value) {
    var s = String(value || "").trim(); if (!s) return null;
    if (!/^\d+(?:\.\d{0,2})?$/.test(s)) return NaN;
    var n = Math.round(Number(s) * 100); return Number.isSafeInteger(n) && n <= 10000 ? n : NaN;
  }
  function today() { return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date()); }
  function supplierOptions(selected) {
    return '<option value="">Choose supplier</option>' + state.suppliers.map(function (s) {
      return '<option value="' + s.id + '"' + (Number(selected) === Number(s.id) ? " selected" : "") + '>' + esc(s.name) + (s.code ? " · " + esc(s.code) : "") + "</option>";
    }).join("");
  }
  function itemOptions(selected) {
    return '<option value="">Choose product</option>' + state.items.filter(function (i) { return !i.base_item_id; }).map(function (i) {
      return '<option value="' + i.id + '" data-rate="' + Number(i.gst_rate_bp || 0) + '" data-unit="' + esc(i.unit) + '"' + (Number(selected) === Number(i.id) ? " selected" : "") + '>' + esc(i.name) + " · " + esc(i.sku) + "</option>";
    }).join("");
  }
  function addLine(line) {
    var row = document.createElement("div"); row.className = "purchase-line";
    row.innerHTML = '<label class="field">Product *<select data-p-line="item" required>' + itemOptions(line && line.item_id) + '</select></label>' +
      '<label class="field">Quantity *<input data-p-line="qty" inputmode="decimal" placeholder="0.000" required value="' + esc(line ? String(line.qty_milli / 1000) : "") + '"></label>' +
      '<label class="field">Unit cost (₹) *<input data-p-line="cost" inputmode="decimal" placeholder="0.00" required value="' + esc(line ? (Number(line.unit_cost) / 100).toFixed(2) : "") + '"></label>' +
      '<label class="field">GST rate %<input data-p-line="rate" inputmode="decimal" placeholder="Use product rate" value="' + esc(line && line.gst_rate_bp != null ? (Number(line.gst_rate_bp) / 100).toFixed(2) : "") + '"></label>' +
      '<label class="field">Batch no. <input data-p-line="batch" maxlength="60" value="' + esc(line && line.batch_no || "") + '"></label>' +
      '<label class="field">Expiry <input data-p-line="expiry" type="date" value="' + esc(line && line.expiry_date || "") + '"></label>' +
      '<button type="button" class="row-action" data-p-remove aria-label="Remove item row">Remove</button>';
    $("#purchase-lines").appendChild(row);
  }
  function clearForm() {
    state.editingId = null; $("#purchase-form").reset(); $("#purchase-form-title").textContent = "New supplier bill";
    $("#purchase-supplier").innerHTML = supplierOptions(""); $("#purchase-lines").innerHTML = ""; addLine();
    $("#purchase-form").querySelectorAll("input,select,button").forEach(function (el) { el.disabled = false; });
    $("#purchase-add-line").hidden = false; $("#purchase-save").hidden = false; $("#purchase-summary").hidden = true;
    $("#purchase-save").textContent = "Save draft"; $("#purchase-cancel").textContent = "Clear form";
    $("#purchase-form").elements.bill_date.value = today();
  }
  function showTotals(purchase) {
    var box = $("#purchase-summary");
    box.innerHTML = '<h3>Server-calculated bill totals</h3><div><span>Taxable</span><b>' + money(purchase.taxable) + '</b></div><div><span>CGST</span><b>' + money(purchase.cgst) + '</b></div><div><span>SGST</span><b>' + money(purchase.sgst) + '</b></div><div><span>IGST</span><b>' + money(purchase.igst) + '</b></div><div class="purchase-total"><span>Bill total</span><b>' + money(purchase.total) + '</b></div>';
    box.hidden = false;
  }
  function renderRows() {
    var filter = $("#purchase-filter").value;
    var rows = state.purchases.filter(function (p) { return !filter || p.status === filter; });
    $("#purchase-rows").innerHTML = rows.length ? rows.map(function (p) {
      var supplier = state.suppliers.find(function (s) { return Number(s.id) === Number(p.supplier_id); });
      var reviewed = Boolean(p.reviewed_at);
      var actions = p.status === "draft"
        ? '<button class="purchase-action" data-p-action="edit" data-id="' + p.id + '">Edit</button> ' +
          (reviewed ? '<button class="purchase-action" data-p-action="post" data-id="' + p.id + '">Post</button>' : '<button class="purchase-action" data-p-action="review" data-id="' + p.id + '">Review</button>') +
          ' <button class="purchase-action danger" data-p-action="discard" data-id="' + p.id + '">Discard</button>'
        : '<button class="purchase-action" data-p-action="view" data-id="' + p.id + '">View</button>';
      return '<tr><td>' + esc(p.bill_no) + '<div class="mini">#' + p.id + (reviewed ? " · reviewed" : "") + '</div></td><td>' + esc(p.bill_date) + '</td><td>' + esc(supplier ? supplier.name : "Supplier #" + p.supplier_id) + '</td><td><span class="badge ' + (p.status === "posted" ? "" : "soon") + '">' + esc(p.status) + '</span></td><td class="amount">' + money(p.total) + '</td><td>' + actions + '</td></tr>';
    }).join("") : '<tr><td colspan="6" class="empty">No supplier bills yet.</td></tr>';
  }
  async function reload() {
    var args = [request("/api/suppliers?active=1"), request("/api/items?active=1")];
    var status = $("#purchase-filter").value;
    args.push(request("/api/purchases" + (status ? "?status=" + encodeURIComponent(status) : "")));
    var data = await Promise.all(args); state.suppliers = data[0]; state.items = data[1]; state.purchases = data[2];
    $("#purchase-supplier").innerHTML = supplierOptions(state.editingId ? $("#purchase-supplier").value : ""); renderRows();
  }
  function payload() {
    var form = $("#purchase-form"), lines = [];
    if (!form.reportValidity()) return null;
    if (!form.elements.supplier_id.value) throw new Error("Choose a supplier.");
    Array.from($("#purchase-lines").children).forEach(function (row, index) {
      var get = function (name) { return row.querySelector('[data-p-line="' + name + '"]').value.trim(); };
      var itemId = Number(get("item")), qty = parseQty(get("qty")), cost = parseMoney(get("cost")), rate = parseRate(get("rate"));
      if (!itemId || !qty || qty < 1) throw new Error("Item " + (index + 1) + ": enter a product and a valid quantity (up to 3 decimals).");
      if (cost === null) throw new Error("Item " + (index + 1) + ": enter a valid GST-exclusive unit cost.");
      if (Number.isNaN(rate)) throw new Error("Item " + (index + 1) + ": GST rate must be 0 to 100 percent, up to 2 decimals.");
      var item = state.items.find(function (i) { return Number(i.id) === itemId; });
      var line = { item_id: itemId, qty_milli: qty, unit_cost: cost };
      if (rate !== null) line.gst_rate_bp = rate;
      var batch = get("batch"), expiry = get("expiry"); if (batch) line.batch_no = batch; if (expiry) line.expiry_date = expiry;
      if (item && item.track_expiry && (!batch || !expiry)) throw new Error("Item " + (index + 1) + " tracks expiry: enter both the batch number and expiry date.");
      lines.push(line);
    });
    if (!lines.length) throw new Error("Add at least one product line.");
    return { supplier_id: Number(form.elements.supplier_id.value), bill_no: form.elements.bill_no.value.trim(), bill_date: form.elements.bill_date.value,
      supply_type: form.elements.supply_type.value, payment_mode: form.elements.payment_mode.value, lines: lines };
  }
  async function save(event) {
    event.preventDefault();
    try {
      var body = payload(); if (!body) return;
      var button = $("#purchase-save"); button.disabled = true;
      var saved = await request(state.editingId ? "/api/purchases/" + state.editingId : "/api/purchases", { method: state.editingId ? "PUT" : "POST", body: JSON.stringify(body) });
      state.editingId = saved.id; $("#purchase-form-title").textContent = "Draft bill · " + saved.bill_no;
      $("#purchase-save").textContent = "Save draft changes"; showTotals(saved); await reload();
      notice("Draft saved. Review the server-calculated totals, then choose Review in the bill list.", true);
    } catch (e) { notice(e.message || "Could not save this purchase."); }
    finally { $("#purchase-save").disabled = false; }
  }
  async function openPurchase(id, readonly) {
    var p = await request("/api/purchases/" + id), form = $("#purchase-form");
    state.editingId = readonly ? null : p.id; form.elements.supplier_id.innerHTML = supplierOptions(p.supplier_id);
    form.elements.bill_no.value = p.bill_no; form.elements.bill_date.value = p.bill_date; form.elements.supply_type.value = p.supply_type; form.elements.payment_mode.value = p.payment_mode;
    $("#purchase-lines").innerHTML = ""; (p.lines || []).forEach(addLine); if (!p.lines || !p.lines.length) addLine();
    var locked = readonly || p.status !== "draft";
    form.querySelectorAll("input,select").forEach(function (el) { el.disabled = locked; });
    $("#purchase-add-line").hidden = locked; $("#purchase-save").hidden = locked;
    $("#purchase-form-title").textContent = (locked ? "Posted bill · " : "Draft bill · ") + p.bill_no;
    $("#purchase-cancel").textContent = "New purchase"; showTotals(p);
  }
  async function action(button) {
    var id = Number(button.dataset.id), kind = button.dataset.pAction;
    try {
      if (kind === "edit" || kind === "view") { await openPurchase(id, kind === "view"); return; }
      if (kind === "discard") {
        if (!window.confirm("Discard this unposted supplier bill draft?")) return;
        await request("/api/purchases/" + id, { method: "DELETE" }); clearForm(); await reload(); notice("Draft discarded.", true); return;
      }
      if (kind === "review") {
        if (!window.confirm("Review this saved draft? The bill will be marked reviewed but stock will not change yet.")) return;
        await request("/api/purchases/" + id + "/review", { method: "POST", body: "{}" }); await reload();
        notice("Bill reviewed. Choose Post when you are ready to receive the stock.", true); return;
      }
      if (kind === "post") {
        if (!window.confirm("Post this reviewed supplier bill? This records stock and accounting entries, and the purchase cannot then be edited.")) return;
        var posted = await request("/api/purchases/" + id + "/post", { method: "POST", body: "{}" });
        clearForm(); await reload(); notice("Purchase posted. Received stock and accounting entry recorded · " + money(posted.total), true);
      }
    } catch (e) { notice(e.message || "Purchase action failed."); }
  }
  async function loadPurchaseView() {
    if (state.loading) return; state.loading = true;
    try { await reload(); if (!$("#purchase-lines").children.length) clearForm(); }
    catch (e) { notice(e.message || "Could not load purchases."); }
    finally { state.loading = false; }
  }
  window.loadPurchaseView = loadPurchaseView;
  document.addEventListener("submit", function (e) { if (e.target.id === "purchase-form") save(e); });
  document.addEventListener("click", function (e) {
    if (e.target.id === "purchase-add-line") addLine();
    if (e.target.id === "purchase-cancel" || e.target.id === "purchase-new") clearForm();
    var remove = e.target.closest("[data-p-remove]"); if (remove) { remove.closest(".purchase-line").remove(); }
    var actionButton = e.target.closest("[data-p-action]"); if (actionButton) action(actionButton);
  });
  document.addEventListener("change", function (e) {
    if (e.target.id === "purchase-filter") loadPurchaseView();
    if (e.target.matches('[data-p-line="item"]')) {
      var row = e.target.closest(".purchase-line"), opt = e.target.selectedOptions[0];
      if (opt && opt.dataset.rate != null) row.querySelector('[data-p-line="rate"]').placeholder = "Default " + (Number(opt.dataset.rate) / 100).toFixed(2) + "%";
    }
  });
  document.addEventListener("DOMContentLoaded", function () {
    $("#purchase-form").addEventListener("reset", function () { window.setTimeout(function () { $("#purchase-supplier").innerHTML = supplierOptions(""); }, 0); });
  });
})();
