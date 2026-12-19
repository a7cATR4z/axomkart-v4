"""Deterministic GST document titles for saved sale snapshots (Slice 06A).

Pure and read-only. The title is chosen only from the saved ``bill_lines.tax_class`` values and the
saved ``bill_gst.recipient_type``. The GST rate is never read: a missing, zero or positive rate never
infers or changes a classification.

New policy (``bill_gst.rules_version == TITLE_RULES_VERSION``):

    taxable only                                        -> TAX INVOICE
    exempt and/or nil_rated only                        -> BILL OF SUPPLY
    unregistered buyer, taxable + exempt/nil_rated      -> INVOICE-CUM-BILL OF SUPPLY
    registered buyer, taxable + exempt/nil_rated        -> unresolved
    any non_gst line                                    -> unresolved
    any NULL/blank/unknown tax_class                    -> unresolved
    empty basket                                        -> invalid_basket

Legal notes (verified against official CBIC text in docs/GST_SLICE_06A_DOCUMENT_TITLES.md):

- Rule 49: a bill of supply is issued for an exempt supply under section 31(3)(c).
- Rule 46A: "where a registered person is supplying taxable as well as exempted goods or services or
  both to an unregistered person, a single 'invoice-cum-bill of supply' may be issued for all such
  supplies." It is optional and is stated only for an unregistered recipient.
- Interpretation to confirm: Rule 46A says "exempted", while the CGST Act section 2(47) defines
  "exempt supply" to include supplies attracting nil rate of tax. Treating nil_rated alongside
  exempt for the taxable+exempt/nil-rated case is therefore an interpretation, not settled text.
- Any non_gst line stays unresolved: Rule 46A does not name non-GST supplies and no single GST
  document title for a non-GST or mixed non-GST basket has been approved by the owner.
"""
from dataclasses import dataclass

TITLE_TAX_INVOICE = "TAX INVOICE"
TITLE_BILL_OF_SUPPLY = "BILL OF SUPPLY"
TITLE_INVOICE_CUM_BILL = "INVOICE-CUM-BILL OF SUPPLY"

#: Snapshot rules_version that uses the classified-title resolver instead of the historical rate-based
#: title logic. Checkout currently writes gst_supply.RULES_VERSION = 1; activating this policy for new
#: sales needs the owner's approval before that checkout version is written.
TITLE_RULES_VERSION = 2

TAXABLE = "taxable"
NIL_RATED = "nil_rated"
EXEMPT = "exempt"
NON_GST = "non_gst"
KNOWN_CLASSES = frozenset((TAXABLE, NIL_RATED, EXEMPT, NON_GST))
ZERO_RATED_CLASSES = frozenset((NIL_RATED, EXEMPT))
RECIPIENT_TYPES = ("registered", "unregistered")

STATUS_RESOLVED = "resolved"
STATUS_UNRESOLVED = "unresolved"
STATUS_INVALID_BASKET = "invalid_basket"


@dataclass(frozen=True)
class TitleResult:
    """Outcome of :func:`resolve_title`. ``title`` is set only when ``ok`` is true."""

    status: str
    title: str | None
    code: str | None
    reason: str | None

    @property
    def ok(self) -> bool:
        return self.status == STATUS_RESOLVED


def _resolved(title: str) -> TitleResult:
    return TitleResult(STATUS_RESOLVED, title, None, None)


def _unresolved(code: str, reason: str) -> TitleResult:
    return TitleResult(STATUS_UNRESOLVED, None, code, reason)


def _invalid_basket(reason: str) -> TitleResult:
    return TitleResult(STATUS_INVALID_BASKET, None, "empty_basket", reason)


def resolve_for_version(lines, recipient_type, rules_version) -> TitleResult:
    """Resolve with the exact title policy saved on the snapshot.

    Version 1 is the historical rate-based path and is handled by ``invoice_data._snapshot_title``.
    Only the exact supported version is routed here: a future or malformed version is refused rather
    than silently rendered with a newer policy.
    """
    known = isinstance(rules_version, int) and not isinstance(rules_version, bool)
    if known and rules_version == TITLE_RULES_VERSION:
        return resolve_title(lines, recipient_type)
    return _unresolved(
        "unsupported_rules_version",
        f"The saved GST title rules version ({rules_version!r}) is not supported by this application. "
        "Printing is refused rather than applying a different title policy.",
    )


def resolve_title(lines, recipient_type) -> TitleResult:
    """Resolve the final GST document title from saved classifications and saved recipient type.

    ``lines`` is the saved bill-line list (each line's ``tax_class`` is read). ``recipient_type`` is
    the saved ``bill_gst.recipient_type``. The rate and all customer-master data are ignored.
    """
    basket = list(lines or [])
    if not basket:
        return _invalid_basket("No bill lines were saved, so no GST document title can be chosen.")
    if recipient_type not in RECIPIENT_TYPES:
        return _unresolved(
            "invalid_recipient_type",
            f"The saved recipient type ({recipient_type!r}) is not registered or unregistered, so no GST "
            "document title can be chosen.",
        )

    classes = set()
    for number, line in enumerate(basket, start=1):
        tax_class = line.get("tax_class") if isinstance(line, dict) else None
        if tax_class is None or (isinstance(tax_class, str) and not tax_class.strip()):
            return _unresolved(
                "missing_tax_class",
                f"Line {number} has no saved tax classification. The document title is never inferred from the "
                "GST rate.",
            )
        if not isinstance(tax_class, str) or tax_class not in KNOWN_CLASSES:
            return _unresolved(
                "unknown_tax_class",
                f"Line {number} has an unsupported saved tax classification ({tax_class!r}).",
            )
        classes.add(tax_class)

    if NON_GST in classes:
        return _unresolved(
            "non_gst_line",
            "The saved basket includes a non-GST line. No final GST document title is approved for a basket "
            "containing non-GST goods or services.",
        )

    has_taxable = TAXABLE in classes
    zero_rated = classes & ZERO_RATED_CLASSES
    if not zero_rated:
        # Every line is classified taxable (the only remaining known class).
        return _resolved(TITLE_TAX_INVOICE)
    if not has_taxable:
        return _resolved(TITLE_BILL_OF_SUPPLY)
    if recipient_type == "unregistered":
        return _resolved(TITLE_INVOICE_CUM_BILL)
    return _unresolved(
        "registered_mixed_basket",
        "The saved basket mixes taxable with exempt or nil-rated lines for a registered recipient. Rule 46A's "
        "single invoice-cum-bill of supply is only for an unregistered recipient, and no single title is "
        "approved for this basket. Splitting it manually into separate documents is an unapproved operational "
        "option that would have to be agreed before the sale.",
    )
