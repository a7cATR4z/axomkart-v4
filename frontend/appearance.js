/* Browser-local appearance preferences; no account or store data is changed. */
(function () {
  "use strict";
  var themes = ["light", "dark"];
  var accents = ["green", "blue", "purple", "orange"];
  function read(key, allowed, fallback) {
    try { var value = window.localStorage.getItem(key); return allowed.indexOf(value) >= 0 ? value : fallback; }
    catch (_) { return fallback; }
  }
  var theme = read("axomkart.theme", themes, "light");
  var accent = read("axomkart.accent", accents, "green");
  function apply() {
    document.documentElement.dataset.theme = theme;
    document.documentElement.dataset.accent = accent;
  }
  function save(key, value) { try { window.localStorage.setItem(key, value); } catch (_) { /* keep the current-session choice */ } }
  function install() {
    apply();
    var header = document.querySelector("main > header");
    if (!header || document.getElementById("appearance-controls")) return;
    var group = document.createElement("div"); group.id = "appearance-controls"; group.className = "appearance-controls";
    var selectLabel = document.createElement("label"); selectLabel.className = "appearance-accent";
    selectLabel.appendChild(document.createTextNode("Accent "));
    var select = document.createElement("select"); select.setAttribute("aria-label", "Accent colour");
    [["green", "Green"], ["blue", "Blue"], ["purple", "Purple"], ["orange", "Orange"]].forEach(function (entry) {
      var option = document.createElement("option"); option.value = entry[0]; option.textContent = entry[1]; select.appendChild(option);
    });
    select.value = accent;
    select.addEventListener("change", function () { accent = accents.indexOf(select.value) >= 0 ? select.value : "green"; save("axomkart.accent", accent); apply(); });
    selectLabel.appendChild(select);
    var toggle = document.createElement("button"); toggle.type = "button"; toggle.className = "appearance-toggle";
    function label() { toggle.textContent = theme === "dark" ? "Light mode" : "Dark mode"; toggle.setAttribute("aria-pressed", theme === "dark" ? "true" : "false"); }
    label();
    toggle.addEventListener("click", function () { theme = theme === "dark" ? "light" : "dark"; save("axomkart.theme", theme); apply(); label(); });
    group.appendChild(selectLabel); group.appendChild(toggle);
    var user = header.querySelector(".user"); header.insertBefore(group, user || null);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install); else install();
})();
