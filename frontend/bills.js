/* Saved bill history and the existing return/void workflows. */
(function () {
  "use strict";
  const H = { rows: [], bill: null, returns: [], preview: null, busy: false };
  const $ = (s) => document.querySelector(s);
  const fmtDate = (s) => String(s || "").replace("T", " ");
  const who = (id) => { const c = S.receiptCustomers.find((x) => Number(x.id) === Number(id)); return c ? c.name : (id ? "Customer" : "Walk-in customer"); };
  const canAct = () => window.axomUser && window.axomUser.role !== "viewer";
  const approverOptions = () => S.users.filter((u) => ["owner", "manager"].includes(u.role));
  const moneyText = (n) => money(Number(n || 0));

  function historyRows() {
    const q = $("#bill-history-search").value.trim().toLowerCase();
    const rows = H.rows.filter((b) => (String(b.invoice_no) + " " + who(b.customer_id)).toLowerCase().includes(q));
    $("#bill-history-count").textContent = rows.length + " bills";
    $("#bill-history-rows").innerHTML = rows.length ? rows.map((b) => {
      const voided = Boolean(b.voided);
      const returned = Number(b.returned_qty_milli || 0), sold = Number(b.sold_qty_milli || 0);
      const status = voided ? "Voided" : returned >= sold && returned > 0 ? "Returned" : returned > 0 ? "Partially returned" : b.status;
      const badge = voided ? " bad" : status === "Partially returned" ? " soon" : "";
      return '<tr><td>' + esc(b.invoice_no) + '</td><td>' + esc(fmtDate(b.bill_at)) + '</td><td>' + esc(who(b.customer_id)) +
        '</td><td><span class="badge' + badge + '">' + esc(status) + '</span></td><td class="amount">' + moneyText(b.net_total) +
        '</td><td class="bill-actions"><button type="button" class="purchase-action" data-bill-open="' + b.id + '">View</button><button type="button" class="purchase-action" data-bill-print="' + b.id + '" data-format="80mm">Print</button></td></tr>';
    }).join("") : '<tr><td colspan="6" class="empty">No saved bills match that search.</td></tr>';
  }

  async function loadBills() {
    $("#bill-history-rows").innerHTML = '<tr><td colspan="6" class="empty">Loading saved bills…</td></tr>';
    try { H.rows = await api("/api/bills?limit=100"); historyRows(); }
    catch (e) { $("#bill-history-rows").innerHTML = '<tr><td colspan="6" class="empty error">' + esc(e.message) + '</td></tr>'; }
  }

  function approvalMarkup() {
    const current = window.axomUser;
    if (current && ["owner", "manager"].includes(current.role)) return '<input type="hidden" name="approved_by" value="' + Number(current.id) + '"><small>Approval: ' + esc(current.name) + ' (' + esc(current.role) + ')</small>';
    const options = approverOptions();
    return '<label class="field">Manager/owner approval *<select name="approved_by" required><option value="">Choose approver</option>' + options.map((u) => '<option value="' + Number(u.id) + '">' + esc(u.name) + ' (' + esc(u.role) + ')</option>').join("") + '</select></label><label class="field">Approver PIN *<input name="approver_pin" type="password" inputmode="numeric" maxlength="6" autocomplete="off" required></label>';
  }

  function refundOptions() {
    const customer = H.bill && H.bill.customer_id;
    return '<option value="cash">Cash refund</option><option value="upi">UPI refund</option><option value="card">Card refund</option>' + (customer ? '<option value="credit_adjust">Adjust customer credit</option>' : "");
  }

  function renderDetail() {
    const b = H.bill;
    if (!b) { $("#bill-detail").hidden = true; return; }
    const isVoided = Boolean(b.voided), returnable = b.lines.reduce((n, x) => n + Number(x.returnable_qty_milli || 0), 0);
    const returnsSupported = b.lines.every((x) => Number(x.igst || 0) === 0);
    const returnsHtml = H.returns.length ? '<div class="bill-return-history"><h3>Credit notes · recorded sales returns</h3>' + H.returns.map((r) => '<p><b>' + esc(r.return_no) + '</b> · ' + esc(fmtDate(r.return_at)) + ' · ' + moneyText(r.refund_amount) + (r.reason ? ' · ' + esc(r.reason) : "") + ' <button type="button" class="purchase-action" data-credit-note="' + Number(r.id) + '">Print credit note</button></p>').join("") + '</div>' : "";
    const lines = b.lines.map((x) => '<tr><td>' + esc(x.product) + '<div class="mini">' + esc(x.hsn || "") + '</div></td><td>' + qtext(x.qty_milli) + ' ' + esc(x.unit || "") + '</td><td>' + moneyText(x.line_total) + '</td><td>' + qtext(x.returned_qty_milli) + '</td><td>' + qtext(x.returnable_qty_milli) + '</td></tr>').join("");
    const methods = b.payments.map((p) => '<div><span>' + esc(p.mode) + '</span><b>' + moneyText(p.amount) + '</b></div>').join("");
    $("#bill-detail").hidden = false;
    $("#bill-detail").innerHTML = '<div class="panel-head"><div><h2>Bill ' + esc(b.invoice_no) + (isVoided ? ' <span class="badge bad">Voided</span>' : "") + '</h2><p>' + esc(fmtDate(b.bill_at)) + ' · ' + esc(who(b.customer_id)) + '</p></div><button type="button" class="link" data-bill-close>Close</button></div>' +
      '<div class="bill-detail-actions"><details class="invoice-print-menu"><summary class="secondary">Print A5 tax invoice</summary><div class="invoice-print-options"><div><b>Landscape</b><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5" data-copy="original">Original</button><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5" data-copy="duplicate">Duplicate</button></div><div><b>Portrait</b><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5_portrait" data-copy="original">Original</button><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5_portrait" data-copy="duplicate">Duplicate</button></div></div></details><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="80mm">Print 80 mm</button><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="a5">Print A5 receipt</button>' +
      (canAct() && b.status === "posted" && !isVoided && returnable > 0 && returnsSupported ? '<button type="button" class="secondary" data-return-open>Record return</button><button type="button" class="secondary danger" data-void-open>Void bill</button>' : "") + '</div>' +
      (canAct() && !returnsSupported ? '<p class="form-hint">Returns and voids for inter-state sales are not supported yet.</p>' : "") +
      '<div class="table-wrap"><table class="master-table"><thead><tr><th>ITEM</th><th>SOLD</th><th class="amount">LINE TOTAL</th><th>RETURNED</th><th>RETURNABLE</th></tr></thead><tbody>' + lines + '</tbody></table></div>' +
      '<div class="bill-total-row"><span>Bill total</span><b>' + moneyText(b.net_total) + '</b></div><div class="bill-payments"><b>Payment</b>' + methods + (Number(b.credit_due) ? '<div><span>Credit due</span><b>' + moneyText(b.credit_due) + '</b></div>' : "") + '</div>' + returnsHtml +
      '<section id="bill-return-form" class="bill-action-form" hidden></section><section id="bill-void-form" class="bill-action-form" hidden></section>';
  }

  async function openBill(id) {
    try {
      H.bill = await api("/api/bills/" + Number(id));
      const listed = H.rows.find((x) => Number(x.id) === Number(id)); if (listed) listed.voided = Boolean(H.bill.voided);
      H.returns = await api("/api/returns?bill_id=" + Number(id));
      renderDetail();
      $("#bill-detail").scrollIntoView({ behavior: "smooth", block: "start" });
      historyRows();
    } catch (e) { notice("Could not open bill: " + e.message); }
  }

  function openReturnForm() {
    H.preview = null;
    const target = $("#bill-return-form"); target.hidden = false;
    target.innerHTML = '<h3>Record a return</h3><p class="form-hint">Enter quantities to return. The server calculates the refund from the saved bill values.</p><form id="bill-return-submit"><div class="table-wrap"><table class="master-table"><thead><tr><th>ITEM</th><th>SOLD</th><th>RETURNABLE</th><th>RETURN QTY</th></tr></thead><tbody>' +
      H.bill.lines.filter((x) => Number(x.returnable_qty_milli) > 0).map((x) => '<tr><td>' + esc(x.product) + '</td><td>' + qtext(x.qty_milli) + ' ' + esc(x.unit || "") + '</td><td>' + qtext(x.returnable_qty_milli) + '</td><td><input class="bill-return-qty" data-line-id="' + x.id + '" data-max="' + x.returnable_qty_milli + '" inputmode="decimal" placeholder="0" aria-label="Return quantity for ' + esc(x.product) + '"></td></tr>').join("") +
      '</tbody></table></div><div class="form-grid"><label class="field">Refund method<select name="refund_mode">' + refundOptions() + '</select></label><label class="field">Reason (optional)<input name="reason" maxlength="200"></label></div>' + approvalMarkup() + '<div class="bill-action-buttons"><button type="button" class="secondary" data-return-preview>Preview refund</button><button type="submit" class="primary" data-return-save disabled>Confirm return</button><button type="button" class="link" data-action-cancel>Cancel</button></div><div class="bill-preview-result" id="return-preview-result" aria-live="polite"></div></form>';
  }

  function returnBody(form) {
    const lines = Array.from(form.querySelectorAll(".bill-return-qty")).map((input) => {
      const qty = parseQty(input.value || "0");
      if (qty === null || qty < 0 || qty > Number(input.dataset.max)) throw new Error("Return quantities must be valid and no more than the returnable quantity.");
      const id = Number(input.dataset.lineId);
      return qty ? { bill_line_id: id, qty_milli: qty } : null;
    }).filter(Boolean);
    if (!lines.length) throw new Error("Enter a return quantity for at least one item.");
    const data = new FormData(form);
    return { bill_id: Number(H.bill.id), refund_mode: data.get("refund_mode"), reason: String(data.get("reason") || "").trim() || null,
      approved_by: Number(data.get("approved_by")) || null, approver_pin: String(data.get("approver_pin") || "") || null, lines };
  }

  async function previewReturn() {
    const form = $("#bill-return-submit");
    try {
      const body = returnBody(form);
      const result = await api("/api/returns/preview", { method: "POST", body: JSON.stringify(body) });
      H.preview = JSON.stringify(body);
      $("#return-preview-result").innerHTML = '<b>Refund preview: ' + moneyText(result.refund_amount) + '</b> · Taxable ' + moneyText(result.taxable) + ' · GST ' + moneyText(Number(result.cgst || 0) + Number(result.sgst || 0));
      form.querySelector("[data-return-save]").disabled = false;
    } catch (e) { H.preview = null; form.querySelector("[data-return-save]").disabled = true; $("#return-preview-result").textContent = e.message; }
  }

  async function saveReturn(event) {
    event.preventDefault(); if (H.busy) return;
    const form = event.target;
    try {
      const body = returnBody(form);
      if (!H.preview || H.preview !== JSON.stringify(body)) { notice("Preview this return again before confirming."); form.querySelector("[data-return-save]").disabled = true; return; }
      H.busy = true; form.querySelector("[data-return-save]").disabled = true;
      const r = await api("/api/returns", { method: "POST", body: JSON.stringify(body) });
      notice("Return " + r.return_no + " recorded · " + moneyText(r.refund_amount), true);
      await loadBills(); await openBill(H.bill.id);
    } catch (e) { notice("Return not recorded: " + e.message); }
    finally { H.busy = false; }
  }

  function openVoidForm() {
    const target = $("#bill-void-form"); target.hidden = false;
    target.innerHTML = '<h3>Void bill</h3><p class="form-hint">This reverses all quantities still unreturned and cannot be undone. The server will post the reversal.</p><form id="bill-void-submit"><div class="form-grid"><label class="field">Refund method<select name="refund_mode">' + refundOptions() + '</select></label><label class="field">Reason *<input name="reason" maxlength="200" required></label></div>' + approvalMarkup() + '<div class="bill-action-buttons"><button type="submit" class="primary">Void bill</button><button type="button" class="link" data-action-cancel>Cancel</button></div></form>';
  }

  async function saveVoid(event) {
    event.preventDefault(); if (H.busy) return;
    const form = event.target, data = new FormData(form), reason = String(data.get("reason") || "").trim();
    if (!reason) { notice("Enter a reason for the void."); return; }
    if (!window.confirm("Void bill " + H.bill.invoice_no + "? This posts a reversal for all remaining quantities.")) return;
    const body = { refund_mode: data.get("refund_mode"), reason, approved_by: Number(data.get("approved_by")) || null, approver_pin: String(data.get("approver_pin") || "") || null };
    H.busy = true;
    try {
      const result = await api("/api/bills/" + Number(H.bill.id) + "/void", { method: "POST", body: JSON.stringify(body) });
      notice("Bill voided · reversal " + result.return.return_no, true);
      await loadBills(); await openBill(H.bill.id);
    } catch (e) { notice("Bill not voided: " + e.message); }
    finally { H.busy = false; }
  }

  document.addEventListener("click", (event) => {
    const pane = event.target.closest("[data-sales-pane]");
    if (pane) {
      const history = pane.dataset.salesPane === "history";
      document.querySelectorAll("[data-sales-pane]").forEach((b) => b.classList.toggle("active", b === pane));
      $("#sales-register").hidden = history; $("#sales-history").hidden = !history;
      if (history) loadBills(); return;
    }
    if (event.target.closest("#bill-history-refresh")) { loadBills(); return; }
    const print = event.target.closest("[data-bill-print]");
    if (print) { const menu = print.closest("details"); if (menu) menu.open = false; window.open("/api/bills/" + Number(print.dataset.billPrint) + "/print?format=" + encodeURIComponent(print.dataset.format || "80mm") + ((print.dataset.format === "invoice_a5" || print.dataset.format === "invoice_a5_portrait") && print.dataset.copy ? "&copy=" + encodeURIComponent(print.dataset.copy) : ""), "_blank", "noopener"); return; }
    const creditNote = event.target.closest("[data-credit-note]");
    if (creditNote) { window.open("/api/returns/" + Number(creditNote.dataset.creditNote) + "/credit-note", "_blank", "noopener"); return; }
    const open = event.target.closest("[data-bill-open]"); if (open) { openBill(Number(open.dataset.billOpen)); return; }
    if (event.target.closest("[data-bill-close]")) { H.bill = null; $("#bill-detail").hidden = true; return; }
    if (event.target.closest("[data-return-open]")) { openReturnForm(); return; }
    if (event.target.closest("[data-void-open]")) { openVoidForm(); return; }
    if (event.target.closest("[data-action-cancel]")) { event.target.closest(".bill-action-form").hidden = true; H.preview = null; return; }
    if (event.target.closest("[data-return-preview]")) { previewReturn(); return; }
  });
  document.addEventListener("input", (event) => {
    if (event.target.matches("#bill-history-search")) historyRows();
    if (event.target.matches(".bill-return-qty")) { H.preview = null; const form = $("#bill-return-submit"); if (form) form.querySelector("[data-return-save]").disabled = true; }
  });
  document.addEventListener("submit", (event) => {
    if (event.target.id === "bill-return-submit") saveReturn(event);
    if (event.target.id === "bill-void-submit") saveVoid(event);
  });
})();
