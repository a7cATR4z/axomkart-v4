/* Owner-managed company profile. Values are stored in the existing settings table. */
(() => {
  const form = document.querySelector("#company-form");
  if (!form) return;
  const notice = document.querySelector("#company-notice");
  const save = document.querySelector("#company-save");
  let owner = false;
  let loaded = false;

  function show(message, ok) {
    notice.textContent = message;
    notice.hidden = false;
    notice.className = "master-notice" + (ok ? " success" : "");
  }

  function setBusy(busy) {
    save.disabled = busy || !owner;
    document.querySelector("#company-reload").disabled = busy;
  }

  async function loadProfile() {
    setBusy(true);
    try {
      const response = await fetch("/api/company-profile");
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not load company profile.");
      for (const [key, value] of Object.entries(data)) {
        const field = form.elements.namedItem(key);
        if (field) field.value = value == null ? "" : value;
      }
      loaded = true;
      if (!owner) show("Only the owner can change company details. You can view the saved profile here.", true);
      else if (!String(data.shop_name || "").trim()) show("Add your shop name and contact details, then save the profile.", false);
      else { notice.hidden = true; }
    } catch (error) {
      show(error.message || "Could not load company profile.", false);
    } finally { setBusy(false); }
  }

  document.addEventListener("click", event => {
    const button = event.target.closest('[data-view="company"]');
    if (button && !loaded) loadProfile();
    if (event.target.closest("#company-reload")) loadProfile();
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!owner) { show("Only the owner can save company details.", false); return; }
    const body = Object.fromEntries(new FormData(form).entries());
    body.shop_gstin = body.shop_gstin.trim().toUpperCase();
    body.shop_gst_state_code = body.shop_gst_state_code.trim();
    setBusy(true);
    try {
      const response = await fetch("/api/company-profile", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await response.json();
      if (!response.ok) {
        const detail = data.detail;
        throw new Error(typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map(x => x.msg).join("; ") : "Could not save company profile.");
      }
      loaded = true;
      show("Company profile saved.", true);
    } catch (error) {
      show(error.message || "Could not save company profile.", false);
    } finally { setBusy(false); }
  });
  window.axomAuthReady.then(user => {
    owner = Boolean(user && user.role === "owner");
    save.disabled = !owner;
    if (!owner && loaded) show("Only the owner can change company details. You can view the saved profile here.", true);
  });
})();
