"""Figures for the A5 GST tax invoice (V4 GST invoice step 3).

Everything printed is a SAVED value (bill header, bill lines, payments) or a value read live from the company
profile and the customer record. Nothing here recalculates a sale amount; it only groups, sums, spells and labels.
This is the format-neutral part: a later A4 or 80 mm tax invoice would reuse it.
"""
from decimal import Decimal

from app.services.amount_words import rupees_in_words
from app.services.errors import ServiceError
from app.services.gst_document_titles import resolve_for_version
from app.services.gst_states import state_line
from app.services.place_of_supply import place_of_supply_check, shop_state_code
from app.services.receipt_render import _money

# D3: the title swap lives in these three names only (owner to verify the rule before launch).
BILL_OF_SUPPLY_WHEN_ALL_ZERO = True
TITLE_TAX_INVOICE = "TAX INVOICE"
TITLE_BILL_OF_SUPPLY = "BILL OF SUPPLY"
TITLE_MIXED = "INVOICE-CUM-BILL OF SUPPLY"      # Rule 46A permits it; app policy requires practitioner sign-off.
CLASS_WORDS = {"nil_rated": "Nil-rated", "exempt": "Exempt", "non_gst": "Non-GST"}

COPY_ORIGINAL = "ORIGINAL FOR RECIPIENT"
COPY_DUPLICATE = "DUPLICATE"

SHOP_KEYS = (
    "shop_name", "shop_trade_name", "shop_tagline", "shop_address", "shop_gstin", "shop_phone", "shop_email", "shop_fssai",
    "shop_bank_name", "shop_account_name", "shop_account_number", "shop_ifsc", "shop_bank_branch",
)
MODE_LABELS = {"cash": "Cash", "upi": "UPI", "card": "Card", "other": "Other"}
PAYMENT_REF_FALLBACK = "Reference not recorded."
WALK_IN = "Walk-in customer"


def plain_money(paise) -> str:
    """Bare figure with Indian grouping and no rupee sign, for table cells."""
    return _money(paise).replace("₹", "")


def half_rate_text(gst_rate_bp: int) -> str:
    """CGST or SGST rate: half of the GST rate. 500 -> 2.5%, 1200 -> 6%, 125 -> 0.625%."""
    percent = (Decimal(int(gst_rate_bp)) / Decimal(200)).normalize()
    return f"{percent:f}%"


def clean_hsn(value) -> str:
    return str(value or "").strip() or "-"


def hsn_groups(lines) -> list[dict]:
    """HSN-wise summary: one row per (HSN, GST rate), no group limit. Totals equal the sum of the lines."""
    groups: dict[tuple[str, int], dict] = {}
    for line in lines:
        key = (clean_hsn(line.get("hsn")), int(line["gst_rate_bp"]))
        group = groups.setdefault(key, {"hsn": key[0], "rate_bp": key[1], "taxable": 0, "cgst": 0, "sgst": 0})
        group["taxable"] += int(line["taxable"])
        group["cgst"] += int(line["cgst"])
        group["sgst"] += int(line["sgst"])
        if int(line.get("igst") or 0):
            group["igst"] = group.get("igst", 0) + int(line["igst"])
    rows = sorted(groups.values(), key=lambda g: (g["hsn"], g["rate_bp"]))
    for row in rows:
        row["total_tax"] = row["cgst"] + row["sgst"] + row.get("igst", 0)
    return rows


def _unit_key(line) -> str:
    return str(line.get("unit") or "").strip().lower()


def total_quantity_milli(lines) -> int | None:
    """Sum of quantities, only when every line has the same (non-blank) unit; otherwise None."""
    units = {_unit_key(line) for line in lines}
    if len(units) != 1 or "" in units:
        return None
    return sum(int(line["qty_milli"]) for line in lines)


def item_count(lines) -> int:
    """Distinct items: a batch-split item (several saved lines) counts once."""
    return len({line.get("item_id") if line.get("item_id") is not None else ("line", line.get("id")) for line in lines})


def invoice_title(lines) -> str:
    if BILL_OF_SUPPLY_WHEN_ALL_ZERO and lines and all(int(line["gst_rate_bp"]) == 0 for line in lines):
        return TITLE_BILL_OF_SUPPLY
    return TITLE_TAX_INVOICE


def _snapshot_title(gst: dict, lines) -> str:
    """Historical snapshot (rules_version 1) title: kept unchanged for bills already saved under it."""
    zero = [int(line["gst_rate_bp"]) == 0 for line in lines]
    if all(zero):
        return TITLE_BILL_OF_SUPPLY
    if any(zero) and gst["recipient_type"] == "unregistered":
        return TITLE_MIXED
    return TITLE_TAX_INVOICE


