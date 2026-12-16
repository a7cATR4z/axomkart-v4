(function () {
  "use strict";

  var loaded = false;

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>\"']/g, function (char) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[char];
    });
  }

  function formatMoney(paise) {
    return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" })
      .format((Number(paise) || 0) / 100);
  }

  function showError(message) {
    var notice = document.querySelector("#trial-balance-notice");
    notice.textContent = message;
    notice.className = "master-notice";
    notice.hidden = false;
  }

  function render(rows) {
    var debit = rows.reduce(function (total, row) { return total + Number(row.debit || 0); }, 0);
    var credit = rows.reduce(function (total, row) { return total + Number(row.credit || 0); }, 0);
    var difference = debit - credit;
    document.querySelector("#trial-balance-debit").textContent = formatMoney(debit);
    document.querySelector("#trial-balance-credit").textContent = formatMoney(credit);
    document.querySelector("#trial-balance-difference").textContent = formatMoney(Math.abs(difference));
    document.querySelector("#trial-balance-status").textContent = difference === 0 ? "Balanced" : (difference > 0 ? "Debits exceed credits" : "Credits exceed debits");
    document.querySelector("#trial-balance-count").textContent = rows.length + (rows.length === 1 ? " account" : " accounts");

    var body = document.querySelector("#trial-balance-rows");
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty">No account balances returned.</td></tr>';
      return;
    }
    body.innerHTML = rows.map(function (row) {
      var net = Number(row.net || 0);
      var side = net > 0 ? "DR" : net < 0 ? "CR" : "—";
      return "<tr><td>" + escapeHtml(row.code) + "</td><td>" + escapeHtml(row.name) +
        "</td><td>" + escapeHtml(row.type) + "</td><td class=\"amount\">" + formatMoney(row.debit) +
        "</td><td class=\"amount\">" + formatMoney(row.credit) + "</td><td class=\"amount\">" +
        (side === "—" ? "—" : formatMoney(Math.abs(net)) + " " + side) + "</td></tr>";
    }).join("");
  }

  async function load() {
    var button = document.querySelector("#trial-balance-refresh");
    var body = document.querySelector("#trial-balance-rows");
    var notice = document.querySelector("#trial-balance-notice");
    button.disabled = true;
    notice.hidden = true;
    body.innerHTML = '<tr><td colspan="6" class="empty">Loading trial balance…</td></tr>';
    try {
      var rows = await api("/api/reports/trial-balance");
      render(Array.isArray(rows) ? rows : []);
      var difference = (rows || []).reduce(function (total, row) {
        return total + Number(row.debit || 0) - Number(row.credit || 0);
      }, 0);
      if (difference === 0) {
        notice.textContent = "Debits and credits balance. Review the account rows and reconcile customer and supplier balances separately.";
        notice.className = "master-notice success";
        notice.hidden = false;
      } else {
        showError("Trial balance difference: " + formatMoney(Math.abs(difference)) +
          (difference > 0 ? " debit" : " credit") + ". Check the posted ledger entries.");
      }
    } catch (error) {
      body.innerHTML = '<tr><td colspan="6" class="empty error">Could not load trial balance.</td></tr>';
      showError(error && error.message ? error.message : "Could not load trial balance.");
    } finally {
      button.disabled = false;
    }
  }

  function loadView() {
    if (!loaded) {
      loaded = true;
      document.querySelector("#trial-balance-refresh").addEventListener("click", load);
    }
    load();
  }

  window.loadTrialBalanceView = loadView;
})();
