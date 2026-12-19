"""Out-of-state buyer GSTIN check for sales (V4 GST invoice step 2).

Owner rule (2026-11-27): a bill whose customer GSTIN is from another state, or cannot be read, needs owner/manager
approval and a log row. Tax is not changed: V4 bills CGST + SGST only and never calculates IGST by itself.
Only the two-digit state prefix matters here, so any 15-character id made of digits and capital letters is read by its
prefix (looser than the shop GSTIN check on the Company screen on purpose: a valid but unusual id must not be called
unreadable). The check digit is not tested.
"""
import re

DEFAULT_SHOP_STATE = "18"
_READABLE = re.compile(r"[0-9]{2}[0-9A-Z]{13}")


def shop_state_code(db) -> str:
    """The shop's GST state code from settings; missing or malformed values fall back to 18 (the Company screen default)."""
    row = db.one("SELECT value FROM settings WHERE key = 'shop_gst_state_code'")
    value = str(row["value"]) if row and row["value"] is not None else ""
    return value if re.fullmatch(r"[0-9]{2}", value) else DEFAULT_SHOP_STATE


def place_of_supply_check(customer_gstin, shop_state: str) -> dict:
    gstin = "".join(str(customer_gstin or "").split()).upper()
    result = {"status": "ok", "reason": "no_gstin", "buyer_state": None, "shop_state": shop_state, "message": ""}
    if not gstin:
        return result
    if not _READABLE.fullmatch(gstin):
        result.update(status="needs_approval", reason="gstin_unreadable",
                      message="The customer GSTIN cannot be read. Correct it on the customer record, or a manager "
                              "or owner must approve this bill.")
        return result
    buyer = gstin[:2]
    result["buyer_state"] = buyer
    if buyer == shop_state:
        result["reason"] = "same_state"
        return result
    result.update(status="needs_approval", reason="out_of_state",
                  message=f"Buyer GSTIN is from state {buyer}, not the shop's state {shop_state}. V4 bills CGST and "
                          f"SGST only; a manager or owner must approve.")
    return result
