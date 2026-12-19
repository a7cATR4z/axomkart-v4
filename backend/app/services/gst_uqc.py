"""Pinned GST Unique Quantity Code (UQC) list for P1G2 slice S1.

OPERATIONAL ONLY. Nothing in this module makes any report or document ready to file.

Source: the e-way-bill master code list ("Unit"), https://docs.ewaybillgst.gov.in/apidocs/master-codes-list.html, a stored copy
read on 2026-12-07 whose publication date is unknown. It is NOT the GSTR-1 Table 12 dropdown, which needs a login and has not
been verified: whether each code is offered there is therefore recorded as "unknown" and must stay "unknown" until the owner's
practitioner (or a logged-in check of the live portal) confirms it. The accepted quantity precision is also not verified.

`MLS` appears only in an unverified search snippet about the e-invoice portal page and is deliberately NOT in this list.

`proposed_kind` ("measure" / "count") is a design proposal (design v2 section 5.3, question L12), not a legal classification.
It is data only in S1; the review flags that would use it belong to a later slice.
"""

LIST_VERSION = "ewaybill-master-codes-stored-copy-accessed-2026-12-07"
LIST_SOURCE_URL = "https://docs.ewaybillgst.gov.in/apidocs/master-codes-list.html"
GSTR1_DROPDOWN_VERIFIED = False
QUANTITY_PRECISION_VERIFIED = False
KIND_TAGS_ARE_PROPOSAL_ONLY = True

_MEASURE = frozenset("CBM CCM CMS GMS GYD KGS KLR KME LTR MLT MTR MTS QTL SQF SQM SQY TON UGS YDS".split())
_COUNT = frozenset("BAG BAL BDL BKL BOU BOX BTL BUN CAN CTN DOZ DRM GGK GRS NOS PAC PCS PRS ROL SET TBS TGM THD TUB UNT".split())

_RAW = (
    ("BAG", "BAGS"), ("BAL", "BALE"), ("BDL", "BUNDLES"), ("BKL", "BUCKLES"), ("BOU", "BILLION OF UNITS"), ("BOX", "BOX"),
    ("BTL", "BOTTLES"), ("BUN", "BUNCHES"), ("CAN", "CANS"), ("CBM", "CUBIC METERS"), ("CCM", "CUBIC CENTIMETERS"),
    ("CMS", "CENTI METERS"), ("CTN", "CARTONS"), ("DOZ", "DOZENS"), ("DRM", "DRUMS"), ("GGK", "GREAT GROSS"),
    ("GMS", "GRAMMES"), ("GRS", "GROSS"), ("GYD", "GROSS YARDS"), ("KGS", "KILOGRAMS"), ("KLR", "KILOLITRE"),
    ("KME", "KILOMETRE"), ("LTR", "LITRES"), ("MTR", "METERS"), ("MLT", "MILILITRE"), ("MTS", "METRIC TON"),
    ("NOS", "NUMBERS"), ("OTH", "OTHERS"), ("PAC", "PACKS"), ("PCS", "PIECES"), ("PRS", "PAIRS"), ("QTL", "QUINTAL"),
    ("ROL", "ROLLS"), ("SET", "SETS"), ("SQF", "SQUARE FEET"), ("SQM", "SQUARE METERS"), ("SQY", "SQUARE YARDS"),
    ("TBS", "TABLETS"), ("TGM", "TEN GROSS"), ("THD", "THOUSANDS"), ("TON", "TONNES"), ("TUB", "TUBES"),
    ("UGS", "US GALLONS"), ("UNT", "UNITS"), ("YDS", "YARDS"),
)


def _kind(code: str):
    return "measure" if code in _MEASURE else "count" if code in _COUNT else None


UQC_CODES = tuple(
    {"code": code, "description": description, "in_ewaybill_master": True, "in_gstr1_dropdown": "unknown",
     "proposed_kind": _kind(code)}
    for code, description in _RAW)
UQC_CODE_SET = frozenset(entry["code"] for entry in UQC_CODES)

NOTICE = ("Operational only. These UQC mappings are not ready to file: the current GSTR-1 UQC dropdown and the portal's quantity "
          "precision are not verified, and nothing here has been reviewed by a practitioner.")
