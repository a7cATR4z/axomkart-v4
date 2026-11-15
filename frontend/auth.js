/* AxomKart M3: login, logout and session handling for the browser UI.
   - Every request to /api/ carries the X-AxomKart-Request header (the server refuses state-changing requests without it).
   - The session lives in an HttpOnly cookie that scripts cannot read; this file never sees or stores a token or a PIN beyond
     the moment the PIN is sent to POST /api/auth/login.
   - When the server answers 401 (never logged in, session ended, user deactivated) the login screen is shown.
   - The cashier / approver identity is the logged-in user; the screens no longer let anyone pick one. */
(function () {
  "use strict";
  var CSRF = { "X-AxomKart-Request": "1" };
  var nativeFetch = window.fetch.bind(window);
  var user = null, booted = false, overlay = null;
  var ready, resolveReady;
  window.axomAuthReady = ready = new Promise(function (resolve) { resolveReady = resolve; });
  window.axomUser = null;

  function urlOf(input) { return typeof input === "string" ? input : (input && input.url) || ""; }
  function isApi(input) {
    var url = urlOf(input);
    return url.indexOf("/api/") === 0 || url.indexOf(window.location.origin + "/api/") === 0;
  }

  window.fetch = async function (input, init) {
    if (!isApi(input)) return nativeFetch(input, init);
    var options = Object.assign({}, init || {});
    options.credentials = "same-origin";
    options.headers = Object.assign({}, CSRF, options.headers || {});
    var response = await nativeFetch(input, options);
    if (response.status === 401 && urlOf(input).indexOf("/api/auth/login") === -1) showLogin("Your session has ended. Please log in again.");
    return response;
  };

  function el(tag, props, children) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function (key) { node[key] = props[key]; });
    (children || []).forEach(function (child) { node.appendChild(typeof child === "string" ? document.createTextNode(child) : child); });
    return node;
  }

  function setUser(next) {
    user = next;
    window.axomUser = next;
    var label = document.getElementById("cashier-name");
    if (label) label.textContent = next.name + " (" + next.role + ")";
    var holder = document.querySelector("header .user");
    if (holder && !document.getElementById("logout")) {
      var button = el("button", { id: "logout", className: "link", type: "button", textContent: "Log out" });
      button.addEventListener("click", logout);
      holder.appendChild(document.createTextNode("  "));
      holder.appendChild(button);
    }
  }

  async function logout() {
    try { await nativeFetch("/api/auth/logout", { method: "POST", headers: CSRF, credentials: "same-origin" }); } catch (e) { /* the cookie is cleared by the server; reload anyway */ }
    window.location.reload();
  }

  async function showLogin(message) {
    if (overlay) { if (message) overlay.querySelector(".login-msg").textContent = message; return; }
    var names = { state: "unknown", names: [] };
    try {
      var response = await nativeFetch("/api/auth/names", { credentials: "same-origin" });
      if (response.ok) names = await response.json();
    } catch (e) { /* offline: the message below says so */ }
    var select = el("select", { name: "name", required: true }, names.names.map(function (n) { return el("option", { value: n, textContent: n }); }));
    var pin = el("input", { type: "password", name: "pin", required: true, maxLength: 6, minLength: 6, pattern: "[0-9]{6}",
                            inputMode: "numeric", autocomplete: "off", placeholder: "6-digit PIN" });
    var msg = el("p", { className: "login-msg", role: "alert" });
    var form = el("form", { className: "login-card" }, [
      el("h2", {}, ["Log in to AxomKart"]),
      el("label", { className: "field" }, ["Name", select]),
      el("label", { className: "field" }, ["PIN", pin]),
      el("button", { className: "primary wide", type: "submit", textContent: "Log in" }),
      msg
    ]);
    overlay = el("div", { className: "login-overlay" }, [form]);
    document.body.appendChild(overlay);
    if (message) msg.textContent = message;
    if (names.state === "not_configured") {
      msg.textContent = "No PIN has been set up yet. On this computer run: python tools\\m3_auth_admin.py setup-owner --name <owner name>";
    } else if (names.state === "key_missing" || names.state === "key_mismatch") {
      msg.textContent = "The authentication key file is missing or does not match this database, so nobody can log in. Restore the key file that belongs to this database.";
    } else if (!names.names.length) {
      msg.textContent = "The store is not reachable, or nobody can log in yet.";
    }
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      msg.textContent = "";
      try {
        var r = await nativeFetch("/api/auth/login", { method: "POST", headers: Object.assign({ "Content-Type": "application/json" }, CSRF),
                                                       credentials: "same-origin", body: JSON.stringify({ name: select.value, pin: pin.value }) });
        pin.value = "";
        var data = {};
        try { data = await r.json(); } catch (e) { /* not JSON */ }
        if (!r.ok) { msg.textContent = typeof data.detail === "string" ? data.detail : "Could not log in."; return; }
        overlay.remove(); overlay = null;
        setUser(data.user);
        if (booted) window.location.reload(); else { booted = true; resolveReady(user); }
      } catch (e) { msg.textContent = "Could not reach the store: " + e.message; }
    });
    pin.focus();
  }

  async function init() {
    try {
      var r = await nativeFetch("/api/auth/me", { credentials: "same-origin" });
      if (r.ok) { setUser(await r.json()); booted = true; resolveReady(user); return; }
    } catch (e) { /* fall through to the login screen */ }
    showLogin();
  }

  window.axomAuthInternals = { showLogin: showLogin, isApi: isApi, CSRF: CSRF };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