def normalise_gstin(value) -> str:
    """Same normalisation as place_of_supply_check: all whitespace removed, upper-cased."""
    return "".join(str(value or "").split()).upper()


def missing_shop_details(shop: dict) -> list[str]:
    names = (("shop_name", "name"), ("shop_address", "address"), ("shop_gstin", "GSTIN"))
    return [label for key, label in names if not str(shop.get(key) or "").strip()]


SELLER_SNAPSHOT_FIELDS = (("shop_name", "shop name"), ("shop_address", "shop address"), ("shop_gstin", "GSTIN"))


def missing_seller_snapshot(gst: dict) -> list[str]:
    return [label for key, label in SELLER_SNAPSHOT_FIELDS if not str(gst.get(key) or "").strip()]


def seller_snapshot_error(missing: list[str], document: str = "invoice") -> ServiceError:
    what = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
    verb = "is" if len(missing) == 1 else "are"
    return ServiceError(409, f"This {document} cannot be printed: the saved seller snapshot is incomplete "
                            f"(the shop {what} {verb} missing). The saved snapshot is not edited.")


def _split_date_time(bill_at) -> tuple[str, str]:
    text = str(bill_at or "")
    day, _, clock = text.partition(" ")
    parts = day.split("-")
    if len(parts) == 3 and len(parts[0]) == 4:
        return f"{parts[2]}-{parts[1]}-{parts[0]}", clock[:5]
    return text, ""


def _payment_lines(bill) -> tuple[str | None, str | None]:
    paid = []
    for p in bill["payments"]:
        if p["mode"] == "credit":
            continue
        label = f"{MODE_LABELS.get(p['mode'], str(p['mode']).capitalize())} {plain_money(p['amount'])}"
        if p["mode"] == "other":
            ref = str(p.get("ref") or "").strip()
            paid.append(f"{label} (Ref {ref})" if ref else f"{label} ({PAYMENT_REF_FALLBACK})")
        else:
            paid.append(label)
    credit = int(bill.get("credit_due") or 0)
    return ("Paid: " + ", ".join(paid) if paid else None,
            f"On credit: {plain_money(credit)}" if credit > 0 else None)


def _savings_text(bill, discount_total: int) -> str | None:
    if discount_total <= 0:
        return None
    if bill["tax_mode"] == "exclusive":
        return f"Discount {_money(discount_total)} before GST (already included above)"
    return f"You saved {_money(discount_total)} (discount already included above)"


def load_shop(db) -> dict:
    keys = ", ".join(f"'{key}'" for key in SHOP_KEYS)
    rows = db.all(f"SELECT key, value FROM settings WHERE key IN ({keys})")
    shop = {row["key"]: ("" if row["value"] is None else str(row["value"])) for row in rows}
    shop["state_code"] = shop_state_code(db)
    return shop


