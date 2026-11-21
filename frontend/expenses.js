/* Additive owner/manager Expenses & P&L screen. The journal remains the sole business record. */
(function () {
  "use strict";
  var loaded = false, busy = false;
  var pendingExpenseKeys = new Map();
  var $ = function (selector) { return document.querySelector(selector); };
  var esc = function (value) { return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
    return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch];
  }); };
  var money = function (paise) { return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format((Number(paise) || 0) / 100); };
  var todayIst = function () { return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date()); };
  var freshKey = function () { return window.crypto && crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2); };
  function keyForExpense(payload) {
    var signature = JSON.stringify(payload), key = pendingExpenseKeys.get(signature);
    if (!key) { key = freshKey(); pendingExpenseKeys.set(signature, key); }
    return { signature: signature, key: key };
  }

  async function api(path, options) {
    var config = Object.assign({}, options || {});
    config.headers = Object.assign({ "Content-Type": "application/json" }, config.headers || {});
    var response = await fetch(path, config);
    var data = {};
    try { data = await response.json(); } catch (_error) { /* error is shown below */ }
    if (!response.ok) {
      var detail = data.detail;
      if (Array.isArray(detail)) detail = detail.map(function (item) { return item.msg || "Invalid input"; }).join("; ");
      throw new Error(typeof detail === "string" ? detail : "Request failed (" + response.status + ")");
    }
    return data;
  }

  function notice(message, ok) {
    var node = $("#expenses-notice");
    node.textContent = message;
    node.hidden = false;
    node.className = "master-notice" + (ok ? " success" : " error");
  }

  function expenseRows(rows) {
    $("#expense-count").textContent = rows.length + (rows.length === 1 ? " expense" : " expenses");
    if (!rows.length) {
      $("#expense-rows").innerHTML = '<tr><td colspan="6" class="empty">No expenses recorded yet.</td></tr>';
      return;
    }
    var isOwner = window.axomUser && window.axomUser.role === "owner";
    $("#expense-rows").innerHTML = rows.map(function (row) {
      var reversed = row.status === "reversed";
      var reference = '<b>' + esc(row.expense_no) + '</b><div class="sku">' + esc(row.entry_date) + '</div>';
      var description = '<b>' + esc(row.category_name) + '</b><div class="sku">' + esc(row.description) + '</div>';
      if (row.reversal) description += '<div class="sku">Reversed by ' + esc(row.reversal.reference) + ' · ' + esc(row.reversal.entry_date) + ' · ' + esc(row.reversal.reason) + '</div>';
      var action = !reversed && isOwner ? '<button class="link" type="button" data-reverse="' + Number(row.expense_id) + '">Reverse</button>' : '—';
      return '<tr><td>' + reference + '</td><td>' + description + '</td><td>' + esc(row.mode) + '</td><td><span class="badge">' + (reversed ? 'Reversed' : 'Posted') + '</span></td><td class="amount">' + money(row.amount) + '</td><td>' + action + '</td></tr>';
    }).join("");
  }

  async function loadExpenses() {
    try { expenseRows(await api("/api/expenses")); }
    catch (error) { $("#expense-rows").innerHTML = '<tr><td colspan="6" class="empty error">' + esc(error.message) + '</td></tr>'; }
  }

  function pnlMarkup(report) {
    var totals = [
      ["Net sales", report.net_sales], ["COGS", report.cogs], ["Gross profit", report.gross_profit],
      ["Other income", report.other_income], ["Operating expenses", report.operating_expenses], ["Net profit", report.net_profit]
    ];
    return '<div class="stats">' + totals.map(function (pair) {
      return '<article><span>' + pair[0] + '</span><b>' + money(pair[1]) + '</b><small>₹, ledger basis</small></article>';
    }).join("") + '</div><div class="table-wrap"><table class="master-table"><thead><tr><th>ACCOUNT</th><th>TYPE</th><th class="amount">DEBIT</th><th class="amount">CREDIT</th><th class="amount">NET (DR − CR)</th></tr></thead><tbody>' +
      report.accounts.map(function (row) {
        return '<tr><td><b>' + esc(row.code) + '</b> · ' + esc(row.name) + '</td><td>' + esc(row.type) + '</td><td class="amount">' + money(row.debit) + '</td><td class="amount">' + money(row.credit) + '</td><td class="amount">' + money(row.net) + '</td></tr>';
      }).join("") + '</tbody></table></div><p class="footnote">Inclusive period ' + esc(report.start_date) + ' to ' + esc(report.end_date) + ' · generated ' + esc(report.generated_at) + '. Operational ledger report, not a tax statement.</p>';
  }

  async function runPnl(start, end) {
    try {
      var query = new URLSearchParams({ start_date: start, end_date: end });
      $("#pnl-result").innerHTML = '<div class="empty">Loading ledger report…</div>';
      $("#pnl-result").innerHTML = pnlMarkup(await api("/api/reports/profit-and-loss?" + query.toString()));
    } catch (error) { $("#pnl-result").innerHTML = '<div class="empty error">' + esc(error.message) + '</div>'; }
  }

  async function refresh() { await loadExpenses(); }

  async function submitExpense(event) {
    event.preventDefault();
    if (busy) return;
    var form = event.currentTarget, data = new FormData(form), amount = window.AxomKartMoney.parse(data.get("amount"));
    if (!amount || amount < 1 || amount > 100_000_000_000) { notice("Enter an amount from ₹0.01 through ₹1,000,000,000.00."); return; }
    var button = $("#expense-submit");
    busy = true; button.disabled = true;
    try {
      var payload = {
        category_code: data.get("category_code"), amount: amount, mode: data.get("mode"), description: String(data.get("description") || "").trim()
      };
      var pending = keyForExpense(payload);
      var result = await api("/api/expenses", { method: "POST", headers: { "Idempotency-Key": pending.key }, body: pending.signature });
      pendingExpenseKeys.delete(pending.signature);
      form.reset();
      notice("Expense " + result.expense_no + " posted · " + money(result.amount), true);
      await loadExpenses();
      var start = $("#pnl-form [name=start_date]").value, end = $("#pnl-form [name=end_date]").value;
      if (start && end && start <= result.entry_date && result.entry_date <= end) await runPnl(start, end);
    } catch (error) { notice(error.message); }
    finally { busy = false; button.disabled = false; }
  }

  async function submitPnl(event) {
    event.preventDefault();
    var form = new FormData(event.currentTarget);
    await runPnl(String(form.get("start_date") || ""), String(form.get("end_date") || ""));
  }

  async function reverse(expenseId) {
    var reason = window.prompt("Reason for reversing this expense (required):");
    if (reason === null) return;
    if (!reason.trim()) { notice("Enter a reason to reverse the expense."); return; }
    try {
      var result = await api("/api/expenses/" + encodeURIComponent(expenseId) + "/reversal", {
        method: "POST", headers: { "Idempotency-Key": freshKey() }, body: JSON.stringify({ reason: reason.trim() })
      });
      notice("Expense reversal " + result.reference + " posted.", true);
      await loadExpenses();
      var start = $("#pnl-form [name=start_date]").value, end = $("#pnl-form [name=end_date]").value;
      if (start && end) await runPnl(start, end);
    } catch (error) { notice(error.message); }
  }

  function loadView() {
    if (loaded) { refresh(); return; }
    loaded = true;
    var today = todayIst();
    $("#pnl-form [name=start_date]").value = today;
    $("#pnl-form [name=end_date]").value = today;
    $("#expense-form").addEventListener("submit", submitExpense);
    $("#pnl-form").addEventListener("submit", submitPnl);
    $("#expenses-refresh").addEventListener("click", refresh);
    $("#expense-rows").addEventListener("click", function (event) {
      var button = event.target.closest("[data-reverse]");
      if (button) reverse(Number(button.dataset.reverse));
    });
    loadExpenses();
    runPnl(today, today);
  }

  window.loadExpensesView = loadView;
  window.axomAuthReady.then(function (user) {
    var nav = $("#expenses-nav");
    nav.hidden = !user || (user.role !== "owner" && user.role !== "manager");
  });
})();
