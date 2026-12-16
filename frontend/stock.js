/* Stock & expiry screen (C5). Uses the helpers and state defined in app.js: S, $, api, esc, money, qtext, parseQty, notice. */
const ST = { expiry: [], key: null, busy: false };
const STOCK_VIEWS = { pane: "onhand", stock: [], suppliers: [], customers: [], batches: [], ready: false };

function ensureStockViewers() {
  if (STOCK_VIEWS.ready) return;
  const view = $("#stock-view"), operations = view.querySelector(".master-layout");
  if (!operations) return;
  const tabs = document.createElement("div"); tabs.className = "master-tabs stock-view-tabs"; tabs.setAttribute("role", "tablist");
  tabs.innerHTML = '<button type="button" class="master-tab" data-stock-pane="onhand" role="tab">Stock on hand</button><button type="button" class="master-tab" data-stock-pane="batches" role="tab">Batch stock</button><button type="button" class="master-tab" data-stock-pane="suppliers" role="tab">Supplier balances</button><button type="button" class="master-tab" data-stock-pane="customers" role="tab">Customer balances</button><button type="button" class="master-tab" data-stock-pane="expiry" role="tab">Expiry and adjustments</button>';
  const panels = document.createElement("div"); panels.id = "stock-viewers";
  panels.innerHTML = '<section class="stock-view-panel" data-stock-content="onhand"><div class="stats"><article><span>Inventory value</span><b id="stock-value-total">₹0.00</b><small>Current stock valuation</small></article><article><span>Items in stock</span><b id="stock-items-count">0</b><small>Products with positive quantity</small></article><article><span>At or below reorder level</span><b id="stock-reorder-count">0</b><small>Active products to replenish</small></article></div><section class="panel"><div class="panel-head"><div><h2>Stock on hand</h2><p>Read-only quantities and values from posted stock movements.</p></div><span id="stock-row-count" class="pill">0 records</span></div><label class="search">⌕ <input id="stock-search" placeholder="Search product or SKU"></label><div class="table-wrap"><table class="master-table"><thead><tr><th>PRODUCT / SKU</th><th>STATUS</th><th>UNIT</th><th class="amount">ON HAND</th><th class="amount">REORDER AT</th><th class="amount">AVG COST / UNIT</th><th class="amount">STOCK VALUE</th></tr></thead><tbody id="stock-onhand-rows"></tbody></table></div></section></section>' +
    '<section class="stock-view-panel" data-stock-content="suppliers" hidden><div class="stats"><article><span>Payable to suppliers</span><b id="supplier-owed-total">₹0.00</b><small>Positive supplier balances</small></article><article><span>Supplier advances</span><b id="supplier-advance-total">₹0.00</b><small>Negative supplier balances</small></article></div><section class="panel"><div class="panel-head"><div><h2>Supplier balances</h2><p>Positive means the store owes the supplier; negative means an advance.</p></div><span id="supplier-row-count" class="pill">0 records</span></div><label class="search">⌕ <input id="supplier-balance-search" placeholder="Search supplier or code"></label><div class="table-wrap"><table class="master-table"><thead><tr><th>SUPPLIER</th><th class="amount">BALANCE</th><th>MEANING</th><th></th></tr></thead><tbody id="supplier-balance-rows"></tbody></table></div></section></section>' +
    '<section class="stock-view-panel" data-stock-content="customers" hidden><div class="stats"><article><span>Customer receivables</span><b id="customer-receivable-total">₹0.00</b><small>Positive customer balances</small></article><article><span>On-account receipts</span><b id="customer-onaccount-total">₹0.00</b><small>Receipts not allocated to a bill</small></article><article><span>Return credit</span><b id="customer-returncredit-total">₹0.00</b><small>Unused store credit from sales returns</small></article><article><span>Reconciliation differences</span><b id="customer-difference-count">0</b><small>Rows needing review</small></article></div><section class="panel"><div class="panel-head"><div><h2>Customer balances</h2><p>Read-only balances, on-account receipts, return credit and ledger check.</p></div><span id="customer-row-count" class="pill">0 records</span></div><label class="search">⌕ <input id="customer-balance-search" placeholder="Search customer or code"></label><div class="table-wrap"><table class="master-table"><thead><tr><th>CUSTOMER</th><th class="amount">BALANCE DUE</th><th class="amount">ON ACCOUNT</th><th class="amount">RETURN CREDIT</th><th>LEDGER CHECK</th><th></th></tr></thead><tbody id="customer-balance-rows"></tbody></table></div></section></section>' +
    '<section class="stock-view-panel" data-stock-content="batches" hidden><section class="panel"><div class="panel-head"><div><h2>Batch stock</h2><p>Read-only quantities by batch, including expiry dates beyond the watch window.</p></div><span id="batch-stock-count" class="pill">0 batches</span></div><label class="search">⌕ <input id="batch-stock-search" placeholder="Search item, SKU or batch"></label><div class="table-wrap"><table class="master-table"><thead><tr><th>ITEM / SKU</th><th>BATCH</th><th>EXPIRY DATE</th><th class="amount">QTY ON HAND</th></tr></thead><tbody id="batch-stock-rows"></tbody></table></div></section></section>';
  view.insertBefore(tabs, operations); view.insertBefore(panels, operations);
  STOCK_VIEWS.ready = true; setStockPane("onhand");
}

