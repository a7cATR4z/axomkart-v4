"""Domestic GST rules for a sale (GST Design Rev 3): when they apply, place of supply, recipient details and numbering.

The rules apply only from the write-once cutover (setting gst_cutover_at). Before it, billing behaves as before. Only the
server decides intra or inter-state: the client sends addresses and states, never tax heads. There is no field for export,
SEZ, reverse charge or bill-to/ship-to, so those stay blocked. An SEZ buyer cannot be told apart by GSTIN: that is an
operating rule for the shop, not something this module can check.
"""
import re

from app.services.errors import ServiceError
from app.services.gst_states import STATES, state_name
from app.services.ledger import now_ist
from app.services.place_of_supply import shop_state_code

RULES_VERSION = 1
CUTOVER_KEY = "gst_cutover_at"
SUPPLY_CATEGORY_REGULAR_DOMESTIC = "regular_domestic"
FULL_DETAILS_FROM_PAISE = 5_000_000          # conservative app buyer-details threshold (Rs 50,000)
NOT_SELECTABLE = ("25", "28", "97", "99")     # retired or special codes; verify the list against the portal
SELECTABLE_STATES = tuple((code, name) for code, name in STATES if code not in NOT_SELECTABLE)
_SELECTABLE = {code for code, _ in SELECTABLE_STATES}
_GSTIN = re.compile(r"[0-9]{2}[A-Z0-9]{13}")
_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def active(db, at: str | None = None) -> bool:
    row = db.one("SELECT value FROM settings WHERE key = :k", {"k": CUTOVER_KEY})
    return row is not None and (at or now_ist()) >= str(row["value"])


def normalise_gstin(value) -> str:
    return "".join(str(value or "").split()).upper()


def gstin_check_digit(first14: str) -> str:
    total = 0
    for index, char in enumerate(first14):
        product = _CHARS.index(char) * (1 + index % 2)
        total += product // 36 + product % 36
    return _CHARS[(36 - total % 36) % 36]


def valid_gstin(gstin: str) -> bool:
    return bool(_GSTIN.fullmatch(gstin)) and state_name(gstin[:2]) is not None and gstin_check_digit(gstin[:14]) == gstin[14]


def clean_state(value, label: str) -> str | None:
    code = str(value or "").strip()
    if not code:
        return None
    if code not in _SELECTABLE:
        raise ServiceError(400, f"Choose a valid {label} state")
    return code


def _text(value) -> str | None:
    return str(value or "").strip() or None


def shop_identity(db) -> tuple[str, str]:
    state = shop_state_code(db)
    row = db.one("SELECT value FROM settings WHERE key = 'shop_gstin'")
    gstin = normalise_gstin(row["value"] if row else "")
    if not valid_gstin(gstin) or gstin[:2] != state:
        raise ServiceError(409, "Set a valid shop GSTIN, matching the shop state, under Company profile before billing")
    return gstin, state


def seller_snapshot(db) -> dict:
    """Legal seller name and address are required; the trade/display name is optional."""
    rows = db.all("SELECT key, value FROM settings WHERE key IN ('shop_name', 'shop_trade_name', 'shop_address')")
    values = {row["key"]: ("" if row["value"] is None else str(row["value"]).strip()) for row in rows}
    missing = []
    if not values.get("shop_name"):
        missing.append("legal shop name")
    if not values.get("shop_address"):
        missing.append("shop address")
    if missing:
        raise ServiceError(409, "Set the " + " and ".join(missing) + " under Company profile before billing")
    return {"shop_name": values["shop_name"], "shop_trade_name": values.get("shop_trade_name") or None,
            "shop_address": values["shop_address"]}


def resolve(db, supply: dict | None, customer: dict | None) -> dict:
    """The sale-time GST snapshot, without bill_id. Refuses; never asks for an approval to override tax determination."""
    supply = supply or {}
    category = supply.get("supply_category")
    if category not in (None, SUPPLY_CATEGORY_REGULAR_DOMESTIC):
        raise ServiceError(400, "Only regular domestic supplies can be billed; special supplies are not supported")
    shop_gstin, shop_state = shop_identity(db)
    seller = seller_snapshot(db)
    route = supply.get("route") or "pickup"
    name, address = _text(supply.get("recipient_name")), _text(supply.get("recipient_address"))
    bill_state = clean_state(supply.get("recipient_state_code"), "billing address")
    delivery = _text(supply.get("delivery_address"))
    delivery_state = clean_state(supply.get("delivery_state_code"), "delivery")
    if bool(delivery) != bool(delivery_state):
        raise ServiceError(400, "Enter both the delivery address and its state")
    if route == "delivery" and not delivery:
        raise ServiceError(400, "A delivery needs the delivery address and state")
    gstin = normalise_gstin(customer["gstin"]) if customer else ""
    if gstin:
        if not valid_gstin(gstin):
            raise ServiceError(400, "The customer GSTIN is not valid. Correct it on the customer record.")
        if name or address or bill_state:
            raise ServiceError(400, "A GSTIN customer is billed with the name and address on the customer record")
        name, address, bill_state = _text(customer["name"]), _text(customer["address"]), gstin[:2]
        if not address:
            raise ServiceError(400, "Add the buyer's address to the customer record: a GSTIN buyer needs one")
        if route == "pickup":
            if delivery:
                raise ServiceError(400, "Choose Delivery to record a delivery address for a GSTIN buyer")
            if gstin[:2] != shop_state:
                raise ServiceError(400, "A buyer with another state's GSTIN collecting at the shop cannot be billed yet")
            pos = shop_state
        else:
            if delivery_state != gstin[:2]:
                raise ServiceError(400, f"The buyer's GSTIN is from {state_name(gstin[:2])} but the delivery state is "
                                        f"{state_name(delivery_state)}. This sale cannot be billed.")
            pos = delivery_state
    else:
        name = name or (_text(customer["name"]) if customer else None)
        # IGST Act s.10(1)(ca), Explanation: recording the State name counts as recording the address.
        if address and not bill_state:
            raise ServiceError(400, "Choose the state of the billing address")
        if route == "delivery" and not name:
            raise ServiceError(400, "A delivery needs the buyer's name")
        pos = delivery_state or bill_state or shop_state     # the delivery address wins where the two differ
    return {"rules_version": RULES_VERSION, "supply_route": route,
            "supply_type": "intra" if pos == shop_state else "inter", "pos_state_code": pos,
            "shop_state_code": shop_state, "shop_gstin": shop_gstin,
            **seller, "supply_category": SUPPLY_CATEGORY_REGULAR_DOMESTIC,
            "recipient_type": "registered" if gstin else "unregistered", "recipient_name": name,
            "recipient_address": address, "recipient_gstin": gstin or None, "recipient_state_code": bill_state,
            "delivery_address": delivery, "delivery_state_code": delivery_state}


