"""Sale line and bill maths (spec 3b rules 1-5). Integer paise, basis points and milli-units; no floats.

Rounding is always half-up through money.div_half_up. Module 5 handles intra-state (CGST + SGST) sales only.
"""
from app.services.money import div_half_up


def sale_line_amounts(qty_milli: int, unit_price: int, discount_bp: int, gst_rate_bp: int, tax_mode: str) -> dict:
    """One sale line.

    gross    = qty x price, half-up to the paisa (rule 1)
    line     = gross x (1 - discount %), half-up; discount = gross - line (rule 2)
    inclusive: CGST = SGST = line x rate / (100 + rate) / 2, each half-up; taxable = line - CGST - SGST (rule 3)
    exclusive: taxable = line; CGST = SGST = taxable x rate / 200, each half-up; total = taxable + CGST + SGST (rule 4)
    """
    gross = div_half_up(qty_milli * unit_price, 1000)
    line = div_half_up(gross * (10000 - discount_bp), 10000)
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
    """Amounts for returning `qty` of a sold line (spec 3b rule 7, spec 5 rule 1).

    Partial return: refund, CGST and SGST are the original line amounts x qty / sold qty, each rounded half-up;
    taxable = refund - CGST - SGST; cost is the same share of the saved cost.
    The piece that brings the line fully back takes whatever is left, so all returns add up to the line exactly.
    `prior` holds what earlier returns of this line already took (qty, taxable, cgst, sgst, cogs).
    """
    if prior["qty"] + qty == sold_qty:
        taxable = line["taxable"] - prior["taxable"]
        cgst = line["cgst"] - prior["cgst"]
        sgst = line["sgst"] - prior["sgst"]
        cogs = line["cogs"] - prior["cogs"]
    else:
        refund = div_half_up(line["line_total"] * qty, sold_qty)
        cgst = div_half_up(line["cgst"] * qty, sold_qty)
        sgst = div_half_up(line["sgst"] * qty, sold_qty)
        taxable = refund - cgst - sgst
        cogs = div_half_up(line["cogs"] * qty, sold_qty)
    return {"taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": 0, "refund": taxable + cgst + sgst, "cogs": cogs}