function setStockPane(pane) {
  STOCK_VIEWS.pane = pane;
  document.querySelectorAll("[data-stock-pane]").forEach(b => { const active = b.dataset.stockPane === pane; b.classList.toggle("active", active); b.setAttribute("aria-selected", active ? "true" : "false"); });
  document.querySelectorAll("[data-stock-content]").forEach(p => { p.hidden = p.dataset.stockContent !== pane; });
  const operations = Array.from($("#stock-view").children).filter(p => p.classList.contains("master-layout") || p.classList.contains("recent"));
  operations.forEach(p => { const hide = pane !== "expiry"; p.hidden = hide; p.classList.toggle("stock-operations-hidden", hide); });
}

function renderStockOnhand() {
  const q = $("#stock-search").value.trim().toLowerCase();
  const rows = STOCK_VIEWS.stock.filter(x => (x.name + " " + x.sku).toLowerCase().includes(q));
  const positive = STOCK_VIEWS.stock.filter(x => Number(x.qty_milli) > 0);
  const reorder = STOCK_VIEWS.stock.filter(x => Number(x.active) && Number(x.reorder_level_milli) > 0 && Number(x.qty_milli) <= Number(x.reorder_level_milli));
  $("#stock-value-total").textContent = money(STOCK_VIEWS.stock.reduce((n, x) => n + Number(x.value_paise || 0), 0));
  $("#stock-items-count").textContent = String(positive.length); $("#stock-reorder-count").textContent = String(reorder.length);
  $("#stock-row-count").textContent = rows.length + " records";
  $("#stock-onhand-rows").innerHTML = rows.length ? rows.map(x => {
    const low = Number(x.active) && Number(x.reorder_level_milli) > 0 && Number(x.qty_milli) <= Number(x.reorder_level_milli);
    return "<tr><td>" + esc(x.name) + '<div class="mini">' + esc(x.sku) + "</div></td><td><span class=\"badge" + (x.active ? "" : " bad") + "\">" + (x.active ? "Active" : "Inactive") +
      "</span></td><td>" + esc(x.unit) + '</td><td class="amount">' + qtext(x.qty_milli) + (low ? ' <span class="badge soon">Reorder</span>' : "") + '</td><td class="amount">' + (Number(x.reorder_level_milli) ? qtext(x.reorder_level_milli) : "—") +
      '</td><td class="amount">' + (x.avg_cost_paise_per_unit == null ? "—" : money(x.avg_cost_paise_per_unit)) + '</td><td class="amount">' + money(x.value_paise) + "</td></tr>";
  }).join("") : '<tr><td colspan="7" class="empty">No stock records match that search.</td></tr>';
}

