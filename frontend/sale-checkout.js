(function (root) {
  "use strict";

  function createPendingKeyStore() {
    const pending = new Map();
    return {
      keyFor(payload) {
        const signature = JSON.stringify(payload);
        if (!pending.has(signature)) pending.set(signature, root.crypto.randomUUID());
        return pending.get(signature);
      },
      clear(payload) {
        pending.delete(JSON.stringify(payload));
      },
    };
  }

  function createAttemptStore(keys) {
    let attempt = null;
    return {
      begin(body, serialized, inputSignature) {
        if (attempt) return attempt;
        attempt = { body, key: keys.keyFor(body), serialized, inputSignature };
        return attempt;
      },
      current() { return attempt; },
      succeeded() {
        if (!attempt) return;
        keys.clear(attempt.body);
        attempt = null;
      },
      failed(status) {
        if (attempt && Number.isInteger(status) && status >= 400 && status < 500) {
          keys.clear(attempt.body);
          attempt = null;
          return true;
        }
        return false;
      },
      startOver() {
        if (attempt) keys.clear(attempt.body);
        attempt = null;
      },
    };
  }

  function tenderTotal(rows) {
    return (rows || []).reduce((total, row) => total + Number(row.amount || 0), 0);
  }

  function dropZeroTenderRows(rows) {
    return (rows || []).filter((row) => !(typeof row.amount === "number" && row.amount === 0));
  }

  function normalizeReference(value) {
    return typeof value === "string" ? value.trim() : "";
  }

  const BIDI_CONTROLS = new Set([
    "\u061c", "\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
  ]);
  const VISUALLY_BLANK = new Set(["\u115f", "\u1160", "\u2800", "\u3164", "\uffa0"]);

  function referenceHasVisibleText(ref) {
    if (/[\p{Cc}]/u.test(ref)) return false;
    for (const ch of ref) if (BIDI_CONTROLS.has(ch)) return false;
    for (const ch of ref) {
      if (!VISUALLY_BLANK.has(ch) && /[\p{L}\p{N}\p{P}\p{S}]/u.test(ch)) return true;
    }
    return false;
  }

  function validateTenders(rows, payable, hasCustomer) {
    if (!Array.isArray(rows) || !rows.length || !Number.isInteger(payable) || payable <= 0) return false;
    const allowed = new Set(["cash", "upi", "card", "other", "credit"]);
    const seen = new Set();
    for (const row of rows) {
      if (!row || !allowed.has(row.mode) || seen.has(row.mode) || !Number.isInteger(row.amount) || row.amount <= 0) return false;
      seen.add(row.mode);
      if (row.tendered != null && (row.mode !== "cash" || !Number.isInteger(row.tendered) || row.tendered < row.amount)) return false;
      if (row.mode === "other") {
        const ref = normalizeReference(row.ref);
        if (!ref || ref.length > 100 || !referenceHasVisibleText(ref)) return false;
      }
      if (row.mode === "credit" && !hasCustomer) return false;
    }
    if (tenderTotal(rows) !== payable) return false;
    const credit = rows.find((row) => row.mode === "credit");
    if (credit) {
      const nonCredit = rows.filter((row) => row.mode !== "credit").reduce((total, row) => total + row.amount, 0);
      if (credit.amount !== payable - nonCredit) return false;
    }
    return true;
  }

  function saleReviewMatches(reviewed, current) {
    if (!reviewed || !current) return false;
    for (const key of ["net_total", "customer_id", "whole_bill_discount_paise"]) {
      if ((reviewed[key] ?? null) !== (current[key] ?? null)) return false;
    }
    const material = (lines) => (lines || []).map((line) => [
      line.item_id, line.qty_milli, line.unit_price ?? null, line.discount_bp ?? null, line.discount,
      line.whole_bill_discount_paise ?? null, line.batch_id ?? null,
    ]);
    return JSON.stringify(material(reviewed.lines)) === JSON.stringify(material(current.lines));
  }

  // Out-of-state buyer GSTIN (owner rule 2026-11-27): the server decides; the screen only asks for the approver.
  function placeOfSupplyView(p, currentCustomerId) {
    const check = p && p.place_of_supply_check;
    if (!check || check.status !== "needs_approval" || (p.customer_id ?? null) !== (currentCustomerId ?? null)) {
      return { show: false, sharedWithDiscount: false, message: "" };
    }
    return { show: true, sharedWithDiscount: Boolean(p.approval_required), message: String(check.message || "") };
  }

  function pinNeeded(approverId, meId) {
    return Number(approverId) > 0 && Number(approverId) !== Number(meId);
  }

  function applyPlaceOfSupplyApproval(body, p, choice) {
    const check = p && p.place_of_supply_check;
    if (!check || check.status !== "needs_approval") return body;
    if (p.approval_required) {
      if (Number(body.discount_approved_by) > 0) body.place_of_supply_approved_by = Number(body.discount_approved_by);
      return body;
    }
    const approverId = Number(choice && choice.approverId);
    if (!(approverId > 0)) return body;
    body.place_of_supply_approved_by = approverId;
    if (pinNeeded(approverId, choice.meId)) body.approver_pin = String(choice.pin || "");
    return body;
  }

  // ---- Insufficient-stock override (Priority 1 / group 1). The server decides; the screen only asks for the approver. ----
  // A bill carries ONE approver_pin, so one approver covers every approval on it: discount, buyer GSTIN state and stock.
  function htmlEscape(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }

  function approversOf(users) {
    return (Array.isArray(users) ? users : []).filter((u) => u && u.active && (u.role === "owner" || u.role === "manager"));
  }

  function shortfallsOf(p) {
    return p && Array.isArray(p.stock_shortfalls) ? p.stock_shortfalls : [];
  }

  function sharedApproval(p) {
    if (p && p.approval_required) return "discount";
    return p && p.place_of_supply_check && p.place_of_supply_check.status === "needs_approval" ? "place_of_supply" : "";
  }

  function stockApprovalView(p, currentCustomerId) {
    const list = shortfallsOf(p);
    if (!list.length || (p.customer_id ?? null) !== (currentCustomerId ?? null)) return { show: false, shared: "", shortfalls: [] };
    return { show: true, shared: sharedApproval(p), shortfalls: list };
  }

  function unitsText(milli) {
    return String((Number(milli) || 0) / 1000);
  }

  function describeShortfall(s) {
    return s.sku + " · " + s.name + ": " + unitsText(s.on_hand_milli) + " in stock, " + unitsText(s.needed_milli) + " needed";
  }

  function applyStockOverride(body, p, choice) {
    if (!shortfallsOf(p).length) return body;
    const meId = Number(choice && choice.meId) || 0;
    const selfApprover = choice && (choice.meRole === "owner" || choice.meRole === "manager") && meId > 0;
    const already = Number(body.discount_approved_by) || Number(body.place_of_supply_approved_by) || 0;
    if (already > 0) { body.override_by = already; return body; }         // that approval's PIN is already in the body
    if (sharedApproval(p)) { if (selfApprover) body.override_by = meId; return body; }
    const approverId = Number(choice && choice.approverId) || 0;
    if (!(approverId > 0)) return body;
    if (pinNeeded(approverId, meId)) {
      const pin = String(choice.pin || "");
      if (!pin) return body;                                              // no PIN, no override: the guard stops the sale
      body.approver_pin = pin;
    }
    body.override_by = approverId;
    return body;
  }

  function stockOverrideMissing(body, p) {
    return shortfallsOf(p).length > 0 && !(Number(body && body.override_by) > 0);
  }

  function stockApprovalHtml(view, ctx) {
    const lines = view.shortfalls.map((s) => "<li>" + htmlEscape(describeShortfall(s)) + "</li>").join("");
    const head = '<p class="helper"><b>Not enough stock.</b> Selling past the stock on hand needs an owner or manager to approve.</p><ul class="shortfall-list">' + lines + "</ul>";
    if (view.shared) {
      const what = view.shared === "discount" ? "discount" : "buyer GSTIN check";
      return head + '<p class="helper">The same approver chosen above for the ' + what + " also approves this stock override.</p>";
    }
    const approvers = approversOf(ctx.users);
    if (!approvers.length) return head + '<p class="helper">No owner or manager is available to approve. Ask the owner to add one on the Users screen.</p>';
    const me = ctx.me || {};
    const selfApprover = me.role === "owner" || me.role === "manager";
    const chosen = String(ctx.priorId || (selfApprover ? me.id : ""));
    const who = approvers.map((u) => htmlEscape(u.name) + " (" + htmlEscape(u.role) + ")").join(", ");
    const note = selfApprover
      ? "You can approve this yourself - no PIN needed. Or choose another owner or manager and enter their own PIN."
      : "You cannot approve your own stock override; choose an owner or manager and enter their own PIN.";
    const options = approvers.map((u) => '<option value="' + Number(u.id) + '"' + (String(u.id) === chosen ? " selected" : "") + ">" + htmlEscape(u.name) + " (" + htmlEscape(u.role) + ")</option>").join("");
    const pinHidden = !pinNeeded(chosen, me.id) && chosen !== "";
    return head + '<p class="form-hint">Who can approve: ' + who + ". " + note + '</p><label class="field">Approver *<select id="stock-approved-by"><option value="">Choose owner or manager</option>' + options +
      '</select></label><label class="field" id="stock-pin-field"' + (pinHidden ? " hidden" : "") + '>Approver PIN *<input id="stock-approver-pin" type="password" inputmode="numeric" maxlength="6" autocomplete="off" value="' + htmlEscape(ctx.priorPin || "") + '"></label>';
  }

  root.AxomSaleCheckout = {
    createPendingKeyStore, createAttemptStore, tenderTotal, validateTenders, dropZeroTenderRows, saleReviewMatches,
    normalizeReference,
    placeOfSupplyView, pinNeeded, applyPlaceOfSupplyApproval,
    approversOf, stockApprovalView, describeShortfall, applyStockOverride, stockOverrideMissing, stockApprovalHtml,
  };
})(window);
