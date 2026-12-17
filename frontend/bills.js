/* Saved bill history and the existing return/void workflows. */
(function () {
  "use strict";
  const H = { rows: [], bill: null, returns: [], preview: null, busy: false, pendingActions: [], loadId: 0, searchTimer: null };
  const $ = (s) => document.querySelector(s);
  const RETURN_VOID_KEY_STORAGE = "axomkart.sales-return-void.pending-keys.v1";
  const pendingReturnVoidKeys = new Map();
  const fmtDate = (s) => String(s || "").replace("T", " ");
  const who = (id) => { const c = S.receiptCustomers.find((x) => Number(x.id) === Number(id)); return c ? c.name : (id ? "Customer" : "Walk-in customer"); };
  const canAct = () => window.axomUser && window.axomUser.role !== "viewer";
  const approverOptions = () => S.users.filter((u) => ["owner", "manager"].includes(u.role));
  const moneyText = (n) => money(Number(n || 0));

  function pendingKeysFromStorage() {
    try {
      const value = JSON.parse(window.sessionStorage.getItem(RETURN_VOID_KEY_STORAGE) || "{}");
      return value && typeof value === "object" && !Array.isArray(value) ? value : {};
    } catch (_) { return {}; }
  }

  function returnVoidSignature(path, body) {
    const request = {};
    Object.keys(body).forEach((key) => { if (key !== "approver_pin") request[key] = body[key]; });
    return path + "\n" + JSON.stringify(request);
  }

  function keyForReturnVoid(path, body, kind, billId) {
    const signature = returnVoidSignature(path, body);
    const prior = pendingKeysFromStorage()[signature];
    const actorId = Number(window.axomUser && window.axomUser.id) || null;
    const memory = pendingReturnVoidKeys.get(signature);
    const saved = memory || (prior && typeof prior === "object" ? prior : (typeof prior === "string" ? { key: prior, actor_id: actorId } : null));
    if (saved && saved.actor_id && saved.actor_id !== actorId) { const error = new Error("This saved action belongs to a different signed-in user. Sign in as that user to retry it."); error.status = 403; throw error; }
    let key = saved && saved.key;
    if (!key) key = window.crypto && window.crypto.randomUUID ? window.crypto.randomUUID() : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
    const entry = { key, path: path.replace(/^POST\s+/, ""), kind, bill_id: billId, actor_id: actorId };
    pendingReturnVoidKeys.set(signature, entry);
    const savedBody = {}; Object.keys(body).forEach((name) => { if (name !== "approver_pin") savedBody[name] = body[name]; });
    const stored = pendingKeysFromStorage(); stored[signature] = { ...entry, body: savedBody, pin_needed: Boolean(prior && prior.pin_needed) };
    try { window.sessionStorage.setItem(RETURN_VOID_KEY_STORAGE, JSON.stringify(stored)); } catch (_) { /* in-memory retries remain available */ }
    return { signature, key };
  }

  function clearReturnVoidKey(signature) {
    pendingReturnVoidKeys.delete(signature);
    const stored = pendingKeysFromStorage(); delete stored[signature];
    try {
      if (Object.keys(stored).length) window.sessionStorage.setItem(RETURN_VOID_KEY_STORAGE, JSON.stringify(stored));
      else window.sessionStorage.removeItem(RETURN_VOID_KEY_STORAGE);
    } catch (_) { /* the key expires with the tab if storage is unavailable */ }
  }

  function updateReturnVoidKey(signature, patch) {
    const stored = pendingKeysFromStorage(); if (!stored[signature]) return;
    stored[signature] = { ...stored[signature], ...patch };
    try { window.sessionStorage.setItem(RETURN_VOID_KEY_STORAGE, JSON.stringify(stored)); } catch (_) { /* key remains available in memory */ }
  }

  function pendingActionsForBill(billId) {
    return Object.entries(pendingKeysFromStorage()).filter(([, entry]) => entry && typeof entry === "object" && Number(entry.bill_id) === Number(billId));
  }

  function shouldClearRequestKey(status) {
    return Number.isInteger(status) && status >= 400 && status < 500 && ![401, 403, 429].includes(status);
  }

  // The customer list on screen holds active customers only, so a bill of a deactivated customer is named from the row itself.
  function billCustomer(b) { const loaded = b.customer_id ? S.receiptCustomers.find((x) => Number(x.id) === Number(b.customer_id)) : null; return loaded ? loaded.name : (b.customer_id && b.customer_name) || who(b.customer_id); }

  function historyRows() {
    const rows = H.rows;      // already filtered by the server (invoice number, customer name, walk-in label); never re-filtered here
    $("#bill-history-count").textContent = rows.length + " bills";
    $("#bill-history-rows").innerHTML = rows.length ? rows.map((b) => {
      const voided = Boolean(b.voided);
      const returned = Number(b.returned_qty_milli || 0), sold = Number(b.sold_qty_milli || 0);
      const status = voided ? "Voided" : returned >= sold && returned > 0 ? "Returned" : returned > 0 ? "Partially returned" : b.status;
      const badge = voided ? " bad" : status === "Partially returned" ? " soon" : "";
      return '<tr><td>' + esc(b.invoice_no) + '</td><td>' + esc(fmtDate(b.bill_at)) + '</td><td>' + esc(billCustomer(b)) +
        '</td><td><span class="badge' + badge + '">' + esc(status) + '</span></td><td class="amount">' + moneyText(b.net_total) +
        '</td><td class="bill-actions"><button type="button" class="purchase-action" data-bill-open="' + b.id + '">View</button><button type="button" class="purchase-action" data-bill-print="' + b.id + '" data-format="80mm">Print</button></td></tr>';
    }).join("") : '<tr><td colspan="6" class="empty">No saved bills match that search.</td></tr>';
  }

  async function loadBills(query = $("#bill-history-search").value.trim()) {
    const loadId = ++H.loadId;
    $("#bill-history-rows").innerHTML = '<tr><td colspan="6" class="empty">Loading saved bills…</td></tr>';
    try { const params = new URLSearchParams({ limit: "100" }); if (query) params.set("search", query); H.rows = await api("/api/bills?" + params.toString()); if (loadId === H.loadId) historyRows(); }
    catch (e) { if (loadId === H.loadId) $("#bill-history-rows").innerHTML = '<tr><td colspan="6" class="empty error">' + esc(e.message) + '</td></tr>'; }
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
    const returnsSupported = Boolean(b.gst) || b.lines.every((x) => Number(x.igst || 0) === 0);   // inter-state needs the sale-time snapshot
    const returnsHtml = H.returns.length ? '<div class="bill-return-history"><h3>Credit notes · recorded sales returns</h3>' + H.returns.map((r) => '<p><b>' + esc(r.return_no) + '</b> · ' + esc(fmtDate(r.return_at)) + ' · ' + moneyText(r.refund_amount) + (r.reason ? ' · ' + esc(r.reason) : "") + ' <button type="button" class="purchase-action" data-credit-note="' + Number(r.id) + '">Print credit note</button></p>').join("") + '</div>' : "";
    const lines = b.lines.map((x) => '<tr><td>' + esc(x.product) + '<div class="mini">' + esc(x.hsn || "") + '</div></td><td>' + qtext(x.qty_milli) + ' ' + esc(x.unit || "") + '</td><td>' + moneyText(x.line_total) + '</td><td>' + qtext(x.returned_qty_milli) + '</td><td>' + qtext(x.returnable_qty_milli) + '</td></tr>').join("");
    const methods = b.payments.map((p) => {
      const ref = p.mode === "other" ? String(p.ref || "").trim() : "";
      const refText = p.mode === "other" ? '<small>' + (ref ? 'Reference ' + esc(ref) : 'Reference not recorded.') + '</small>' : '';
      return '<div><span>' + esc(p.mode) + '</span><b>' + moneyText(p.amount) + '</b>' + refText + '</div>';
    }).join("");
    H.pendingActions = pendingActionsForBill(b.id);
    const pendingHtml = H.pendingActions.map(([signature, entry], index) => {
      const label = entry.kind === "void" ? "Void" : "Sales return";
      const isCurrentActor = Number(entry.actor_id) === Number(window.axomUser && window.axomUser.id);
      const approverDiffers = Number(entry.body && entry.body.approved_by) > 0 && Number(entry.body.approved_by) !== Number(entry.actor_id);
      const retry = isCurrentActor
        ? '<button type="button" class="secondary" data-retry-return-void="' + index + '">Retry saved ' + label.toLowerCase() + '</button>' +
          (entry.pin_needed && approverDiffers ? '<label class="field">Approver PIN<input type="password" inputmode="numeric" autocomplete="off" data-retry-pin="' + index + '"></label>' : "")
        : '<small>Sign in as the user who started this action to retry it.</small>';
      const heading = entry.refused
        ? '<b>' + label + ' refused and not posted.</b> The approval was refused, so nothing was recorded. Correct it and retry. '
        : '<b>Unconfirmed ' + label.toLowerCase() + ' saved in this tab.</b> Check the return history and bill status first. ';
      return '<div class="notice">' + heading + retry + '</div>';
    }).join("");
    $("#bill-detail").hidden = false;
    $("#bill-detail").innerHTML = '<div class="panel-head"><div><h2>Bill ' + esc(b.invoice_no) + (isVoided ? ' <span class="badge bad">Voided</span>' : "") + '</h2><p>' + esc(fmtDate(b.bill_at)) + ' · ' + esc(who(b.customer_id)) + '</p></div><button type="button" class="link" data-bill-close>Close</button></div>' +
      pendingHtml +
      '<div class="bill-detail-actions"><details class="invoice-print-menu"><summary class="secondary">Print A5 tax invoice</summary><div class="invoice-print-options"><div><b>Landscape</b><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5" data-copy="original">Original</button><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5" data-copy="duplicate">Duplicate</button></div><div><b>Portrait</b><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5_portrait" data-copy="original">Original</button><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="invoice_a5_portrait" data-copy="duplicate">Duplicate</button></div></div></details><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="80mm">Print 80 mm</button><button type="button" class="secondary" data-bill-print="' + b.id + '" data-format="a5">Print A5 receipt</button>' +
      (canAct() && b.status === "posted" && !isVoided && returnable > 0 && returnsSupported ? '<button type="button" class="secondary" data-return-open>Record return</button><button type="button" class="secondary danger" data-void-open>Void bill</button>' : "") + '</div>' +
      (canAct() && !returnsSupported ? '<p class="form-hint">Returns and voids for inter-state sales are not supported yet.</p>' : "") +
      '<div class="table-wrap"><table class="master-table"><thead><tr><th>ITEM</th><th>SOLD</th><th class="amount">LINE TOTAL</th><th>RETURNED</th><th>RETURNABLE</th></tr></thead><tbody>' + lines + '</tbody></table></div>' +
      '<div class="bill-total-row"><span>Bill total</span><b>' + moneyText(b.net_total) + '</b></div><div class="bill-payments"><b>Payment</b>' + methods + (Number(b.credit_due) ? '<div><span>Credit sale</span><b>' + moneyText(b.credit_due) + '</b></div>' + (Number(b.credit_allocated) ? '<div><span>Receipts applied</span><b>' + moneyText(b.credit_allocated) + '</b></div>' : '') + (Number(b.credit_adjusted) ? '<div><span>Credit notes applied</span><b>' + moneyText(b.credit_adjusted) + '</b></div>' : '') + '<div><span>Remaining due</span><b>' + moneyText(b.credit_outstanding == null ? b.credit_due : b.credit_outstanding) + '</b></div>' : "") + '</div>' + returnsHtml +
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
    target.innerHTML = '<h3>Record a return</h3><p class="form-hint">Enter quantities to return. The server calculates the refund from the saved bill values.</p>' + (H.bill && H.bill.late_credit_note_warning ? '<p class="form-hint">' + esc(H.bill.late_credit_note_warning) + '</p>' : "") + '<form id="bill-return-submit"><div class="table-wrap"><table class="master-table"><thead><tr><th>ITEM</th><th>SOLD</th><th>RETURNABLE</th><th>RETURN QTY</th></tr></thead><tbody>' +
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
      $("#return-preview-result").innerHTML = '<b>Refund preview: ' + moneyText(result.refund_amount) + '</b> · Taxable ' + moneyText(result.taxable) + ' · GST ' + moneyText(Number(result.cgst || 0) + Number(result.sgst || 0) + Number(result.igst || 0));
      form.querySelector("[data-return-save]").disabled = false;
    } catch (e) { H.preview = null; form.querySelector("[data-return-save]").disabled = true; $("#return-preview-result").textContent = e.message; }
  }

  async function saveReturn(event) {
    event.preventDefault(); if (H.busy) return;
    const form = event.target; let pending = null; const billId = Number(H.bill.id);
    try {
      const body = returnBody(form);
      if (!H.preview || H.preview !== JSON.stringify(body)) { notice("Preview this return again before confirming."); form.querySelector("[data-return-save]").disabled = true; return; }
      H.busy = true; form.querySelector("[data-return-save]").disabled = true;
      pending = keyForReturnVoid("POST /api/returns", body, "return", billId);
      const r = await api("/api/returns", { method: "POST", headers: { "Idempotency-Key": pending.key }, body: JSON.stringify(body) });
      clearReturnVoidKey(pending.signature);
      notice(r._idempotentReplay
        ? "This return was already posted as " + r.return_no + "; no new return was made · " + moneyText(r.refund_amount)
        : "Return " + r.return_no + " recorded · " + moneyText(r.refund_amount), true);
      await loadBills(); await openBill(billId);
    } catch (e) {
      if (pending && shouldClearRequestKey(e.status)) clearReturnVoidKey(pending.signature);
      if (!e.status || e.status >= 500) {
        await loadBills(); await openBill(billId);
        notice("Could not confirm whether the return was posted. Check the bill's return history. The exact request is saved above if it needs retrying.");
      } else if (pending && e.status === 403) {
        updateReturnVoidKey(pending.signature, { refused: true, pin_needed: true });
        notice("Return refused and not posted: " + e.message + ". Correct the approver PIN, preview again and confirm.");
      } else notice("Return not recorded: " + e.message);
    }
    finally { H.busy = false; }
  }

  function openVoidForm() {
    const target = $("#bill-void-form"); target.hidden = false;
    target.innerHTML = '<h3>Void bill</h3><p class="form-hint">This reverses all quantities still unreturned and cannot be undone. The server will post the reversal.</p>' + (H.bill && H.bill.late_credit_note_warning ? '<p class="form-hint">' + esc(H.bill.late_credit_note_warning) + '</p>' : "") + (Number(H.bill && H.bill.round_off) ? '<p class="form-hint">This bill was rounded by ' + moneyText(H.bill.round_off) + '. A void refunds the line amounts only; the round-off is not reversed.</p>' : "") + '<form id="bill-void-submit"><div class="form-grid"><label class="field">Refund method<select name="refund_mode">' + refundOptions() + '</select></label><label class="field">Reason *<input name="reason" maxlength="200" required></label></div>' + approvalMarkup() + '<div class="bill-action-buttons"><button type="submit" class="primary">Void bill</button><button type="button" class="link" data-action-cancel>Cancel</button></div></form>';
  }

  async function saveVoid(event) {
    event.preventDefault(); if (H.busy) return;
    const form = event.target, data = new FormData(form), reason = String(data.get("reason") || "").trim();
    if (!reason) { notice("Enter a reason for the void."); return; }
    if (!window.confirm("Void bill " + H.bill.invoice_no + "? This posts a reversal for all remaining quantities.")) return;
    const billId = Number(H.bill.id), body = { refund_mode: data.get("refund_mode"), reason, approved_by: Number(data.get("approved_by")) || null, approver_pin: String(data.get("approver_pin") || "") || null };
    const path = "/api/bills/" + billId + "/void"; let pending = null;
    H.busy = true;
    try {
      pending = keyForReturnVoid("POST " + path, body, "void", billId);
      const result = await api(path, { method: "POST", headers: { "Idempotency-Key": pending.key }, body: JSON.stringify(body) });
      clearReturnVoidKey(pending.signature);
      notice(result._idempotentReplay
        ? "This void was already posted as " + result.return.return_no + "; no new void was made"
        : "Bill voided · reversal " + result.return.return_no, true);
      await loadBills(); await openBill(billId);
    } catch (e) {
      if (pending && shouldClearRequestKey(e.status)) clearReturnVoidKey(pending.signature);
      if (!e.status || e.status >= 500) {
        await loadBills(); await openBill(billId);
        notice("Could not confirm whether the bill was voided. Check the bill's status. The exact request is saved above if it needs retrying.");
      } else if (pending && e.status === 403) {
        updateReturnVoidKey(pending.signature, { refused: true, pin_needed: true });
        notice("Void refused and not posted: " + e.message + ". Correct the approver PIN and submit again.");
      } else notice("Bill not voided: " + e.message);
    }
    finally { H.busy = false; }
  }

  async function retryPendingAction(index) {
    const pair = H.pendingActions[Number(index)]; if (!pair || H.busy) return;
    const [signature, pending] = pair, body = { ...pending.body };
    if (Number(pending.actor_id) !== Number(window.axomUser && window.axomUser.id)) { notice("Sign in as the user who started this saved action to retry it."); return; }
    const pinInput = document.querySelector('[data-retry-pin="' + Number(index) + '"]');
    if (pinInput && pinInput.value) body.approver_pin = String(pinInput.value);
    H.busy = true;
    try {
      const result = await api(pending.path, { method: "POST", headers: { "Idempotency-Key": pending.key }, body: JSON.stringify(body) });
      clearReturnVoidKey(signature);
      notice(result._idempotentReplay
        ? (pending.kind === "return"
          ? "This return was already posted as " + result.return_no + "; no new return was made."
          : "This void was already posted as " + result.return.return_no + "; no new void was made.")
        : (pending.kind === "return" ? "Return " + result.return_no + " recorded." : "Bill voided · reversal " + result.return.return_no), true);
      await loadBills(); await openBill(pending.bill_id);
    } catch (e) {
      if (shouldClearRequestKey(e.status)) clearReturnVoidKey(signature);
      else if (e.status === 403 && Number(pending.body.approved_by) !== Number(pending.actor_id)) {
        const stored = pendingKeysFromStorage(); stored[signature] = { ...pending, body: pending.body, pin_needed: true, refused: true };
        try { window.sessionStorage.setItem(RETURN_VOID_KEY_STORAGE, JSON.stringify(stored)); } catch (_) { /* key remains available in memory */ }
        H.pendingActions = pendingActionsForBill(pending.bill_id); renderDetail();
      }
      if (!e.status || e.status >= 500) {
        updateReturnVoidKey(signature, { refused: false });
        await loadBills(); await openBill(pending.bill_id);
        notice("The saved action's outcome is still unclear. The bill was reloaded; check its current state before another action. The saved request is kept for a safe retry.");
      } else notice("Saved action not posted: " + e.message);
    } finally { H.busy = false; }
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
    const retry = event.target.closest("[data-retry-return-void]"); if (retry) { retryPendingAction(retry.dataset.retryReturnVoid); return; }
  });
  document.addEventListener("input", (event) => {
    if (event.target.matches("#bill-history-search")) { clearTimeout(H.searchTimer); const query = event.target.value.trim(); H.searchTimer = setTimeout(() => loadBills(query), 250); }
    if (event.target.matches(".bill-return-qty")) { H.preview = null; const form = $("#bill-return-submit"); if (form) form.querySelector("[data-return-save]").disabled = true; }
  });
  document.addEventListener("submit", (event) => {
    if (event.target.id === "bill-return-submit") saveReturn(event);
    if (event.target.id === "bill-void-submit") saveVoid(event);
  });
})();