function renderSupplierBalances() {
  const q = $("#supplier-balance-search").value.trim().toLowerCase();
  const rows = STOCK_VIEWS.suppliers.filter(x => (x.name + " " + x.code).toLowerCase().includes(q));
  const owed = STOCK_VIEWS.suppliers.reduce((n, x) => n + Math.max(Number(x.balance || 0), 0), 0);
  const advances = STOCK_VIEWS.suppliers.reduce((n, x) => n + Math.max(-Number(x.balance || 0), 0), 0);
  $("#supplier-owed-total").textContent = money(owed); $("#supplier-advance-total").textContent = money(advances); $("#supplier-row-count").textContent = rows.length + " records";
  $("#supplier-balance-rows").innerHTML = rows.length ? rows.map(x => '<tr><td>' + esc(x.name) + '<div class="mini">' + esc(x.code) + '</div></td><td class="amount">' + money(x.balance) +
    '</td><td>' + (Number(x.balance) > 0 ? "We owe supplier" : Number(x.balance) < 0 ? "Supplier advance" : "Settled") + '</td><td><button type="button" class="purchase-action" data-party-statement="supplier:' + Number(x.supplier_id) + '">Statement</button></td></tr>').join("") : '<tr><td colspan="4" class="empty">No supplier balances match that search.</td></tr>';
}

function renderCustomerBalances() {
  const q = $("#customer-balance-search").value.trim().toLowerCase();
  const rows = STOCK_VIEWS.customers.filter(x => (x.name + " " + x.code).toLowerCase().includes(q));
  const receivable = STOCK_VIEWS.customers.reduce((n, x) => n + Math.max(Number(x.balance || 0), 0), 0);
  const onAccount = STOCK_VIEWS.customers.reduce((n, x) => n + Number(x.on_account || 0), 0);
  const returnCredit = STOCK_VIEWS.customers.reduce((n, x) => n + Number(x.return_credit || 0), 0);
  const differences = STOCK_VIEWS.customers.filter(x => !x.ok || Number(x.difference || 0) !== 0).length;
  $("#customer-receivable-total").textContent = money(receivable); $("#customer-onaccount-total").textContent = money(onAccount);
  $("#customer-returncredit-total").textContent = money(returnCredit);
  $("#customer-difference-count").textContent = String(differences); $("#customer-row-count").textContent = rows.length + " records";
  $("#customer-balance-rows").innerHTML = rows.length ? rows.map(x =>
    '<tr><td>' + esc(x.name) + '<div class="mini">' + esc(x.code) + '</div></td><td class="amount">' + money(x.balance) +
    '</td><td class="amount">' + money(x.on_account) + '</td><td class="amount">' + money(x.return_credit) + '</td><td>' + (x.ok && Number(x.difference || 0) === 0 ? '<span class="badge">OK</span>' : '<span class="badge bad">Review · ' + money(x.difference) + '</span>') + '</td><td><button type="button" class="purchase-action" data-party-statement="customer:' + Number(x.customer_id) + '">Statement</button></td></tr>'
  ).join("") : '<tr><td colspan="6" class="empty">No customer balances match that search.</td></tr>';
}

function renderBatchStock() {
  const q = $("#batch-stock-search").value.trim().toLowerCase();
  const rows = STOCK_VIEWS.batches.filter(x => (x.name + " " + x.sku + " " + (x.batch_no || "")).toLowerCase().includes(q));
  $("#batch-stock-count").textContent = rows.length + " batches";
  $("#batch-stock-rows").innerHTML = rows.length ? rows.map(x =>
    "<tr><td>" + esc(x.name) + '<div class="mini">' + esc(x.sku) + "</div></td><td>" + esc(x.batch_no || "No batch no.") +
    "</td><td>" + (x.expiry_date ? esc(x.expiry_date) : "No expiry date") + '</td><td class="amount">' + qtext(x.qty_milli) + "</td></tr>"
  ).join("") : '<tr><td colspan="4" class="empty">' + (STOCK_VIEWS.batches.length ? "No batches match that search." : "No batches currently hold stock.") + "</td></tr>";
}

async function loadStockBalances() {
  ensureStockViewers();
  try {
    const d = await Promise.all([api("/api/stock"), api("/api/payables/balances"), api("/api/receivables/balances"), api("/api/batches")]);
    STOCK_VIEWS.stock = d[0]; STOCK_VIEWS.suppliers = d[1]; STOCK_VIEWS.customers = d[2]; STOCK_VIEWS.batches = d[3];
    renderStockOnhand(); renderSupplierBalances(); renderCustomerBalances(); renderBatchStock();
  } catch (e) { notice("Could not load stock and balance viewers: " + e.message); }
}