def buyer_details_thresholds(lines: list[dict]) -> dict[str, int]:
    """Return the statutory taxable value and the conservative capture basis, in paise.

    The statutory Rule 46(e) value includes positive-rate taxable lines after discounts. The app's
    capture basis additionally includes unresolved 0% lines as a safety buffer. Confirmed nil-rated,
    exempt and non-GST lines contribute to neither amount.
    """
    rule46_taxable = 0
    unresolved_zero = 0
    for line in lines:
        rate = int(line["gst_rate_bp"])
        amount = int(line["taxable"])
        if rate > 0:
            rule46_taxable += amount
        elif line["item"].get("tax_class") is None:
            unresolved_zero += amount
    return {"rule46_taxable_paise": rule46_taxable,
            "unresolved_zero_paise": unresolved_zero,
            "app_capture_paise": rule46_taxable + unresolved_zero}


def check_full_details(snapshot: dict, app_capture_paise: int) -> None:
    """Require the app's full details at its conservative threshold, separate from Rule 46(e)'s statutory basis."""
    if snapshot["recipient_type"] != "unregistered" or app_capture_paise < FULL_DETAILS_FROM_PAISE:
        return
    needed = (("recipient_name", "name"), ("recipient_address", "billing address"),
              ("recipient_state_code", "billing state"), ("delivery_address", "delivery address"),
              ("delivery_state_code", "delivery state"))
    missing = [label for key, label in needed if not snapshot[key]]
    if missing:
        raise ServiceError(400, "A sale at the app's Rs 50,000 buyer-details threshold to a buyer without a GSTIN needs the "
                                + ", ".join(missing))


def late_credit_note_warning(supply_day: str, today: str) -> str | None:
    """Section 34(2): credit notes are declared by 30 November after the financial year of supply (or the annual return,
    if filed earlier, which the app cannot know). A warning only; the buyer's ITC reversal is never assumed."""
    year = int(supply_day[:4]) if int(supply_day[5:7]) >= 4 else int(supply_day[:4]) - 1
    if today <= f"{year + 1}-11-30":
        return None
    return (f"Late credit note: the 30 November {year + 1} limit for this sale has passed. Ask your accountant before relying "
            "on it to reduce tax.")


def financial_year(day: str) -> str:
    """'2027-03-31' -> '26-27'. 1 April to 31 March, on the Indian-time date."""
    year, month = int(day[:4]), int(day[5:7])
    start = year if month >= 4 else year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


SERIAL_MAX_LENGTH = 16
SERIAL_MAX_NUMBER = 999999


def next_number(db, series: str, day: str) -> str:
    """'sale_invoice' -> V4/26-27/000001, 'credit_note' -> V4C/26-27/000001. Taken inside the document's own transaction,
    so a failed document rolls its number back. Rules 46(b) and 53(1A) limit the serial to 16 characters; overflow is
    refused before the sequence can advance."""
    fy = financial_year(day)
    prefix = {"sale_invoice": "V4", "credit_note": "V4C"}[series] + f"/{fy}/"
    key = {"t": f"{series}_20{fy}", "p": prefix}
    db.execute("INSERT OR IGNORE INTO document_sequences(document_type, prefix, next_number) VALUES (:t, :p, 1)", key)
    n = db.one("SELECT next_number AS n FROM document_sequences WHERE document_type = :t", key)["n"]
    number = f"{prefix}{n:06d}"
    if n > SERIAL_MAX_NUMBER or len(number) > SERIAL_MAX_LENGTH:
        raise ServiceError(409, f"This year's {series.replace('_', ' ')} series is full at {SERIAL_MAX_LENGTH} characters")
    db.execute("UPDATE document_sequences SET next_number = next_number + 1 WHERE document_type = :t", key)
    return number
