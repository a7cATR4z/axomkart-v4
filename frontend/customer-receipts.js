/* Allocate an already-posted customer receipt to a later credit bill. */
(function () {
  const api = (...args) => window.axomApi(...args);
  const esc = (value) => window.axomEsc(value);
  const money = (paise) => window.axomMoney(paise);
  const $ = (selector) => document.querySelector(selector);
  let activeReceiptId = null;
  let busy = false;

  function addAllocationColumn() {
    const header = $("#receipts-view .recent thead tr");
    if (header && !header.querySelector("[data-receipt-action-heading]")) {
      const th = document.createElement("th");
      th.textContent = "ACTION";
      th.dataset.receiptActionHeading = "1";
      header.appendChild(th);
    }
    const recent = $("#receipts-view .recent");
    if (!recent || $("#customer-receipt-detail")) return;
    const subtitle = recent.querySelector(".panel-head p");
    if (subtitle) subtitle.textContent = "Latest receipts plus older receipts with an unallocated balance.";
    const panel = document.createElement("section");
    panel.className = "panel recent customer-receipt-detail";
    panel.id = "customer-receipt-detail";
    panel.hidden = true;
    recent.after(panel);
  }

  function decorateReceiptRows() {
    addAllocationColumn();
    const tbody = $("#recent-receipts");
    const receipts = window.axomReceiptSnapshot ? window.axomReceiptSnapshot() || [] : [];
    if (!tbody) return;
    const visible = receipts.filter((r, index) => index < 8 || Number(r.unallocated) > 0);
    const current = Array.from(tbody.querySelectorAll("[data-receipt-view]")).map(x => Number(x.dataset.receiptView));
    const wanted = visible.map(r => Number(r.id));
    if (current.length === wanted.length && current.every((id, i) => id === wanted[i]) && (visible.length > 0 || tbody.querySelector('td[colspan="7"]'))) return;
    if (!visible.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty">No receipts recorded yet.</td></tr>';
      return;
    }
    const customers = window.axomReceiptCustomers ? window.axomReceiptCustomers() || [] : [];
    tbody.innerHTML = visible.map(r => {
      const customer = customers.find(x => Number(x.id) === Number(r.customer_id));
      return '<tr><td>' + esc(r.receipt_no) + '</td><td>' + esc(r.received_at) + '</td><td>' + esc(customer ? customer.name : "Customer") +
        '</td><td><span class="badge">' + esc(r.mode) + '</span></td><td class="amount">' + money(r.amount) + '</td><td>' + money(r.unallocated) +
        '</td><td><button type="button" class="purchase-action" data-receipt-view="' + Number(r.id) + '">' + (Number(r.unallocated) > 0 ? "View / allocate" : "View") + "</button></td></tr>";
    }).join("");
  }

  function renderDetail(receipt, bills) {
    const panel = $("#customer-receipt-detail");
    const customer = (window.axomReceiptCustomers ? window.axomReceiptCustomers() : []).find(x => Number(x.id) === Number(receipt.customer_id));
    const allocated = (receipt.allocations || []).reduce((sum, item) => sum + Number(item.amount || 0), 0);
    const allocations = receipt.allocations && receipt.allocations.length
      ? receipt.allocations.map(a => '<tr><td>' + esc(a.bill_ref || ("Bill #" + Number(a.bill_id))) + '</td><td>' + esc(a.allocated_at || "") + '</td><td class="amount">' + money(a.amount) + "</td></tr>").join("")
      : '<tr><td colspan="3" class="empty">No bill allocations recorded.</td></tr>';
    let form = "";
    if (Number(receipt.unallocated) > 0 && bills.length) {
      form = '<form id="customer-receipt-allocation-form" class="customer-receipt-allocation-form"><h3>Allocate remaining receipt</h3>' +
        '<div class="form-grid"><label class="field">Open credit bill *<select name="bill_id" required><option value="">Choose bill</option>' +
        bills.map(b => '<option value="' + Number(b.bill_id) + '" data-due="' + Number(b.outstanding) + '">' + esc(b.invoice_no) + ' · due ' + money(b.outstanding) + '</option>').join("") +
        '</select></label><label class="field">Amount to allocate (₹) *<input name="amount" inputmode="decimal" placeholder="0.00" required></label></div>' +
        '<button type="button" class="primary" data-receipt-allocate>Allocate receipt</button><p class="form-hint">This posts an allocation record; it does not create another receipt or change cash/bank.</p></form>';
    } else if (Number(receipt.unallocated) > 0) {
      form = '<p class="form-hint">No open credit bills for this customer. The remaining amount stays on account.</p>';
    } else {
      form = '<p class="form-hint">This receipt is fully allocated.</p>';
    }
    panel.innerHTML = '<div class="panel-head"><div><h2>' + esc(receipt.receipt_no) + '</h2><p>' + esc(receipt.received_at) + ' · ' +
      esc(customer ? customer.name : "Customer") + ' · ' + esc(receipt.mode) + '</p></div><div><button type="button" class="purchase-action" data-receipt-print="' + Number(receipt.id) + '">Print voucher</button> <button type="button" class="link" data-receipt-close>Close</button></div></div>' +
      '<div class="supplier-payment-summary"><div><span>Receipt</span><b>' + money(receipt.amount) + '</b></div><div><span>Allocated</span><b>' + money(allocated) +
      '</b></div><div><span>On account</span><b>' + money(receipt.unallocated) + '</b></div></div>' +
      '<h3>Bill allocations</h3><div class="table-wrap"><table class="master-table"><thead><tr><th>BILL</th><th>ALLOCATED AT</th><th class="amount">AMOUNT</th></tr></thead><tbody>' + allocations +
      '</tbody></table></div><div id="customer-receipt-allocation-message" class="master-notice" hidden role="status"></div>' + form;
    const allocationForm = $("#customer-receipt-allocation-form");
    if (allocationForm) allocationForm.dataset.unallocated = String(receipt.unallocated);
  }

  async function openReceipt(receiptId) {
    activeReceiptId = Number(receiptId);
    const panel = $("#customer-receipt-detail");
    panel.hidden = false;
    panel.innerHTML = '<div class="empty">Loading receipt and open bills…</div>';
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    try {
      const receipt = await api("/api/customer-receipts/" + activeReceiptId);
      const bills = await api("/api/customer-receipts/outstanding?customer_id=" + Number(receipt.customer_id));
      renderDetail(receipt, bills.filter(x => Number(x.outstanding) > 0));
    } catch (error) {
      panel.innerHTML = '<div class="panel-head"><h2>Could not load receipt</h2><button type="button" class="link" data-receipt-close>Close</button></div><p class="master-notice">' + esc(error.message) + "</p>";
    }
  }

  async function allocateReceipt(event) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const showMessage = (text, success = false) => {
      const message = $("#customer-receipt-allocation-message");
      if (message) { message.hidden = false; message.textContent = text; message.classList.toggle("success", success); }
      else if (window.axomNotice) window.axomNotice(text, success);
    };
    try {
      if (typeof window.axomParseMoney !== "function") throw new Error("The app is still loading. Refresh the page and try again.");
      const billId = Number(form.elements.bill_id.value);
      const amount = window.axomParseMoney(form.elements.amount.value);
      if (!billId || !amount || amount <= 0) { showMessage("Choose an open bill and enter a positive allocation amount."); return; }
      const bill = Array.from(form.elements.bill_id.options).find(x => Number(x.value) === billId);
      const due = bill ? Number(bill.dataset.due) : 0;
      if (amount > due) { showMessage("Allocation exceeds the selected bill's outstanding amount. Reload the bill list."); return; }
      if (amount > Number(form.dataset.unallocated)) { showMessage("Allocation exceeds the receipt amount still on account. Reload the receipt."); return; }
      if (!window.confirm("Allocate " + money(amount) + " from this receipt to the selected credit bill? This allocation is recorded permanently.")) return;
      showMessage("Saving allocation…");
      busy = true;
      const button = form.querySelector("[data-receipt-allocate]");
      button.disabled = true;
      button.textContent = "Saving allocation…";
      await api("/api/customer-receipts/" + activeReceiptId + "/allocations", {
        method: "POST", body: JSON.stringify({ bill_id: billId, amount })
      });
      await window.axomRefreshReceipts();
      await openReceipt(activeReceiptId);
      showMessage("Receipt allocation saved.", true);
    } catch (error) {
      showMessage(error && error.message ? error.message : "Could not allocate this receipt. Refresh and try again.");
    } finally {
      busy = false;
      const button = form.querySelector("[data-receipt-allocate]");
      if (button && button.isConnected) { button.disabled = false; button.textContent = "Allocate receipt"; }
    }
  }

  document.addEventListener("click", event => {
    const allocate = event.target.closest("[data-receipt-allocate]");
    if (allocate) {
      const form = allocate.closest("form");
      allocateReceipt({ preventDefault() {}, currentTarget: form }).catch(error => {
        const message = $("#customer-receipt-allocation-message");
        if (message) { message.hidden = false; message.textContent = error && error.message ? error.message : "Could not allocate this receipt."; }
      });
      return;
    }
    const print = event.target.closest("[data-receipt-print]");
    if (print) { window.open("/api/customer-receipts/" + Number(print.dataset.receiptPrint) + "/voucher", "_blank", "noopener"); return; }
    const button = event.target.closest("[data-receipt-view]");
    if (button) { openReceipt(button.dataset.receiptView); return; }
    if (event.target.closest("[data-receipt-close]")) {
      activeReceiptId = null;
      $("#customer-receipt-detail").hidden = true;
    }
  });
  document.addEventListener("submit", event => {
    if (event.target.id === "customer-receipt-allocation-form") allocateReceipt(event).catch(error => {
      window.axomNotice(error && error.message ? error.message : "Could not allocate this receipt.");
    });
  });
  document.addEventListener("change", event => {
    if (event.target.matches("#customer-receipt-allocation-form [name=bill_id]")) {
      const option = event.target.selectedOptions[0];
      const amount = event.target.form.elements.amount;
      if (option && option.value) amount.value = (Math.min(Number(option.dataset.due), Number(event.target.form.dataset.unallocated || 0)) / 100).toFixed(2);
    }
  });
  const tbody = $("#recent-receipts");
  if (tbody) new MutationObserver(decorateReceiptRows).observe(tbody, { childList: true });
  addAllocationColumn();
  decorateReceiptRows();
})();
