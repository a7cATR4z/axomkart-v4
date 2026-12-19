/* Supplier payments, payment allocations, and purchase returns. Server owns all posting calculations. */
(function () {
  "use strict";
  const L = { pane: "bills", suppliers: [], balances: [], outstanding: [], unallocated: [], payments: [], purchases: [], items: [], returns: [], payment: null, selectedPurchase: null, busy: false };
  const pendingPaymentKeys = new Map();
  const pendingPurchaseReturnKeys = new Map();
  const PURCHASE_RETURN_KEY_STORAGE = "axomkart.purchase-return.pending-keys.v1";
  const $ = (s) => document.querySelector(s);
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const money = (n) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format((Number(n) || 0) / 100);
  const qtyText = (n) => (Number(n || 0) / 1000).toFixed(3).replace(/\.?0+$/, "") || "0";
  const errorText = (d, fallback) => Array.isArray(d) ? d.map((x) => (x.loc ? x.loc.slice(1).join(".") + ": " : "") + (x.msg || "Invalid input")).join("; ") : (typeof d === "string" && d ? d : fallback);
  async function api(path, options) {
    const config = Object.assign({}, options || {});
    config.headers = Object.assign({ "Content-Type": "application/json" }, config.headers || {});
    let r;
    try { r = await window.fetch(path, config); }
    catch (lost) { lost.noResponse = true; throw lost; }   // no HTTP response: the server may or may not have acted
    let d = {}; try { d = await r.json(); } catch (_) { /* empty body */ }
    if (!r.ok) { const error = new Error(errorText(d.detail, "Request failed (" + r.status + ")")); error.status = r.status; throw error; }
    if (r.headers && r.headers.get && r.headers.get("Idempotent-Replay") === "true" && d && typeof d === "object") d._idempotentReplay = true;
    return d;
  }
  function notify(message, ok) {
    const n = $("#purchase-notice"); n.textContent = message; n.hidden = false;
    n.className = "master-notice" + (ok ? " success" : ""); n.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  function parseMoney(value) {
    return window.AxomKartMoney.parse(value);
  }
  function freshPaymentKey() {
    return window.crypto && window.crypto.randomUUID ? window.crypto.randomUUID() : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
  }
  function storedPurchaseReturnKeys() {
    try {
      const value = JSON.parse(window.sessionStorage.getItem(PURCHASE_RETURN_KEY_STORAGE) || "{}");
      return value && typeof value === "object" && !Array.isArray(value) ? value : {};
    } catch (_) { return {}; }
  }
  function keyForPurchaseReturn(payload) {
    const signature = JSON.stringify(payload);
    let key = pendingPurchaseReturnKeys.get(signature);
    if (!key) key = storedPurchaseReturnKeys()[signature];
    if (!key) key = freshPaymentKey();
    pendingPurchaseReturnKeys.set(signature, key);
    const stored = storedPurchaseReturnKeys(); stored[signature] = key;
    try { window.sessionStorage.setItem(PURCHASE_RETURN_KEY_STORAGE, JSON.stringify(stored)); } catch (_) { /* same-page retries still use the Map */ }
    return { signature, key };
  }
  function clearPurchaseReturnKey(signature) {
    pendingPurchaseReturnKeys.delete(signature);
    const stored = storedPurchaseReturnKeys(); delete stored[signature];
    try {
      if (Object.keys(stored).length) window.sessionStorage.setItem(PURCHASE_RETURN_KEY_STORAGE, JSON.stringify(stored));
      else window.sessionStorage.removeItem(PURCHASE_RETURN_KEY_STORAGE);
    } catch (_) { /* key expires with this page if storage is unavailable */ }
  }
  function keyForPayment(payload) {
    const signature = JSON.stringify(payload);
    let key = pendingPaymentKeys.get(signature);
    if (!key) { key = freshPaymentKey(); pendingPaymentKeys.set(signature, key); }
    return { signature, key };
  }
  function parseQty(value) {
    const s = String(value || "").trim(); if (!/^\d+(?:\.\d{0,3})?$/.test(s)) return null;
    const a = s.split("."), n = Number(a[0]) * 1000 + Number(((a[1] || "") + "000").slice(0, 3));
    return Number.isSafeInteger(n) ? n : null;
  }
  function supplier(id) { return L.suppliers.find((s) => Number(s.id) === Number(id)); }
  function purchase(id) { return L.purchases.find((p) => Number(p.id) === Number(id)); }
  function fillSuppliers(select, first) {
    select.innerHTML = '<option value="">' + esc(first) + '</option>' + L.suppliers.map((s) => '<option value="' + s.id + '">' + esc(s.name) + (s.code ? ' · ' + esc(s.code) : "") + '</option>').join("");
  }
  function fillPaymentPurchaseOptions(supplierId, select, selected) {
    const rows = L.outstanding.filter((p) => Number(p.supplier_id) === Number(supplierId) && Number(p.outstanding) > 0);
    select.innerHTML = '<option value="">Leave unallocated</option>' + rows.map((p) => '<option value="' + p.purchase_id + '"' + (Number(selected) === Number(p.purchase_id) ? " selected" : "") + '>' +
      esc(p.bill_no) + ' · due ' + money(p.outstanding) + (p.due_date ? ' · ' + esc(p.due_date) : "") + '</option>').join("");
  }
  function renderOutstanding() {
    const rows = L.outstanding;
    $("#supplier-outstanding-rows").innerHTML = rows.length ? rows.map((p) => {
      const s = supplier(p.supplier_id);
      return '<tr><td>' + esc(p.bill_no) + '<div class="mini">Purchase #' + p.purchase_id + '</div></td><td>' + esc(s ? s.name : "Supplier") +
        '</td><td>' + esc(p.due_date || "—") + '</td><td class="amount">' + money(p.outstanding) + '</td><td><button type="button" class="purchase-action" data-allocate-bill="' + p.purchase_id + '" data-supplier-id="' + p.supplier_id + '">Select</button></td></tr>';
    }).join("") : '<tr><td colspan="5" class="empty">No posted credit purchases have an outstanding balance.</td></tr>';
  }
  function renderPayments() {
    $("#supplier-payment-count").textContent = L.payments.length + " payments";
    $("#supplier-payment-rows").innerHTML = L.payments.length ? [...L.payments].reverse().map((p) => {
      const s = supplier(p.supplier_id);
      return '<tr><td>' + esc(p.payment_no) + '</td><td>' + esc(p.paid_at) + '</td><td>' + esc(s ? s.name : "Supplier") + '</td><td>' + esc(p.mode) +
        '</td><td class="amount">' + money(p.amount) + '</td><td class="amount">' + money(p.unallocated) + '</td><td><button type="button" class="purchase-action" data-payment-view="' + p.id + '">View / allocate</button></td></tr>';
    }).join("") : '<tr><td colspan="7" class="empty">No supplier payments recorded yet.</td></tr>';
  }
  function renderPaymentDetail() {
    const p = L.payment, box = $("#supplier-payment-detail");
    if (!p) { box.hidden = true; return; }
    box.hidden = false;
    const s = supplier(p.supplier_id), allocations = p.allocations || [];
    box.innerHTML = '<div class="panel-head"><div><h2>' + esc(p.payment_no) + '</h2><p>' + esc(p.paid_at) + ' · ' + esc(s ? s.name : "Supplier") + ' · ' + esc(p.mode) + '</p></div><div><button type="button" class="purchase-action" data-payment-print="' + Number(p.id) + '">Print voucher</button> <button type="button" class="link" data-payment-close>Close</button></div></div>' +
      '<div class="supplier-payment-summary"><div><span>Payment</span><b>' + money(p.amount) + '</b></div><div><span>Allocated</span><b>' + money(p.amount - p.unallocated) + '</b></div><div><span>Unallocated</span><b>' + money(p.unallocated) + '</b></div></div>' +
      (p.notes ? '<p class="form-hint">Notes: ' + esc(p.notes) + '</p>' : "") +
      '<h3>Bill allocations</h3><div class="table-wrap"><table class="master-table"><thead><tr><th>PURCHASE</th><th class="amount">ALLOCATED</th><th>DATE</th></tr></thead><tbody>' +
      (allocations.length ? allocations.map((a) => { const pu = purchase(a.purchase_id); return '<tr><td>' + esc(pu ? pu.bill_no : "Purchase #" + a.purchase_id) + '</td><td class="amount">' + money(a.amount) + '</td><td>' + esc(a.allocated_at) + '</td></tr>'; }).join("") : '<tr><td colspan="3" class="empty">This payment has not been allocated to a bill.</td></tr>') +
      '</tbody></table></div>' + (p.unallocated > 0 ? '<form id="supplier-allocation-form" class="supplier-allocation-form"><h3>Allocate remaining payment</h3><div class="form-grid"><label class="field">Outstanding credit bill *<select name="purchase_id" required><option value="">Choose bill</option>' +
        L.outstanding.filter((x) => Number(x.supplier_id) === Number(p.supplier_id) && Number(x.outstanding) > 0).map((x) => '<option value="' + x.purchase_id + '">' + esc(x.bill_no) + ' · due ' + money(x.outstanding) + '</option>').join("") +
        '</select></label><label class="field">Allocate amount (₹) *<input name="amount" inputmode="decimal" placeholder="0.00" required></label></div><button type="submit" class="primary">Allocate payment</button></form>' : '<p class="form-hint">This payment is fully allocated.</p>');
  }
  function renderPurchaseReturns() {
    $("#purchase-return-count").textContent = L.returns.length + " returns";
    $("#purchase-return-rows").innerHTML = L.returns.length ? [...L.returns].reverse().map((r) => {
      const pu = purchase(r.purchase_id), s = supplier(r.supplier_id);
      return '<tr><td>' + esc(r.return_no) + '</td><td>' + esc(r.return_at) + '</td><td>' + esc(pu ? pu.bill_no : "Purchase #" + r.purchase_id) +
        '</td><td>' + esc(s ? s.name : "Supplier") + '</td><td>' + esc(r.settlement_mode.replace("_", " ")) + '</td><td class="amount">' + money(r.total) + '</td><td><button type="button" class="purchase-action" data-debit-note="' + Number(r.id) + '">Print debit note</button></td></tr>';
    }).join("") : '<tr><td colspan="7" class="empty">No purchase returns recorded yet.</td></tr>';
  }
  function renderPurchaseOptions(selected) {
    const select = $("#pr-purchase"), rows = L.purchases.filter((p) => p.status === "posted");
    select.innerHTML = '<option value="">Choose posted supplier bill</option>' + rows.map((p) => {
      const s = supplier(p.supplier_id);
      return '<option value="' + p.id + '"' + (Number(selected) === Number(p.id) ? " selected" : "") + '>' + esc(p.bill_no) + ' · ' + esc(s ? s.name : "Supplier") + ' · ' + money(p.total) + '</option>';
    }).join("");
  }
  async function loadPurchaseLines(id) {
    L.selectedPurchase = null; $("#purchase-return-lines").innerHTML = '<div class="empty">Loading purchase lines…</div>';
    if (!id) { $("#purchase-return-lines").innerHTML = '<div class="empty">Choose a posted supplier bill.</div>'; return; }
    try {
      const [p, returnHeaders] = await Promise.all([api("/api/purchases/" + Number(id)), api("/api/purchase-returns?purchase_id=" + Number(id))]);
      // The list endpoint returns headers only. Load each return's detail before calculating quantities
      // already returned; otherwise the UI could offer an over-return that the server would reject.
      const returns = await Promise.all(returnHeaders.map((r) => api("/api/purchase-returns/" + Number(r.id))));
      L.selectedPurchase = p;
      const returned = new Map();
      returns.forEach((r) => {
        (r.lines || []).forEach((line) => {
          const lineId = Number(line.purchase_line_id);
          returned.set(lineId, (returned.get(lineId) || 0) + Number(line.qty_milli));
        });
      });
      const options = p.lines.map((line) => {
        const item = L.items.find((x) => Number(x.id) === Number(line.item_id)), prior = returned.get(Number(line.id)) || 0, remaining = Math.max(0, Number(line.qty_milli) - prior);
        return '<tr><td>' + esc(item ? item.name : "Item #" + line.item_id) + '<div class="mini">' + esc(item ? item.sku : "") + '</div></td><td>' + qtyText(line.qty_milli) + ' ' + esc(item ? item.unit : "") +
          '</td><td>' + qtyText(prior) + '</td><td>' + qtyText(remaining) + '</td><td>' + money(line.unit_cost) + '</td><td><input type="text" inputmode="decimal" class="purchase-return-qty" data-return-line="' + line.id + '" data-max="' + remaining + '" data-fraction="' + (item && item.allow_fraction ? '1' : '0') + '" placeholder="' + (item && item.allow_fraction ? '0.000' : '0') + '"' + (remaining <= 0 ? ' disabled' : '') + '></td></tr>';
      }).join("");
      $("#purchase-return-lines").innerHTML = p.lines.length ? '<div class="table-wrap"><table class="master-table"><thead><tr><th>ITEM</th><th>PURCHASED</th><th>RETURNED</th><th>AVAILABLE</th><th>UNIT COST</th><th>RETURN QTY</th></tr></thead><tbody>' + options + '</tbody></table></div>' : '<div class="empty">This purchase has no lines.</div>';
      const credit = p.payment_mode === "credit", outstanding = L.outstanding.find((x) => Number(x.purchase_id) === Number(p.id));
      const creditOption = $("#purchase-return-form [name=settlement_mode] option[value=credit_adjust]");
      creditOption.disabled = !credit || !outstanding || Number(outstanding.outstanding) <= 0;
      if (creditOption.disabled && $("#purchase-return-form [name=settlement_mode]").value === "credit_adjust") $("#purchase-return-form [name=settlement_mode]").value = "";
      $("#purchase-return-hint").textContent = credit ? (outstanding && Number(outstanding.outstanding) > 0 ? "Credit adjustment is limited to the amount still outstanding on this bill. A cash, UPI, or bank refund does not reduce what is owed on this bill, so use credit adjust for the unpaid part. The server calculates return values from the saved bill." : "This credit bill has no balance left to adjust. Choose cash, UPI, or bank for a supplier refund. The server calculates return values from the saved bill.") : "This purchase was paid by " + p.payment_mode + ". Credit adjustment is unavailable; select cash, UPI, or bank. The server calculates return values from the saved bill.";
    } catch (e) { $("#purchase-return-lines").innerHTML = '<div class="empty error">' + esc(e.message) + '</div>'; }
  }
  function setPane(pane, refresh) {
    L.pane = pane;
    document.querySelectorAll("[data-purchase-pane]").forEach((b) => { const active = b.dataset.purchasePane === pane; b.classList.toggle("active", active); b.setAttribute("aria-selected", active ? "true" : "false"); });
    $("#purchase-bills-pane").hidden = pane !== "bills";
    $("#supplier-payments-pane").hidden = pane !== "payments";
    $("#purchase-returns-pane").hidden = pane !== "returns";
    $("#purchase-new").hidden = pane !== "bills";
    if (pane !== "bills" && refresh !== false) loadSupplierLedgerView();
  }
  async function loadSupplierLedgerView() {
    try {
      const data = await Promise.all([api("/api/suppliers"), api("/api/payables/balances"), api("/api/payables/outstanding"), api("/api/payables/unallocated"),
        api("/api/supplier-payments"), api("/api/purchases?status=posted"), api("/api/items"), api("/api/purchase-returns")]);
      L.suppliers = data[0]; L.balances = data[1]; L.outstanding = data[2]; L.unallocated = data[3];
      L.purchases = data[5]; L.items = data[6]; L.returns = data[7];
      L.payments = await Promise.all(data[4].map((payment) => api("/api/supplier-payments/" + Number(payment.id))));
      fillSuppliers($("#sp-supplier"), "Choose supplier"); renderOutstanding(); renderPayments(); renderPurchaseReturns(); renderPurchaseOptions($("#pr-purchase").value);
      const selectedPaymentSupplier = $("#sp-supplier").value;
      if (selectedPaymentSupplier) fillPaymentPurchaseOptions(selectedPaymentSupplier, $("#sp-purchase"), $("#sp-purchase").value);
      if ($("#supplier-payment-detail").dataset.paymentId) await openPayment(Number($("#supplier-payment-detail").dataset.paymentId));
      if ($("#pr-purchase").value) await loadPurchaseLines($("#pr-purchase").value);
    } catch (e) { notify("Could not load supplier activity: " + e.message, false); }
  }
  async function openPayment(id) {
    try {
      L.payment = await api("/api/supplier-payments/" + Number(id)); $("#supplier-payment-detail").dataset.paymentId = String(id); renderPaymentDetail();
      $("#supplier-payment-detail").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (e) { notify("Could not open supplier payment: " + e.message, false); }
  }
  async function savePayment(event) {
    event.preventDefault(); if (L.busy) return;
    const form = event.target, supplierId = Number(form.elements.supplier_id.value), amount = parseMoney(form.elements.amount.value), purchaseId = Number(form.elements.purchase_id.value) || null;
    if (!supplierId || !amount || amount <= 0) { notify("Choose a supplier and enter a valid payment amount.", false); return; }
    const body = { supplier_id: supplierId, amount, mode: form.elements.mode.value, notes: form.elements.notes.value.trim() || null, allocations: [] };
    if (purchaseId) {
      const allocation = parseMoney(form.elements.allocation_amount.value);
      if (!allocation || allocation <= 0 || allocation > amount) { notify("Enter an allocation greater than zero and no more than the payment amount.", false); return; }
      body.allocations.push({ purchase_id: purchaseId, amount: allocation });
    }
    const s = supplier(supplierId); if (!window.confirm("Record " + money(amount) + " paid to " + (s ? s.name : "this supplier") + " by " + body.mode + "? This posts a permanent payment entry.")) return;
    L.busy = true;
    try {
      const pending = keyForPayment(body);
      const saved = await api("/api/supplier-payments", { method: "POST", headers: { "Idempotency-Key": pending.key }, body: pending.signature });
      pendingPaymentKeys.delete(pending.signature);
      form.reset(); $("#sp-purchase").innerHTML = '<option value="">Leave unallocated</option>'; $("#sp-allocation-amount").disabled = true;
      await loadSupplierLedgerView(); await openPayment(saved.id); notify("Supplier payment " + saved.payment_no + " recorded · " + money(saved.amount), true);
    } catch (e) { notify("Payment not recorded: " + e.message, false); }
    finally { L.busy = false; }
  }
  async function allocatePayment(event) {
    event.preventDefault(); if (L.busy || !L.payment) return;
    const form = event.target, purchaseId = Number(form.elements.purchase_id.value), amount = parseMoney(form.elements.amount.value);
    if (!purchaseId || !amount || amount <= 0 || amount > L.payment.unallocated) { notify("Choose an outstanding bill and enter an amount up to the unallocated payment balance.", false); return; }
    L.busy = true;
    try {
      await api("/api/supplier-payments/" + Number(L.payment.id) + "/allocations", { method: "POST", body: JSON.stringify({ purchase_id: purchaseId, amount }) });
      await loadSupplierLedgerView(); await openPayment(L.payment.id); notify("Payment allocation saved.", true);
    } catch (e) { notify("Allocation not saved: " + e.message, false); }
    finally { L.busy = false; }
  }
  function returnPayload(form) {
    const lines = Array.from(form.querySelectorAll(".purchase-return-qty")).map((input) => {
      const qty = parseQty(input.value || "0");
      if (qty === null || qty < 0 || qty > Number(input.dataset.max)) throw new Error("Return quantities must be valid and no more than the available quantity.");
      if (qty % 1000 !== 0 && input.dataset.fraction !== "1") throw new Error("This item can only be returned in whole units.");
      return qty ? { purchase_line_id: Number(input.dataset.returnLine), qty_milli: qty } : null;
    }).filter(Boolean);
    if (!lines.length) throw new Error("Enter a return quantity for at least one item.");
    if (!form.elements.settlement_mode.value) throw new Error("Choose how the supplier settles this return.");
    return { purchase_id: Number(form.elements.purchase_id.value), settlement_mode: form.elements.settlement_mode.value,
      reason: form.elements.reason.value.trim() || null, lines };
  }
  async function savePurchaseReturn(event) {
    event.preventDefault(); if (L.busy) return;
    const form = event.target; let pending = null;
    try {
      const body = returnPayload(form), p = L.selectedPurchase, supplierName = supplier(p.supplier_id)?.name || "supplier";
      const names = body.lines.map((line) => { const found = p.lines.find((x) => Number(x.id) === line.purchase_line_id), item = L.items.find((x) => Number(x.id) === Number(found.item_id)); return qtyText(line.qty_milli) + " " + (item ? item.name : "item"); }).join(", ");
      if (!window.confirm("Post a purchase return to " + supplierName + " for " + names + " using " + body.settlement_mode.replace("_", " ") + "? The server will calculate the return amount from the original bill, reduce stock, and post the accounting entry. This cannot be edited.")) return;
      L.busy = true;
      pending = keyForPurchaseReturn(body);
      const result = await api("/api/purchase-returns", { method: "POST", headers: { "Idempotency-Key": pending.key }, body: JSON.stringify(body) });
      clearPurchaseReturnKey(pending.signature);
      form.elements.reason.value = ""; form.elements.settlement_mode.value = "";
      await loadSupplierLedgerView(); await loadPurchaseLines(body.purchase_id);
      notify(result._idempotentReplay
        ? "This return was already posted as " + result.return_no + "; no new return was made · " + money(result.total)
        : "Purchase return " + result.return_no + " posted · " + money(result.total), true);
    } catch (e) {
      if (e && e.noResponse) {
        // Keep the same key for this exact body; after reload the same intent can replay instead of posting twice.
        await loadSupplierLedgerView();
        notify("Could not confirm whether the return was posted. The same request can be retried safely; check Posted purchase returns before changing it.", false);
      } else {
        if (pending && Number(e && e.status) >= 400 && Number(e.status) < 500) clearPurchaseReturnKey(pending.signature);
        notify("Purchase return not posted: " + e.message, false);
      }
    }
    finally { L.busy = false; }
  }
  document.addEventListener("click", (event) => {
    const nav = event.target.closest('[data-view="purchases"]'); if (nav) { if (L.pane !== "bills") loadSupplierLedgerView(); return; }
    const tab = event.target.closest("[data-purchase-pane]"); if (tab) { setPane(tab.dataset.purchasePane); return; }
    const view = event.target.closest("[data-payment-view]"); if (view) { openPayment(Number(view.dataset.paymentView)); return; }
    const debitNote = event.target.closest("[data-debit-note]"); if (debitNote) { window.open("/api/purchase-returns/" + Number(debitNote.dataset.debitNote) + "/debit-note", "_blank", "noopener"); return; }
    const paymentPrint = event.target.closest("[data-payment-print]"); if (paymentPrint) { window.open("/api/supplier-payments/" + Number(paymentPrint.dataset.paymentPrint) + "/voucher", "_blank", "noopener"); return; }
    if (event.target.closest("[data-payment-close]")) { L.payment = null; $("#supplier-payment-detail").hidden = true; $("#supplier-payment-detail").dataset.paymentId = ""; return; }
    const bill = event.target.closest("[data-allocate-bill]"); if (bill) {
      setPane("payments", false);
      loadSupplierLedgerView().then(() => {
        $("#sp-supplier").value = bill.dataset.supplierId;
        fillPaymentPurchaseOptions(bill.dataset.supplierId, $("#sp-purchase"), bill.dataset.allocateBill);
        const due = L.outstanding.find((x) => Number(x.purchase_id) === Number(bill.dataset.allocateBill));
        if (due) { $("#sp-allocation-amount").disabled = false; $("#sp-allocation-amount").value = (Number(due.outstanding) / 100).toFixed(2); }
        $("#supplier-payment-form").scrollIntoView({ behavior: "smooth", block: "center" });
      }); return;
    }
  });
  document.addEventListener("change", (event) => {
    if (event.target.id === "sp-supplier") { fillPaymentPurchaseOptions(event.target.value, $("#sp-purchase")); $("#sp-allocation-amount").value = ""; $("#sp-allocation-amount").disabled = !$("#sp-purchase").value; }
    if (event.target.id === "sp-purchase") $("#sp-allocation-amount").disabled = !event.target.value;
    if (event.target.id === "pr-purchase") loadPurchaseLines(event.target.value);
  });
  document.addEventListener("submit", (event) => {
    if (event.target.id === "supplier-payment-form") savePayment(event);
    if (event.target.id === "supplier-allocation-form") allocatePayment(event);
    if (event.target.id === "purchase-return-form") savePurchaseReturn(event);
  });
  window.loadSupplierLedgerView = loadSupplierLedgerView;
})();
