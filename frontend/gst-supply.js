/* Delivery and buyer details for the GST rules. The screen only collects addresses and states; the server decides
   the tax type and refuses what cannot be billed. The sale panel exists only after the GST cutover. */
(function (root) {
  "use strict";
  var G = { active: false, states: [], customer: null };
  var $ = function (s) { return root.document.querySelector(s); };
  var safe = function (v) { return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); };
  var text = function (id) { var el = $("#gs-" + id); return el ? String(el.value || "").trim() : ""; };

  function options(blank) {
    return '<option value="">' + blank + "</option>" + G.states.map(function (s) {
      return '<option value="' + safe(s.code) + '">' + safe(s.name) + " (" + safe(s.code) + ")</option>";
    }).join("");
  }

  function panel() {
    return '<fieldset id="gst-supply" class="field"><legend>Delivery / GST details</legend>' +
      '<label class="field">Goods<select id="gs-route"><option value="pickup">Collected at the shop</option><option value="delivery">Delivered</option></select></label>' +
      '<label class="field" data-gs="unregistered">Buyer name<input id="gs-name" maxlength="200"></label>' +
      '<label class="field" data-gs="unregistered">Billing address (if to be shown)<input id="gs-address" maxlength="500"></label>' +
      '<label class="field" data-gs="unregistered">Billing state<select id="gs-state">' + options("Not recorded") + "</select></label>" +
      '<p class="form-hint" id="gs-hint"></p>' +
      '<label class="field">Delivery address<textarea id="gs-delivery" maxlength="500" rows="2"></textarea></label>' +
      '<label class="field">Delivery state<select id="gs-delivery-state">' + options("Not recorded") + "</select></label>" +
      '<label data-gs="customer"><input type="checkbox" id="gs-save"> Save as this customer\'s delivery address</label></fieldset>';
  }

  // Collected at the shop by an unregistered buyer below Rs 50,000: nothing is filled in from the customer record.
  function prefill() {
    var c = G.customer, delivering = text("route") === "delivery", registered = Boolean(c && String(c.gstin || "").trim());
    var box = $("#gst-supply");
    if (!box) return;
    box.querySelectorAll('[data-gs="unregistered"]').forEach(function (el) { el.hidden = registered; });
    box.querySelectorAll('[data-gs="customer"]').forEach(function (el) { el.hidden = !c; });
    var saved = delivering && c;
    $("#gs-delivery").value = saved ? (c.delivery_address || "") : "";
    $("#gs-delivery-state").value = saved ? (c.delivery_state_code || "") : "";
    // Billing details are shown for reference only: nothing is copied into the sale unless the cashier enters it.
    var billing = c ? [c.address, registered ? "GSTIN state " + String(c.gstin).trim().slice(0, 2) : ""].filter(Boolean).join(" · ") : "";
    var hint = $("#gs-hint");
    if (hint) hint.textContent = delivering && billing ? "Billing details on record: " + billing : "";
    $("#gs-save").checked = false;
  }

  function setCustomer(customer) {
    var id = customer ? customer.id : null;
    if ((G.customer ? G.customer.id : null) === id) return;
    G.customer = customer || null;
    if (!G.active) return;
    ["name", "address", "state"].forEach(function (k) { var el = $("#gs-" + k); if (el) el.value = ""; });
    prefill();
  }

  // The request's "supply" object, or null before the cutover (the server refuses it then).
  function value() {
    if (!G.active) return null;
    var registered = Boolean(G.customer && String(G.customer.gstin || "").trim());
    var out = { route: text("route") || "pickup" };
    var fields = [["delivery_address", "delivery"], ["delivery_state_code", "delivery-state"]];
    if (!registered) fields = fields.concat([["recipient_name", "name"], ["recipient_address", "address"], ["recipient_state_code", "state"]]);
    fields.forEach(function (f) { if (text(f[1])) out[f[0]] = text(f[1]); });
    if (G.customer && $("#gs-save") && $("#gs-save").checked) out.save_delivery_to_customer = true;
    return out;
  }

  // After a sale the customer stays selected on the register, so only the entries are cleared and filled again.
  function reset() {
    if (!G.active || !$("#gst-supply")) return;
    ["name", "address", "state"].forEach(function (k) { $("#gs-" + k).value = ""; });
    $("#gs-route").value = "pickup";
    prefill();
  }

  function label(preview) {
    var g = preview && preview.gst;
    return g ? " · " + (g.supply_type === "inter" ? "IGST" : "CGST+SGST") + ", " + g.pos_state_name : "";
  }

  async function load(api, onChange) {
    var mode = await api("/api/system/gst-mode");
    G.active = Boolean(mode && mode.active);
    G.states = (mode && mode.states) || [];
    root.document.querySelectorAll("select[data-state-options]").forEach(function (el) { el.innerHTML = options("Not recorded"); });
    var anchor = $("#sale-customer");
    if (!G.active || !anchor || $("#gst-supply")) return;
    anchor.closest("label").insertAdjacentHTML("afterend", panel());
    var box = $("#gst-supply");
    box.addEventListener("input", onChange);
    box.addEventListener("change", function (e) { if (e.target.id === "gs-route") prefill(); onChange(); });
    prefill();
  }

  root.AxomGstSupply = { load: load, value: value, setCustomer: setCustomer, reset: reset, label: label };
})(window);
