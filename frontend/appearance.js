/* Browser-local appearance preferences; no account or store data is changed.
   Two independent choices, each remembered in this browser only:
   - light/dark mode  (localStorage "axomkart.theme", unchanged from earlier builds)
   - colour preset    (localStorage "axomkart.preset"; replaces the old "axomkart.accent" accent list)
   Palettes themselves live in app.css as CSS variables selected by html[data-theme] and html[data-preset]. */
(function () {
  "use strict";
  var themes = ["light", "dark"];
  // Order here is the order shown in the selector. Ids are the values of html[data-preset] in app.css.
  var presets = [
    { id: "enterprise", label: "Enterprise Blue & Slate" },
    { id: "monochrome", label: "Monochrome & Amber" },
    { id: "teal", label: "Teal & Deep Navy" }
  ];
  var defaultPreset = "teal"; // closest to the look of earlier builds (green accent on navy)
  // Earlier builds stored an accent colour. Map it once, on read, to the nearest preset; the old key is never rewritten or removed.
  var legacyAccent = [["green", "teal"], ["blue", "enterprise"], ["orange", "monochrome"]]; // "purple" and unknown values use the default

  function ids() { return presets.map(function (p) { return p.id; }); }
  function readRaw(key) {
    try { return window.localStorage.getItem(key); } catch (_) { return null; }
  }
  function pick(value, allowed, fallback) { return typeof value === "string" && allowed.indexOf(value) >= 0 ? value : fallback; }
  function legacyPreset() {
    var accent = readRaw("axomkart.accent");
    for (var i = 0; i < legacyAccent.length; i++) if (legacyAccent[i][0] === accent) return legacyAccent[i][1];
    return defaultPreset;
  }

  var theme = pick(readRaw("axomkart.theme"), themes, "light");
  var preset = pick(readRaw("axomkart.preset"), ids(), legacyPreset());

  function apply() {
    document.documentElement.dataset.theme = theme;
    document.documentElement.dataset.preset = preset;
  }
  function save(key, value) { try { window.localStorage.setItem(key, value); } catch (_) { /* keep the current-session choice */ } }

  function install() {
    apply();
    var header = document.querySelector("main > header");
    if (!header || document.getElementById("appearance-controls")) return;
    var group = document.createElement("div"); group.id = "appearance-controls"; group.className = "appearance-controls";
    var selectLabel = document.createElement("label"); selectLabel.className = "appearance-preset";
    selectLabel.appendChild(document.createTextNode("Preset "));
    var select = document.createElement("select"); select.setAttribute("aria-label", "Appearance preset");
    presets.forEach(function (entry) {
      var option = document.createElement("option"); option.value = entry.id; option.textContent = entry.label; select.appendChild(option);
    });
    select.value = preset;
    select.addEventListener("change", function () {
      preset = pick(select.value, ids(), defaultPreset);
      select.value = preset;
      save("axomkart.preset", preset); apply();
    });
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
