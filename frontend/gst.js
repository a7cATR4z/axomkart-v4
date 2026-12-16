/* Additive owner/manager GST screen: read-only workings, set-offs, correction of the latest set-off, GST payments.
   The server decides everything (role, period lock, figure ties, dating). Nothing here is calculated or auto-filled:
   figures are entered as given, confirmed, and posted once. Workings are operational, not a filing. */
(function () {
  "use strict";
  var loaded = false, busy = false, prefilledFor = null, latest = null;
  var setoffSeq = 0, paymentSeq = 0, workingsSeq = 0;   // per-loader call counters: only the newest call's answer is applied
  var pending = {};   // one attempt per endpoint: { signature, key }. A different body replaces it, so a stale key is never reused.
  var MAX_PAISE = 100000000000;
  var KEYS = ["igst_credit_used", "cgst_credit_used", "sgst_credit_used", "payable_igst", "payable_cgst", "payable_sgst"];
  var LABEL = {
    igst_credit_used: "IGST credit used", cgst_credit_used: "CGST credit used", sgst_credit_used: "SGST credit used",
    payable_igst: "IGST payable", payable_cgst: "CGST payable", payable_sgst: "SGST payable"
  };
  var MODES = ["cash", "upi", "card", "bank"];
  var ACCOUNTS = { "1000": "Cash", "1010": "Bank/UPI", "1201": "Input CGST", "1202": "Input SGST", "1203": "Input IGST",
    "2100": "Output CGST", "2101": "Output SGST", "2102": "Output IGST", "2200": "GST Payable (after set-off)" };
  var $ = function (selector) { return document.querySelector(selector); };
  var esc = function (value) { return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
    return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch];
  }); };
  var money = function (paise) { return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format((Number(paise) || 0) / 100); };
  var rupees = function (paise) { var p = Number(paise) || 0; return Math.floor(p / 100) + "." + String(p % 100).padStart(2, "0"); };
  var words = function (code) { return String(code == null ? "" : code).replace(/_/g, " "); };
  var freshKey = function () { return window.crypto && crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2); };
  function keyFor(url, payload) {
    var signature = JSON.stringify(payload), current = pending[url];
    if (!current || current.signature !== signature) { current = { signature: signature, key: freshKey() }; pending[url] = current; }
    return { url: url, signature: signature, key: current.key };
  }

  async function api(path, options, meta) {
    var config = Object.assign({}, options || {});
    config.headers = Object.assign({ "Content-Type": "application/json" }, config.headers || {});
    var response;
    try { response = await fetch(path, config); }
    catch (networkError) {
      // No HTTP response at all: the server may or may not have posted, so the caller must not assume either.
      var lost = new Error(networkError && networkError.message ? networkError.message : "Network error");
      lost.noResponse = true;
      throw lost;
    }
    var data = {};
    try { data = await response.json(); } catch (_error) { /* error is shown below */ }
    if (meta) meta.replayed = !!(config.method === "POST" && response.ok && (response.status === 200 ||
      (response.headers && response.headers.get && response.headers.get("Idempotent-Replay") === "true")));
    if (config.method === "POST" && response.status >= 500) {
      // A 5xx (for example a proxy timeout) can arrive after the server posted: treat the outcome as unknown, like a lost response.
      var unknown = new Error("Request failed (" + response.status + ")");
      unknown.noResponse = true;
      throw unknown;
    }
    if (!response.ok) {
      var detail = data.detail;
      if (Array.isArray(detail)) detail = detail.map(function (item) { return item.msg || "Invalid input"; }).join("; ");
      throw new Error(typeof detail === "string" ? detail : "Request failed (" + response.status + ")");
    }
    return data;
  }

  function notice(message, ok) {
    var node = $("#gst-notice");
    node.textContent = message;
    node.hidden = false;
    node.className = "master-notice" + (ok ? " success" : " error");
  }

  function setBusy(flag) {
    busy = flag;
    ["#gst-so-submit", "#gst-co-submit", "#gst-pay-submit", "#gst-refresh", "#gst-draft-preview"].forEach(function (selector) { var node = $(selector); if (node) node.disabled = flag; });
  }

  // ---------- A. Workings (read-only) ----------
  function table(head, body) {
    return '<div class="table-wrap"><table class="master-table"><thead><tr>' + head.map(function (h) { return '<th' + (["COUNT", "OPENING", "DEBIT", "CREDIT", "CLOSING", "DIFFERENCE", "NET"].indexOf(h) >= 0 ? ' class="amount"' : "") + ">" + esc(h) + "</th>"; }).join("") +
      "</tr></thead><tbody>" + body + "</tbody></table></div>";
  }
  function pairs(object) {
    var names = Object.keys(object || {});
    if (!names.length) return '<div class="empty">None.</div>';
    return table(["ITEM", "COUNT"], names.map(function (name) {
      return "<tr><td>" + esc(words(name)) + '</td><td class="amount">' + esc(object[name]) + "</td></tr>";
    }).join(""));
  }
  function renderWorkings(report) {
    var parts = [];
    parts.push('<p class="footnote">' + esc(report.start_date) + " to " + esc(report.end_date) + " · generated " + esc(report.generated_at_ist) + " IST · " +
      esc(words(report.report_status)) + " · " + esc(words(report.filing_readiness)) + "</p>");
    (report.warnings || []).forEach(function (warning) { parts.push('<div class="master-notice">' + esc(warning.message) + "</div>"); });
    var reasons = report.readiness_reasons || [];
    parts.push("<h3>Why it is not ready</h3>" + (reasons.length
      ? "<ul>" + reasons.map(function (reason) { return "<li>" + esc(words(reason)) + "</li>"; }).join("") + "</ul>"
      : '<div class="empty">No readiness reasons were returned.</div>'));
    var opening = report.opening || {};
    var labels = report.labels || {}, caveats = Object.keys(labels);
    if (caveats.length) parts.push("<h3>What these workings do not cover</h3><ul>" + caveats.map(function (name) {
      return "<li>" + esc(words(name)) + ": " + esc(words(labels[name])) + "</li>";
    }).join("") + "</ul>");
    parts.push("<h3>GST opening</h3><p>" + esc(words(opening.status)) + "</p>");
    parts.push("<h3>Counts</h3>" + pairs(report.counts));
    parts.push("<h3>Data gaps</h3>" + pairs(report.data_gaps));
    var waiting = report.classification_pending || [];
    if (waiting.length) parts.push("<h3>Classification pending</h3>" + table(["BILL", "DATE", "ITEM", "TAXABLE"], waiting.map(function (row) {
      return "<tr><td>" + esc(row.invoice_no) + "</td><td>" + esc(row.bill_date) + "</td><td>" + esc(row.product) +
        '</td><td class="amount">' + money(row.taxable_paise) + "</td></tr>";
    }).join("")));
    parts.push("<h3>Ledger bridge</h3>" + table(["ACCOUNT", "OPENING", "DEBIT", "CREDIT", "CLOSING"], (report.ledger_bridge || []).map(function (row) {
      return "<tr><td><b>" + esc(row.account_code) + '</b><div class="sku">' + esc(ACCOUNTS[row.account_code] || "") + "</div></td>" +
        '<td class="amount">' + money(row.opening_signed_paise) + '</td><td class="amount">' + money(row.debit_paise) +
        '</td><td class="amount">' + money(row.credit_paise) + '</td><td class="amount">' + money(row.closing_signed_paise) + "</td></tr>";
    }).join("")));
    var exceptions = report.exceptions || [];
    parts.push("<h3>Exceptions</h3>" + (exceptions.length ? table(["TYPE", "DOCUMENT", "ACCOUNT / HEAD", "DIFFERENCE"], exceptions.map(function (row) {
      return "<tr><td>" + esc(words(row.type)) + "</td><td>" + esc(row.document_ref || row.source_ref || "") + "</td><td>" + esc(row.account_code || "") +
        " " + esc(row.head || "") + '</td><td class="amount">' + money(row.difference_paise) + "</td></tr>";
    }).join("")) : '<div class="empty">None.</div>'));
    var moves = report.unclassified_movements || [];
    parts.push("<h3>Unclassified movements</h3>" + (moves.length ? table(["DATE", "SOURCE", "ACCOUNT", "NET"], moves.map(function (row) {
      return "<tr><td>" + esc(row.journal_entry_date) + "</td><td>" + esc(row.source_type) + " " + esc(row.source_ref) + "</td><td>" + esc(row.account_code) +
        '</td><td class="amount">' + money(row.net_paise) + "</td></tr>";
    }).join("")) : '<div class="empty">None.</div>'));
    $("#gst-wk-result").innerHTML = parts.join("");
  }

  function currentPeriodKey(type) {
    var now = new Date(), year = now.getFullYear(), month = now.getMonth() + 1;
    if (type !== "quarter") return year + "-" + String(month).padStart(2, "0");
    var fy = month >= 4 ? year : year - 1, quarter = Math.floor(((month + 8) % 12) / 3) + 1;
    return fy + "-" + String((fy + 1) % 100).padStart(2, "0") + "-Q" + quarter;
  }

  async function loadWorkings(event) {
    event.preventDefault();
    var mine = ++workingsSeq;
    var data = new FormData(event.currentTarget);
    var type = String(data.get("period_type") || "month"), key = String(data.get("period_key") || "").trim();
    if (type !== "month" && type !== "quarter") { $("#gst-wk-result").innerHTML = '<div class="empty error">Choose month or quarter.</div>'; return; }
    if (!key) { $("#gst-wk-result").innerHTML = '<div class="empty error">Enter the period.</div>'; return; }
    try {
      var report = await api("/api/reports/gst-workings?period_type=" + encodeURIComponent(type) + "&period_key=" + encodeURIComponent(key));
      if (mine !== workingsSeq) return;   // a newer request was made: this answer is stale, drop it silently
      renderWorkings(report);
    } catch (error) {
      if (mine !== workingsSeq) return;
      $("#gst-wk-result").innerHTML = '<div class="empty error">' + esc(error.message) + "</div>";
    }
  }

  // ---------- A2. Draft GSTR-1 JSON download (guarded; readiness stays not_ready_to_file) ----------
  var lastDraftBody = null;
  function draftBody() {
    var data = new FormData($("#gst-draft-form"));
    return {
      period_type: $("#gst-wk-type").value,
      period_key: String($("#gst-wk-key").value || "").trim(),
      attestations: {
        no_reverse_charge_supplies: Boolean(data.get("att_no_reverse_charge_supplies")),
        no_sez_or_deemed_export_supplies: Boolean(data.get("att_no_sez_or_deemed_export_supplies")),
        no_ecommerce_supplies: Boolean(data.get("att_no_ecommerce_supplies")),
        no_differential_percent_supplies: Boolean(data.get("att_no_differential_percent_supplies")),
        no_export_supplies: Boolean(data.get("att_no_export_supplies")),
        no_cess_supplies: Boolean(data.get("att_no_cess_supplies")),
        aato_band: String(data.get("aato_band") || "")
      }
    };
  }
  function blockerHtml(blocker) {
    var labels = { correctable_in_app: "Correctable in app", requires_source_correction: "Needs source correction", not_yet_mapped: "Not yet mapped to verified format" };
    var html = '<div class="empty error"><b>' + esc(labels[blocker.category] || blocker.category) + ":</b> " + esc(blocker.message);
    if (blocker.invoice_no) html += "<br>Invoice/credit note: " + esc(blocker.invoice_no) + (blocker.line_id ? " · line " + esc(blocker.line_id) : "");
    if (blocker.current_value != null) html += "<br>Current value: " + esc(typeof blocker.current_value === "object" ? JSON.stringify(blocker.current_value) : blocker.current_value);
    if (blocker.correction && blocker.correction.route) html += "<br>" + esc(blocker.correction.route);
    if (blocker.correction && blocker.correction.type === "reclassify") {
      var id = blocker.correction.bill_line_id;
      html += '<form class="gst-reclass-form" data-line-id="' + esc(id) + '"><label class="field">New class<select id="gst-reclass-class-' + esc(id) + '"><option value="nil_rated">Nil-rated</option><option value="exempt">Exempt</option><option value="non_gst">Non-GST</option></select></label>' +
        '<label class="field">Reason *<input id="gst-reclass-reason-' + esc(id) + '" maxlength="300"></label>' +
        '<label class="field"><input type="checkbox" id="gst-reclass-confirm-' + esc(id) + '"> I confirm this reclassification (recorded with actor, before/after and timestamp)</label>' +
        '<button type="button" class="secondary gst-reclass-btn" data-line-id="' + esc(id) + '">Reclassify line</button></form>';
    }
    if (blocker.correction && blocker.correction.type === "draft_field") {
      var lineId = blocker.correction.bill_line_id, field = blocker.correction.field, key = esc(field) + "-" + esc(lineId);
      html += '<form class="gst-draftcorr-form"><label class="field">Correct ' + esc(field) + ' in draft<input id="gst-draftcorr-value-' + key + '" maxlength="30"></label>' +
        '<label class="field">Reason *<input id="gst-draftcorr-reason-' + key + '" maxlength="300"></label>' +
        '<label class="field"><input type="checkbox" id="gst-draftcorr-confirm-' + key + '"> I confirm (posted bill stays unchanged; correction is audited)</label>' +
        '<button type="button" class="secondary gst-draftcorr-btn" data-line-id="' + esc(lineId) + '" data-field="' + esc(field) + '">Save draft correction</button></form>';
    }
    if (blocker.correction && blocker.correction.type === "draft_bill_field") {
      var billId = blocker.correction.bill_id, billField = blocker.correction.field, billKey = esc(billField) + "-" + esc(billId);
      html += '<form class="gst-draftbill-form"><label class="field">Correct buyer GSTIN in draft<input id="gst-draftbill-value-' + billKey + '" maxlength="30"></label>' +
        '<label class="field">Reason *<input id="gst-draftbill-reason-' + billKey + '" maxlength="300"></label>' +
        '<label class="field"><input type="checkbox" id="gst-draftbill-confirm-' + billKey + '"> I confirm (posted bill stays unchanged; correction is audited)</label>' +
        '<button type="button" class="secondary gst-draftbill-btn" data-bill-id="' + esc(billId) + '" data-field="' + esc(billField) + '">Save draft correction</button></form>';
    }
    return html + "</div>";
  }
  function correctionsHtml(data) {
    var rows = (data && data.draft_corrections) || [];
    if (!rows.length) return "";
    return "<h3>Draft correction history</h3>" + table(["WHEN", "ACTOR", "INVOICE", "FIELD", "BEFORE → AFTER", "REASON"], rows.map(function (r) {
      return "<tr><td>" + esc(r.at) + "</td><td>" + esc(r.actor_name) + "</td><td>" + esc(r.invoice_no) + (r.line_no ? " line " + esc(r.line_no) : "") +
        "</td><td>" + esc(r.field_name) + "</td><td>" + esc((r.old_value == null ? "" : r.old_value) + " → " + r.new_value) +
        "</td><td>" + esc(r.reason) + "</td></tr>";
    }).join(""));
  }
  async function runPreview(body) {
    var box = $("#gst-draft-result");
    var response = await fetch("/api/gst/gstr1-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    var data = {};
    try { data = await response.json(); } catch (_ignored) { /* shown below */ }
    if (!response.ok) throw new Error((data && data.detail) || ("Preview failed (" + response.status + ")"));
    lastDraftBody = body;
    var download = $("#gst-draft-download");
    if (download) download.disabled = !data.ready_to_download;
    if (data.blockers && data.blockers.length) {
      box.innerHTML = '<p class="footnote"><b>Preview blocked — ' + data.blockers.length +
        ' issue(s) to correct. Download stays refused until they are resolved. Filing readiness stays NOT READY TO FILE.</b></p>' +
        data.blockers.map(blockerHtml).join("") + correctionsHtml(data);
    } else {
      box.innerHTML = '<div class="empty">Preview ready (DRAFT only — NOT READY TO FILE; Offline Tool CSV round-trip not yet verified). Download is unlocked.</div>' +
        "<details><summary>Preview JSON</summary><pre>" + esc(JSON.stringify(data.payload, null, 2).slice(0, 6000)) + "</pre></details>" + correctionsHtml(data);
    }
    return data;
  }
  async function previewDraft(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    try { await runPreview(draftBody()); }
    catch (error) { $("#gst-draft-result").innerHTML = '<div class="empty error">' + esc(error.message) + "</div>"; }
    finally { setBusy(false); }
  }
  async function downloadDraft() {
    if (busy || !lastDraftBody) return;
    var box = $("#gst-draft-result");
    setBusy(true);
    try {
      var response = await fetch("/api/gst/gstr1-draft", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(lastDraftBody)
      });
      if (!response.ok) {
        var detail = "";
        try { detail = (await response.json()).detail || ""; } catch (_ignored) { /* shown below */ }
        throw new Error(typeof detail === "string" && detail ? detail : "Draft refused (" + response.status + ")");
      }
      var disposition = (response.headers && response.headers.get && response.headers.get("Content-Disposition")) || "";
      var match = /filename="([^"]+)"/.exec(disposition);
      var filename = match ? match[1] : "gstr1-DRAFT-NOT-UPLOAD-READY.json";
      var url = URL.createObjectURL(await response.blob());
      var anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      // Delay BOTH anchor removal and revocation: doing either immediately can
      // cancel the download in some browsers before it starts.
      var cleanup = function () { anchor.remove(); URL.revokeObjectURL(url); };
      if (window.setTimeout) window.setTimeout(cleanup, 60000);
      else cleanup();
      box.innerHTML = '<div class="empty">Draft downloaded as <b>' + esc(filename) + "</b> — DRAFT ONLY, NOT READY TO FILE. Do not upload or file it; validation via the Offline Tool CSV import path is still pending.</div>";
    } catch (error) {
      box.innerHTML = '<div class="empty error">' + esc(error.message) + "</div>";
    } finally { setBusy(false); }
  }
  async function onDraftResultClick(event) {
    var target = event.target;
    if (!target) return;
    if (String(target.className || "").indexOf("gst-draftbill-btn") >= 0) {
      var billId = Number(target.dataset && target.dataset.billId), billField = String(target.dataset && target.dataset.field || "");
      var billKey = billField + "-" + billId;
      var billValue = String(($("#gst-draftbill-value-" + billKey) || {}).value || "").trim();
      var billReason = String(($("#gst-draftbill-reason-" + billKey) || {}).value || "").trim();
      if (!billValue) { notice("Enter the corrected buyer GSTIN."); return; }
      if (!billReason) { notice("Give a reason for the draft correction."); return; }
      if (!($("#gst-draftbill-confirm-" + billKey) || {}).checked) { notice("Tick the confirmation before saving the draft correction."); return; }
      if (busy) return;
      setBusy(true);
      try {
        await api("/api/gst/draft-bill-corrections", {
          method: "POST",
          body: JSON.stringify({ bill_id: billId, field: billField, new_value: billValue, reason: billReason })
        });
        notice("Draft correction saved (posted bill unchanged; correction audited). Preview refreshed.", true);
        await runPreview(lastDraftBody || draftBody());
      } catch (error) { notice(error.message); }
      finally { setBusy(false); }
      return;
    }
    if (String(target.className || "").indexOf("gst-draftcorr-btn") >= 0) {
      var corrLineId = Number(target.dataset && target.dataset.lineId), corrField = String(target.dataset && target.dataset.field || "");
      var corrKey = corrField + "-" + corrLineId;
      var corrValue = String(($("#gst-draftcorr-value-" + corrKey) || {}).value || "").trim();
      var corrReason = String(($("#gst-draftcorr-reason-" + corrKey) || {}).value || "").trim();
      if (!corrValue) { notice("Enter the corrected " + corrField + " value."); return; }
      if (!corrReason) { notice("Give a reason for the draft correction."); return; }
      if (!($("#gst-draftcorr-confirm-" + corrKey) || {}).checked) { notice("Tick the confirmation before saving the draft correction."); return; }
      if (busy) return;
      setBusy(true);
      try {
        await api("/api/gst/draft-corrections", {
          method: "POST",
          body: JSON.stringify({ bill_line_id: corrLineId, field: corrField, new_value: corrValue, reason: corrReason })
        });
        notice("Draft correction saved (posted bill unchanged; correction audited). Preview refreshed.", true);
        await runPreview(lastDraftBody || draftBody());
      } catch (error) { notice(error.message); }
      finally { setBusy(false); }
      return;
    }
    if (String(target.className || "").indexOf("gst-reclass-btn") < 0) return;
    var lineId = Number(target.dataset && target.dataset.lineId);
    var reason = String(($("#gst-reclass-reason-" + lineId) || {}).value || "").trim();
    if (!reason) { notice("Give a reason for the reclassification."); return; }
    if (!($("#gst-reclass-confirm-" + lineId) || {}).checked) { notice("Tick the confirmation before reclassifying."); return; }
    if (busy) return;
    setBusy(true);
    try {
      await api("/api/gst/reclassifications", {
        method: "POST",
        body: JSON.stringify({ bill_line_ids: [lineId], new_class: $("#gst-reclass-class-" + lineId).value, reason: reason, confirm: true })
      });
      notice("Line reclassified (recorded with actor, before/after and timestamp). Preview refreshed.", true);
      await runPreview(lastDraftBody || draftBody());
    } catch (error) { notice(error.message); }
    finally { setBusy(false); }
  }

  // ---------- B. Set-offs ----------
  function setoffRows(list) {
    $("#gst-so-count").textContent = list.length + (list.length === 1 ? " set-off" : " set-offs");
    if (!list.length) { $("#gst-so-rows").innerHTML = '<tr><td colspan="4" class="empty">No GST set-offs recorded yet.</td></tr>'; return; }
    $("#gst-so-rows").innerHTML = list.map(function (row) {
      var used = money(row.cgst_credit_used) + " / " + money(row.sgst_credit_used) + " / " + money(row.igst_credit_used);
      var payable = money(row.payable_cgst) + " / " + money(row.payable_sgst) + " / " + money(row.payable_igst);
      return "<tr><td><b>" + esc(row.period_end) + '</b><div class="sku">' + esc(row.journal_no) + (row.corrections ? " · corrected " + esc(row.corrections) + "×" : "") + "</div></td>" +
        "<td>" + esc(used) + "</td><td>" + esc(payable) + '</td><td><span class="badge">Posted</span></td></tr>';
    }).join("");
  }

  function sigOf(row) { return row.period_end + "|" + KEYS.map(function (k) { return row[k]; }).join(","); }

  function prefillCorrection(list) {
    latest = list.length ? list[0] : null;   // the server lists the newest period first
    var panel = $("#gst-co-panel");
    panel.hidden = !latest;
    if (!latest) { prefilledFor = null; return; }
    var signature = sigOf(latest);
    if (signature === prefilledFor) return;      // keep the user's edits across a reload that changed nothing
    prefilledFor = signature;
    $("#gst-co-period").textContent = latest.period_end;
    KEYS.forEach(function (k) { $("#gst-co-" + k).value = rupees(latest[k]); });
    $("#gst-co-reason").value = "";
  }

  async function loadSetoffs() {
    var mine = ++setoffSeq;
    try {
      var list = await api("/api/gst/setoffs");
      if (mine !== setoffSeq) return;   // stale: a newer load was started, so this must not touch the table or the correction form
      setoffRows(list);
      prefillCorrection(list);
    } catch (error) {
      if (mine !== setoffSeq) return;
      $("#gst-so-rows").innerHTML = '<tr><td colspan="4" class="empty error">' + esc(error.message) + "</td></tr>";
    }
  }

  // ---------- D. Payments ----------
  function paymentRows(list) {
    $("#gst-pay-count").textContent = list.length + (list.length === 1 ? " payment" : " payments");
    if (!list.length) { $("#gst-pay-rows").innerHTML = '<tr><td colspan="4" class="empty">No GST payments recorded yet.</td></tr>'; return; }
    $("#gst-pay-rows").innerHTML = list.map(function (row) {
      return "<tr><td><b>" + esc(row.payment_no) + '</b><div class="sku">' + esc(row.payment_date) + "</div></td><td>" + esc(String(row.mode || "").toUpperCase()) +
        (row.challan_reference ? '<div class="sku">' + esc(row.challan_reference) + "</div>" : "") + '</td><td><span class="badge">Posted</span></td><td class="amount">' + money(row.amount) + "</td></tr>";
    }).join("");
  }
  async function loadPayments() {
    var mine = ++paymentSeq;
    try {
      var list = await api("/api/gst/payments?limit=50");
      if (mine !== paymentSeq) return;   // stale
      paymentRows(list);
    } catch (error) {
      if (mine !== paymentSeq) return;
      $("#gst-pay-rows").innerHTML = '<tr><td colspan="4" class="empty error">' + esc(error.message) + "</td></tr>";
    }
  }

  // ---------- posting (one request at a time, one key per attempt) ----------
  function readFigures(data) {
    var figures = {};
    for (var i = 0; i < KEYS.length; i++) {
      var paise = window.AxomKartMoney.parse(data.get(KEYS[i]));
      if (paise == null || paise < 0 || paise > MAX_PAISE) return { error: LABEL[KEYS[i]] + ": enter an amount from ₹0 through ₹1,000,000,000.00." };
      figures[KEYS[i]] = paise;
    }
    return { figures: figures };
  }
  function figureLines(figures) {
    return KEYS.map(function (k) { return LABEL[k] + ": " + money(figures[k]); }).join("\n");
  }

  async function post(options) {
    // options: url, payload, confirmText, form, reload (fn), done (result -> message), lostWarning, preflight (async, returns a refusal text or null)
    if (busy) return;
    setBusy(true);
    var sent = false, meta = {};
    try {
      if (options.preflight) { var refusal = await options.preflight(); if (refusal) { notice(refusal); return; } }
      if (!window.confirm(options.confirmText)) return;
      var attempt = keyFor(options.url, options.payload);
      sent = true;
      var result = await api(options.url, { method: "POST", headers: { "Idempotency-Key": attempt.key }, body: attempt.signature }, meta);
      delete pending[attempt.url];
      if (options.form) options.form.reset();
      notice(meta.replayed ? "Already posted earlier, nothing new was posted. " + options.done(result) : options.done(result), true);
      await options.reload();
    } catch (error) {
      if (sent && error && error.noResponse) {
        // The attempt stays pending so an unchanged retry replays the same request; check the history before posting again.
        await options.reload();
        notice(options.lostWarning);
      } else notice(error.message);
    } finally { setBusy(false); }
  }

  function submitSetoff(event) {
    event.preventDefault();
    if (busy) return;
    var form = event.currentTarget, data = new FormData(form);
    var periodEnd = String(data.get("period_end") || "").trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(periodEnd)) { notice("Enter the period end date (a month end)."); return; }
    var read = readFigures(data);
    if (read.error) { notice(read.error); return; }
    var payload = Object.assign({ period_end: periodEnd }, read.figures);
    return post({
      url: "/api/gst/setoffs", payload: payload, form: form, reload: loadSetoffs,
      confirmText: "Post GST set-off for " + periodEnd + "?\n" + figureLines(read.figures) + "\nThe figures are posted as entered and cannot be edited, only corrected.",
      done: function (r) { return "Set-off for " + r.period_end + " posted."; },
      lostWarning: "Could not confirm. Check Set-offs before posting again."
    });
  }

  function submitCorrection(event) {
    event.preventDefault();
    if (busy) return;
    if (!latest) { notice("There is no set-off to correct."); return; }
    var form = event.currentTarget, data = new FormData(form);
    var read = readFigures(data);
    if (read.error) { notice(read.error); return; }
    var reason = String(data.get("reason") || "").trim();
    if (!reason || reason.length > 200) { notice("Enter a reason of 1 to 200 characters."); return; }
    var same = KEYS.every(function (k) { return read.figures[k] === latest[k]; });
    if (same) { notice("The figures are unchanged from the recorded set-off."); return; }
    var previous = {}; KEYS.forEach(function (k) { previous[k] = latest[k]; });
    var period = latest.period_end, baseline = sigOf(latest);
    return post({
      preflight: async function () {
        // Re-read the set-offs: if the latest one changed since the form was filled, the unedited fields are stale.
        var mine = ++setoffSeq;   // this read is a history read like any loader: an older answer must not overwrite it, and it must not overwrite a newer one
        var list = await api("/api/gst/setoffs");
        var newest = mine === setoffSeq;
        if (newest) setoffRows(list);
        if (!list.length || sigOf(list[0]) !== baseline) {
          if (newest) prefillCorrection(list);
          return "The latest set-off changed since this form was filled. The form has been refreshed; review it and post again.";
        }
        return null;
      },
      url: "/api/gst/setoffs/" + encodeURIComponent(period) + "/corrections", payload: Object.assign({}, read.figures, { reason: reason }), reload: loadSetoffs,
      confirmText: "Correct the set-off for " + period + "?\nPREVIOUS\n" + figureLines(previous) + "\nNEW\n" + figureLines(read.figures) + "\nReason: " + reason,
      done: function (r) { return "Correction " + r.correction_no + " for " + r.period_end + " posted."; },
      lostWarning: "Could not confirm. Check Set-offs before posting again."
    });
  }

  function submitPayment(event) {
    event.preventDefault();
    if (busy) return;
    var form = event.currentTarget, data = new FormData(form);
    var amount = window.AxomKartMoney.parse(data.get("amount")), mode = String(data.get("mode") || "");
    var challan = String(data.get("challan_reference") || "").trim();
    if (!amount || amount < 1 || amount > MAX_PAISE) { notice("Enter an amount from ₹0.01 through ₹1,000,000,000.00."); return; }
    if (MODES.indexOf(mode) < 0) { notice("Choose cash, UPI, card or bank."); return; }
    if (challan.length > 100) { notice("The challan reference can be at most 100 characters."); return; }
    var payload = { amount: amount, mode: mode };
    if (challan) payload.challan_reference = challan;
    return post({
      url: "/api/gst/payments", payload: payload, form: form, reload: loadPayments,
      confirmText: "Post GST payment of " + money(amount) + " by " + mode.toUpperCase() + (challan ? " (challan " + challan + ")" : "") +
        "?\nIt is dated today by the server and cannot be edited afterwards.",
      done: function (r) { return "GST payment " + r.payment_no + " posted · " + money(r.amount); },
      lostWarning: "Could not confirm. Check GST payments before posting again."
    });
  }

  function loadView() {
    if (loaded) { loadSetoffs(); loadPayments(); return; }
    loaded = true;
    var keyInput = $("#gst-wk-key");
    if (!keyInput.value) keyInput.value = currentPeriodKey("month");
    $("#gst-wk-type").addEventListener("change", function () { keyInput.value = currentPeriodKey($("#gst-wk-type").value); });
    $("#gst-wk-form").addEventListener("submit", loadWorkings);
    $("#gst-draft-form").addEventListener("submit", previewDraft);
    $("#gst-draft-download").addEventListener("click", downloadDraft);
    $("#gst-draft-result").addEventListener("click", onDraftResultClick);
    $("#gst-so-form").addEventListener("submit", submitSetoff);
    $("#gst-co-form").addEventListener("submit", submitCorrection);
    $("#gst-pay-form").addEventListener("submit", submitPayment);
    $("#gst-refresh").addEventListener("click", function () { loadSetoffs(); loadPayments(); });
    loadSetoffs();
    loadPayments();
  }

  window.loadGstView = loadView;
  window.axomAuthReady.then(function (user) {
    $("#gst-nav").hidden = !user || (user.role !== "owner" && user.role !== "manager");
  });
})();
