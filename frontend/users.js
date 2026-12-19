/* AxomKart owner Users screen (Priority 1 / group 1). Owner only: the server refuses everyone else (403), and the nav button is
   hidden for other roles. PINs are checked as six digits, sent once, cleared from the form before the request goes out, and are
   never written to browser storage, notices or the page. The server returns no PIN or hash, only has_pin and locked. */
(function () {
  "use strict";
  var rows = [];
  var $ = function (selector) { return document.querySelector(selector); };
  var esc = function (value) { return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
    return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch];
  }); };
  var ROLES = ["owner", "manager", "cashier", "viewer"];

  function notice(message, ok) {
    var n = $("#users-notice");
    n.textContent = message; n.hidden = false; n.className = "master-notice" + (ok ? " success" : "");
  }

  async function api(path, options) {
    var config = Object.assign({}, options || {});
    config.headers = Object.assign({ "Content-Type": "application/json" }, config.headers || {});
    var response = await fetch(path, config);
    var data = {};
    try { data = await response.json(); } catch (_error) { /* the message below covers it */ }
    if (!response.ok) {
      var detail = data.detail;
      if (Array.isArray(detail)) detail = detail.map(function (item) { return item.msg || "Invalid input"; }).join("; ");
      throw new Error(typeof detail === "string" && detail ? detail : "Request failed (" + response.status + ")");
    }
    return data;
  }

  function nameOf(id) {
    var hit = rows.find(function (r) { return Number(r.id) === Number(id); });
    return hit ? hit.name : "This user";
  }

  function roleSelect(row) {
    return '<select data-user-role="' + Number(row.id) + '" data-current="' + esc(row.role) + '" aria-label="Role for ' + esc(row.name) + '">' +
      ROLES.map(function (r) { return '<option value="' + r + '"' + (r === row.role ? " selected" : "") + ">" + r[0].toUpperCase() + r.slice(1) + "</option>"; }).join("") + "</select>";
  }

  function render() {
    var me = Number((window.axomUser || {}).id) || 0;
    $("#users-rows").innerHTML = rows.length ? rows.map(function (row) {
      var own = Number(row.id) === me, flags = [row.active ? '<span class="badge">Active</span>' : '<span class="pill">Inactive</span>'];
      if (row.active && !row.has_pin) flags.push('<span class="pill row-flag">No PIN set</span>');
      if (row.locked) flags.push('<span class="pill row-flag">Locked</span>');
      var actions = [];
      if (row.locked) actions.push('<button type="button" class="purchase-action" data-user-unlock="' + Number(row.id) + '">Unlock</button>');
      if (row.active && !own) actions.push('<button type="button" class="row-action" data-user-deactivate="' + Number(row.id) + '">Deactivate</button>');
      if (!row.active) actions.push('<button type="button" class="purchase-action" data-user-reactivate="' + Number(row.id) + '">Reactivate</button>');
      return '<tr data-user-id="' + Number(row.id) + '"><td>' + esc(row.name) + (own ? '<div class="mini">You</div>' : "") + "</td><td>" +
        (row.active && !own ? roleSelect(row) : esc(row.role)) + "</td><td>" + flags.join(" ") + "</td><td>" + (actions.join(" ") || "—") + "</td></tr>";
    }).join("") : '<tr><td colspan="4" class="empty">No users.</td></tr>';
    $("#user-pin-user").innerHTML = '<option value="">Choose a user</option>' + rows.filter(function (r) { return r.active; })
      .map(function (r) { return '<option value="' + Number(r.id) + '">' + esc(r.name) + " (" + esc(r.role) + ")</option>"; }).join("");
  }

  async function load() {
    try { rows = await api("/api/users/admin"); render(); }
    catch (error) { notice(error.message); }
  }

  function pinProblem(pin, pin2, required) {
    if (!required && !pin && !pin2) return "";
    if (!/^[0-9]{6}$/.test(pin)) return "A PIN must be exactly 6 digits.";
    if (pin !== pin2) return "The two PINs do not match.";
    return "";
  }

  async function act(path, options, success) {
    try { await api(path, options); notice(success, true); }
    catch (error) { notice(error.message); }
    await load();
  }

  async function onCreate(event) {
    event.preventDefault();
    var form = $("#user-create-form"), f = form.elements;
    var name = String(f.name.value || "").trim(), role = f.role.value, pin = String(f.pin.value || ""), pin2 = String(f.pin2.value || "");
    f.pin.value = ""; f.pin2.value = "";                                   // never leave a PIN in the form
    if (!name) { notice("Enter a name for the new user."); return; }
    var problem = pinProblem(pin, pin2, false);
    if (problem) { notice(problem); return; }
    var body = { name: name, role: role };
    if (pin) body.pin = pin;
    try {
      await api("/api/users", { method: "POST", body: JSON.stringify(body) });
      form.reset();
      notice(name + " added as " + role + "." + (pin ? "" : " They cannot log in until you set a PIN."), true);
    } catch (error) { notice(error.message); }
    pin = pin2 = ""; body = null;
    await load();
  }

  async function onPin(event) {
    event.preventDefault();
    var form = $("#user-pin-form"), f = form.elements;
    var id = String(f.user_id.value || ""), pin = String(f.pin.value || ""), pin2 = String(f.pin2.value || "");
    f.pin.value = ""; f.pin2.value = "";
    if (!id) { notice("Choose a user first."); return; }
    var problem = pinProblem(pin, pin2, true);
    if (problem) { notice(problem); return; }
    var who = nameOf(id);
    try {
      await api("/api/users/" + encodeURIComponent(id) + "/pin", { method: "POST", body: JSON.stringify({ pin: pin }) });
      notice("PIN changed for " + who + ". They are signed out everywhere and must log in with the new PIN.", true);
    } catch (error) { notice(error.message); }
    pin = pin2 = "";
    await load();
  }

  async function onRoleChange(select) {
    var id = select.dataset.userRole, from = select.dataset.current, to = select.value;
    if (to === from) return;
    var who = nameOf(id);
    if (!window.confirm("Change " + who + " from " + from + " to " + to + "? It applies on their next action.")) { select.value = from; return; }
    await act("/api/users/" + encodeURIComponent(id) + "/role", { method: "POST", body: JSON.stringify({ role: to }) }, who + " is now " + to + ".");
  }

  async function onDeactivate(id) {
    var who = nameOf(id);
    if (!window.confirm("Deactivate " + who + "? They are signed out at once and cannot log in until an owner reactivates them. Their name and PIN remain reserved.")) return;
    await act("/api/users/" + encodeURIComponent(id) + "/deactivate", { method: "POST" }, who + " deactivated.");
  }

  async function onReactivate(id) {
    var who = nameOf(id);
    if (!window.confirm("Reactivate " + who + "? They will be able to log in again with their existing PIN.")) return;
    await act("/api/users/" + encodeURIComponent(id) + "/reactivate", { method: "POST" }, who + " reactivated.");
  }

  async function onUnlock(id) {
    await act("/api/users/" + encodeURIComponent(id) + "/unlock", { method: "POST" }, nameOf(id) + " unlocked. They can try their PIN again.");
  }

  document.addEventListener("click", function (event) {
    var unlock = event.target.closest("[data-user-unlock]");
    if (unlock) { return onUnlock(unlock.dataset.userUnlock); }
    var deactivate = event.target.closest("[data-user-deactivate]");
    if (deactivate) { return onDeactivate(deactivate.dataset.userDeactivate); }
    var reactivate = event.target.closest("[data-user-reactivate]");
    if (reactivate) { return onReactivate(reactivate.dataset.userReactivate); }
  });
  document.addEventListener("change", function (event) {
    var select = event.target.closest("[data-user-role]");
    if (select) { return onRoleChange(select); }
  });
  $("#user-create-form").addEventListener("submit", onCreate);
  $("#user-pin-form").addEventListener("submit", onPin);
  $("#users-refresh").addEventListener("click", load);

  window.loadUsersView = load;
  window.axomAuthReady.then(function (user) { $("#users-nav").hidden = !user || user.role !== "owner"; });
})();
