/* Stock & expiry screen (C5). Uses the helpers and state defined in app.js: S, $, api, esc, money, qtext, parseQty, notice. */
const ST = { expiry: [], key: null, busy: false };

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
        '</td><td><button type="button" class="row-action" data-writeoff="' + i + '">Write off</button></td></tr>').join("")
    : '<tr><td colspan="6" class="empty">No expired or expiring batches hold stock.</td></tr>';
}

function renderRecent(rows) {
  $("#recent-adjustments").innerHTML = rows.length
    ? rows.map(r => "<tr><td>" + esc(r.document_no) + "</td><td>" + esc(r.moved_at) + '</td><td><span class="badge">' + esc(r.kind) +
        "</span></td><td>" + esc(r.adjustment_reason) + "</td><td>" + r.line_count + '</td><td class="amount">' + money(r.value_change) + "</td></tr>").join("")
    : '<tr><td colspan="6" class="empty">No adjustments posted yet.</td></tr>';
}

function fillAdjustForm() {
  const approvers = S.users.filter(u => u.role === "owner" || u.role === "manager");
  const current = $("#adj-user").value;
  $("#adj-user").innerHTML = approvers.length
    ? '<option value="">Choose approver</option>' + approvers.map(u => '<option value="' + u.id + '">' + esc(u.name) + " · " + esc(u.role) + "</option>").join("")
    : '<option value="">No active owner or manager</option>';
  if (approvers.some(u => String(u.id) === current)) $("#adj-user").value = current;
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
  fillAdjustForm();
  try {
    const d = await Promise.all([api("/api/batches/expiry?days=" + $("#expiry-days").value), api("/api/stock-adjustments?limit=10")]);
    ST.expiry = d[0];
    renderExpiry();
    renderRecent(d[1]);
  } catch (e) { notice("Could not load stock and expiry: " + e.message); }
}
window.loadStockView = loadStockView;

async function postAdjustment(e) {
  e.preventDefault();
  if (ST.busy) return;
  const user = Number($("#adj-user").value), item = Number($("#adj-item").value), qty = parseQty($("#adj-qty").value);
  const reason = $("#adj-reason").value.trim(), kind = $("#adj-kind").value;
  if (!user || !item || !reason) { notice("Choose the approver and item, and give a reason."); return; }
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
  const body = { user_id: user, kind: kind, adjustment_reason: reason, lines: [line] };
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
});

document.addEventListener("submit", e => { if (e.target.id === "adjust-form") postAdjustment(e); });
