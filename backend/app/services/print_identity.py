"""Shop identity block for the operational receipts (P1G2 slice S3, owner decision B-O3).

One small object is built per print request and handed to the receipt renderer:
    {name, tagline, address, phone, return_text}
It is read live from the Company profile (so a reprint shows the current details, like the A5 tax invoice does) and holds only
what an operational receipt may print: shop name, tagline, address and phone. Tax registration and contact details beyond the
phone are never read here, so they cannot reach a receipt. return_text is always blank in S3: no setting, API or screen for
it exists yet, and no default wording is supplied. Missing details never block a receipt.
"""

DEFAULT_SHOP_NAME = "AxomKart"          # used only while the Company profile has no shop name
IDENTITY_SETTINGS = {"name": "shop_name", "tagline": "shop_tagline", "address": "shop_address", "phone": "shop_phone"}


def default_identity() -> dict:
    return {"name": DEFAULT_SHOP_NAME, "tagline": "", "address": "", "phone": "", "return_text": ""}


def load_print_identity(db) -> dict:
    keys = ", ".join(f"'{key}'" for key in IDENTITY_SETTINGS.values())
    stored = {row["key"]: ("" if row["value"] is None else str(row["value"]).strip())
              for row in db.all(f"SELECT key, value FROM settings WHERE key IN ({keys})")}
    identity = default_identity()
    for field, key in IDENTITY_SETTINGS.items():
        if stored.get(key):
            identity[field] = stored[key]
    return identity
