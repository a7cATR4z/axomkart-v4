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

  function validateTenders(rows, payable, hasCustomer) {
    if (!Array.isArray(rows) || !rows.length || !Number.isInteger(payable) || payable <= 0) return false;
    const allowed = new Set(["cash", "upi", "card", "other", "credit"]);
    const seen = new Set();
    for (const row of rows) {
      if (!row || !allowed.has(row.mode) || seen.has(row.mode) || !Number.isInteger(row.amount) || row.amount <= 0) return false;
      seen.add(row.mode);
      if (row.tendered != null && (row.mode !== "cash" || !Number.isInteger(row.tendered) || row.tendered < row.amount)) return false;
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

  root.AxomSaleCheckout = {
    createPendingKeyStore, createAttemptStore, tenderTotal, validateTenders, dropZeroTenderRows, saleReviewMatches,
  };
})(window);
