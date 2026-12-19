"""Sale line and bill maths (spec 3b rules 1-5). Integer paise, basis points and milli-units; no floats.

Rounding is always half-up through money.div_half_up. Intra-state sales carry CGST + SGST; inter-state sales carry IGST.
"""
from app.services.money import div_half_up


def sale_line_amounts(qty_milli: int, unit_price: int, discount_bp: int, gst_rate_bp: int, tax_mode: str,
                      interstate: bool = False) -> dict:
    """One sale line.

    gross    = qty x price, half-up to the paisa (rule 1)
    line     = gross x (1 - discount %), half-up; discount = gross - line (rule 2)
    inclusive: CGST = SGST = line x rate / (100 + rate) / 2, each half-up; taxable = line - CGST - SGST (rule 3)
    exclusive: taxable = line; CGST = SGST = taxable x rate / 200, each half-up; total = taxable + CGST + SGST (rule 4)
    interstate: one IGST amount at the full rate, rounded half-up once (it can differ from two halves by a paisa)
    """
    gross = div_half_up(qty_milli * unit_price, 1000)
    line = div_half_up(gross * (10000 - discount_bp), 10000)
    if interstate:
        igst = div_half_up(line * gst_rate_bp, 10000 + gst_rate_bp if tax_mode == "inclusive" else 10000)
        taxable = line - igst if tax_mode == "inclusive" else line
        return {"gross": gross, "discount": gross - line, "taxable": taxable, "cgst": 0, "sgst": 0, "igst": igst,
                "line_total": taxable + igst}
    if tax_mode == "inclusive":
        cgst = div_half_up(line * gst_rate_bp, 2 * (10000 + gst_rate_bp))
        taxable = line - 2 * cgst
    else:
        taxable = line
        cgst = div_half_up(taxable * gst_rate_bp, 20000)
    return {"gross": gross, "discount": gross - line, "taxable": taxable, "cgst": cgst, "sgst": cgst, "igst": 0,
            "line_total": taxable + 2 * cgst}


def bill_round_off(sum_of_lines: int, round_to_rupee: bool) -> int:
    """Round-off to the nearest rupee, .50 up (rule 5). May be negative. Never changes line tax."""
    if not round_to_rupee:
        return 0
    return div_half_up(sum_of_lines, 100) * 100 - sum_of_lines


def return_line_amounts(sold_qty: int, line: dict, prior: dict, qty: int) -> dict:
    """Amounts for returning `qty` of a sold line (spec 3b rule 7, spec 5 rule 1; A1 cumulative per-head shares).

    Taxable value, CGST, SGST, IGST and cost each follow the cumulative share of the saved line: the amount owed after this
    return is the original x (qty returned so far + qty) / sold qty rounded half-up, and this return takes that amount less
    what earlier returns already took. So every share is zero or more, the shares of any set of returns add up to the line
    exactly, and the piece that brings the line fully back takes exactly what is left.
    The refund is taxable + CGST + SGST, so it can differ by a few paise from one proportional rounding of the line total.
    `prior` holds what earlier returns of this line already took (qty, taxable, cgst, sgst, igst, cogs).
    """
    returned = prior["qty"] + qty
    taxable, cgst, sgst, igst, cogs = (div_half_up(line.get(h, 0) * returned, sold_qty) - prior.get(h, 0)
                                       for h in ("taxable", "cgst", "sgst", "igst", "cogs"))
    return {"taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": igst, "refund": taxable + cgst + sgst + igst, "cogs": cogs}
