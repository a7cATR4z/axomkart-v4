/* Shared paise parser. Accept plain decimals or correctly grouped Indian-number input. */
(function (window) {
  "use strict";
  function parse(value) {
    const raw = String(value == null ? "" : value).trim().replace(/[₹\s]/g, "");
    const plain = /^\d+(?:\.\d{0,2})?$/.test(raw);
    const indianGrouped = /^\d{1,2}(?:,\d{2})*,\d{3}(?:\.\d{0,2})?$/.test(raw);
    if (!plain && !indianGrouped) return null;
    const normalized = raw.replace(/,/g, "");
    const parts = normalized.split(".");
    const paise = Number(parts[0]) * 100 + Number(((parts[1] || "") + "00").slice(0, 2));
    return Number.isSafeInteger(paise) ? paise : null;
  }
  window.AxomKartMoney = Object.freeze({ parse });
})(window);