def build_invoice(db, bill: dict, copy: str) -> dict:
    """Read-only. Raises ServiceError(409) for a bill or a shop profile that cannot be invoiced."""
    if bill.get("voided"):
        raise ServiceError(409, "A voided sale cannot be printed")
    if bill["status"] != "posted":
        raise ServiceError(409, "Only a posted sale can be printed")
    shop = load_shop(db)
    lines = bill["lines"]
    gst = bill.get("gst")          # sale-time snapshot; None for a legacy bill
    if gst is not None:
        missing = missing_seller_snapshot(gst)
        if missing:
            raise seller_snapshot_error(missing)
    else:
        missing = missing_shop_details(shop)
        if missing:
            what = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
            verb = "is" if len(missing) == 1 else "are"
            raise ServiceError(409, f"This invoice cannot be printed yet: the shop {what} {verb} not set. "
                                    "Ask the owner to enter them under Company profile.")
    if gst is None and (int(bill.get("igst") or 0) > 0 or any(int(line.get("igst") or 0) > 0 for line in lines)):
        raise ServiceError(409, "This sale has IGST saved, which the A5 tax invoice cannot show. Use the receipt.")
    # Slice 06A/06B: version 1 keeps the historical rate-based title and is never gated. Version 2 uses the
    # classified resolver; any unknown future version is refused instead of being rendered with a newer policy.
    gst_title = None
    if gst is not None:
        rules_version = gst.get("rules_version")
        historical = isinstance(rules_version, int) and not isinstance(rules_version, bool) and rules_version == 1
        if not historical:
            outcome = resolve_for_version(lines, gst.get("recipient_type"), rules_version)
            if not outcome.ok:
                raise ServiceError(409, f"This GST invoice cannot be printed: {outcome.reason}")
            gst_title = outcome.title

    customer = None
    if bill["customer_id"] is not None:
        customer = db.one("SELECT name, address, gstin FROM customers WHERE id = :id", {"id": bill["customer_id"]})
    buyer_gstin = normalise_gstin(customer["gstin"]) if customer else ""
    check = place_of_supply_check(buyer_gstin, shop["state_code"])
    buyer = {
        "name": (customer["name"] if customer else None) or WALK_IN,
        "address": str(customer["address"] or "").strip() if customer else "",
        "gstin": buyer_gstin,
        "state": state_line(check["buyer_state"]) if check["buyer_state"] else "",
    }
    gstin = normalise_gstin(shop["shop_gstin"])
    title = invoice_title(lines)
    pos_state = shop["state_code"]
    delivery = None
    walk_in = customer is None
    if gst is not None:          # everything about the parties and the tax comes from the snapshot, never current masters
        gstin, pos_state = gst["shop_gstin"], gst["pos_state_code"]
        shop["shop_name"] = str(gst["shop_name"]).strip()
        shop["shop_address"] = str(gst["shop_address"]).strip()
        shop["shop_trade_name"] = str(gst.get("shop_trade_name") or "").strip()
        shop["state_code"] = gst["shop_state_code"]
        state_code = gst["recipient_state_code"] or (None if gst["delivery_address"] else gst["pos_state_code"])
        buyer = {
            "name": gst["recipient_name"] or WALK_IN, "address": gst["recipient_address"] or "",
            "gstin": gst["recipient_gstin"] or "",
            "state": state_line(state_code) if gst["recipient_state_code"] or (state_code and gst["recipient_name"]) else "",
        }
        if gst["delivery_address"]:
            delivery = {"address": gst["delivery_address"], "state": state_line(gst["delivery_state_code"])}
        walk_in = not gst["recipient_name"]
        title = gst_title if gst_title is not None else _snapshot_title(gst, lines)
        lines = [{**line, "product": f"{line['product']} ({CLASS_WORDS[line['tax_class']]})"}
                 if line.get("tax_class") in CLASS_WORDS else line for line in lines]
    day, clock = _split_date_time(bill["bill_at"])
    discount_total = sum(int(line.get("discount") or 0) for line in lines)
    paid_text, credit_text = _payment_lines(bill)
    qty_total = total_quantity_milli(lines)
    data = {
        "title": title,
        "copy_label": COPY_ORIGINAL if copy == "original" else COPY_DUPLICATE,
        "is_duplicate": copy != "original",
        "shop": {
            "name": shop["shop_name"].strip(), "trade_name": shop.get("shop_trade_name", "").strip(),
            "tagline": shop.get("shop_tagline", "").strip(),
            "address": shop["shop_address"].strip(), "gstin": gstin,
            "state": state_line(shop["state_code"]),
            "pan": gstin[2:12] if len(gstin) >= 12 else "",
            "phone": shop.get("shop_phone", "").strip(), "email": shop.get("shop_email", "").strip(),
            "fssai": shop.get("shop_fssai", "").strip(),
            "bank_name": shop.get("shop_bank_name", "").strip(),
            "account_name": shop.get("shop_account_name", "").strip(),
            "account_number": shop.get("shop_account_number", "").strip(),
            "ifsc": shop.get("shop_ifsc", "").strip(),
            "bank_branch": shop.get("shop_bank_branch", "").strip(),
        },
        "invoice_no": bill["invoice_no"], "date": day, "time": clock,
        "place_of_supply": state_line(pos_state),
        "buyer": buyer, "walk_in": walk_in,
        "tax_mode": bill["tax_mode"],
        "lines": lines,
        "totals": {key: int(bill[key]) for key in ("taxable", "cgst", "sgst", "round_off", "net_total")},
        "savings_text": _savings_text(bill, discount_total),
        "words": rupees_in_words(int(bill["net_total"])),
        "paid_text": paid_text, "credit_text": credit_text,
        "total_items": item_count(lines),
        "total_qty": qty_total,
        "total_qty_unit": str(lines[0].get("unit") or "").strip() if qty_total is not None else "",
        "hsn_groups": hsn_groups(lines),
        "missing_hsn": sum(1 for line in lines if clean_hsn(line.get("hsn")) == "-"),
    }
    if gst is not None:
        data["delivery"] = delivery
        data["interstate"] = gst["supply_type"] == "inter"
        if data["interstate"]:
            data["totals"]["igst"] = int(bill["igst"])
    return data