function newKey() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return "adj-" + Date.now() + "-" + Math.random().toString(36).slice(2, 10);
}

function statusBadge(r) {
  if (r.status === "expired") return '<span class="badge bad">Expired</span>';
  const d = r.days_to_expiry;
  return '<span class="badge soon">' + (d === 0 ? "Expires today" : "In " + d + " day" + (d === 1 ? "" : "s")) + "</span>";
}

function renderExpiry() {
  $("#expiry-rows").innerHTML = ST.expiry.length
    ? ST.expiry.map((r, i) => "<tr><td>" + esc(r.name) + '<div class="mini">' + esc(r.sku) + "</div></td><td>" + esc(r.batch_no || "—") +
        "</td><td>" + esc(r.expiry_date) + "</td><td>" + qtext(r.qty_milli) + "</td><td>" + statusBadge(r) +
        '</td><td><button type="button" class="row-action" data-writeoff="' + i + '">Prepare write-off</button></td></tr>').join("")
    : '<tr><td colspan="6" class="empty">No expired or expiring batches hold stock.</td></tr>';
}

function renderRecent(rows) {
  $("#recent-adjustments").innerHTML = rows.length
    ? rows.map(r => "<tr><td>" + esc(r.document_no) + "</td><td>" + esc(r.moved_at) + '</td><td><span class="badge">' + esc(r.kind) +
        "</span></td><td>" + esc(r.adjustment_reason) + "</td><td>" + r.line_count + '</td><td class="amount">' + money(r.value_change) + "</td></tr>").join("")
    : '<tr><td colspan="6" class="empty">No adjustments posted yet.</td></tr>';
}

function fillAdjustForm() {
  // The adjustment is posted as the logged-in user; the server refuses anyone who is not an owner or manager.
  const me = window.axomUser || {};
  const allowed = me.role === "owner" || me.role === "manager";
  $("#adj-user").textContent = allowed
    ? "Posting as " + me.name + " (" + me.role + ")"
    : "Only an owner or manager can post stock adjustments. You are logged in as " + (me.name || "?") + " (" + (me.role || "?") + ").";
  Array.from($("#adjust-form").elements).forEach(el => { el.disabled = !allowed; });
  // Packs are not adjusted directly: their stock is kept on the base item.
  const base = S.items.filter(x => !x.base_item_id);
  const item = $("#adj-item").value;
  $("#adj-item").innerHTML = '<option value="">Choose item</option>' + base.map(x => '<option value="' + x.id + '">' + esc(x.name) + " · " + esc(x.sku) + "</option>").join("");
  if (base.some(x => String(x.id) === item)) $("#adj-item").value = item;
}

async function loadAdjustBatches(itemId, chosen) {
  $("#adj-batch").innerHTML = '<option value="">No batch</option>';
  if (!itemId) return;
  try {
    const rows = await api("/api/batches?item_id=" + itemId + "&include_empty=1");
    $("#adj-batch").innerHTML = '<option value="">No batch</option>' + rows.map(b => '<option value="' + b.batch_id + '">' + esc(b.batch_no || "No batch no.") +
      " · " + (b.expiry_date ? "exp " + esc(b.expiry_date) : "no expiry") + " · " + qtext(b.qty_milli) + " in stock</option>").join("");
    if (chosen) $("#adj-batch").value = String(chosen);
  } catch (e) { notice(e.message); }
}

async function loadStockView() {
  ensureStockViewers();
  fillAdjustForm();
  await Promise.all([loadStockBalances(), (async function () {
    try {
      const d = await Promise.all([api("/api/batches/expiry?days=" + $("#expiry-days").value), api("/api/stock-adjustments?limit=10")]);
      ST.expiry = d[0]; renderExpiry(); renderRecent(d[1]);
    } catch (e) { notice("Could not load stock and expiry: " + e.message); }
  })()]);
}
window.loadStockView = loadStockView;

async function postAdjustment(e) {
  e.preventDefault();
  if (ST.busy) return;
  const item = Number($("#adj-item").value), qty = parseQty($("#adj-qty").value);
  const reason = $("#adj-reason").value.trim(), kind = $("#adj-kind").value;
  if (!item || !reason) { notice("Choose the item and give a reason."); return; }
  if (qty === null || qty <= 0) { notice("Enter a quantity greater than zero, up to three decimal places."); return; }
  const move = kind === "batch_assign";
  const add = move || (kind === "adjustment" && $("#adj-direction").value === "add");
  const line = { item_id: item, batch_id: Number($("#adj-batch").value) || null, qty_change_milli: add ? qty : -qty };
  const newNo = $("#adj-newbatch-no").value.trim();
  if (newNo) {
    if (line.batch_id) { notice("Choose an existing batch or give a new batch number, not both."); return; }
    if (!add) { notice("A new batch can only receive stock."); return; }
    line.new_batch = { batch_no: newNo, expiry_date: $("#adj-newbatch-exp").value || null };
  }
  if (move && !line.batch_id && !line.new_batch) { notice("Choose the batch the stock moves into, or give a new batch number."); return; }
  const body = { kind: kind, adjustment_reason: reason, lines: [line] };
  // One key per attempt: a retry after a dropped connection sends the same key and request, so it cannot post twice.
  if (!ST.key) ST.key = newKey();
  ST.busy = true;
  try {
    const doc = await api("/api/stock-adjustments", { method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", "Idempotency-Key": ST.key } });
    ST.key = null;
    $("#adjust-form").reset();
    $("#adj-direction").disabled = false;
    $("#adj-batch").innerHTML = '<option value="">No batch</option>';
    S.batches = {};
    await loadStockView();
    notice("Posted " + doc.document_no + " · stock value " + money(doc.value_change), true);
  } catch (err) {
    notice(err.message);
  } finally { ST.busy = false; }
}

document.addEventListener("change", e => {
  if (e.target.id === "adj-item") loadAdjustBatches(e.target.value);
  if (e.target.id === "adj-kind") {
    const wastage = e.target.value === "wastage", move = e.target.value === "batch_assign";
    if (wastage) $("#adj-direction").value = "reduce";
    if (move) $("#adj-direction").value = "add";
    $("#adj-direction").disabled = wastage || move;
  }
  if (e.target.id === "expiry-days") loadStockView();
  if (e.target.closest && e.target.closest("#adjust-form")) ST.key = null;   // any edit makes it a different request
});
document.addEventListener("input", e => { if (e.target.closest && e.target.closest("#adjust-form")) ST.key = null; });

document.addEventListener("click", async e => {
  const statement = e.target.closest("[data-party-statement]");
  if (statement) {
    const parts = String(statement.dataset.partyStatement).split(":");
    const kind = parts[0], id = Number(parts[1]);
    if ((kind === "customer" || kind === "supplier") && id > 0) {
      window.open("/api/" + (kind === "customer" ? "receivables" : "payables") + "/balances/" + id + "/ledger/print", "_blank", "noopener");
    }
    return;
  }
  const pane = e.target.closest("[data-stock-pane]");
  if (pane) { setStockPane(pane.dataset.stockPane); return; }
  const w = e.target.closest("[data-writeoff]");
  if (!w) return;
  const r = ST.expiry[Number(w.dataset.writeoff)];
  if (!r) return;
  fillAdjustForm();
  $("#adj-kind").value = "wastage";
  $("#adj-direction").value = "reduce";
  $("#adj-direction").disabled = true;
  $("#adj-item").value = String(r.item_id);
  await loadAdjustBatches(r.item_id, r.batch_id);
  $("#adj-qty").value = qtext(r.qty_milli);
  $("#adj-reason").value = r.status === "expired" ? "Expired" : "Near expiry";
  ST.key = null;
  $("#adjust-form").scrollIntoView({ behavior: "smooth", block: "nearest" });
  $("#adj-qty").focus({ preventScroll: true });
  notice("Write-off prepared for " + r.name + " · " + qtext(r.qty_milli) + ". Review the details and press Post to record wastage.", true);
});

document.addEventListener("submit", e => { if (e.target.id === "adjust-form") postAdjustment(e); });
document.addEventListener("input", e => {
  if (e.target.id === "stock-search") renderStockOnhand();
  if (e.target.id === "batch-stock-search") renderBatchStock();
  if (e.target.id === "supplier-balance-search") renderSupplierBalances();
  if (e.target.id === "customer-balance-search") renderCustomerBalances();
});
