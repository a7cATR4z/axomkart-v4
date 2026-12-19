"""Money maths. Everything is integer paise / basis points / milli-units; no floats."""


def div_half_up(numerator: int, denominator: int) -> int:
    """Integer division rounding a tie up. Only for non-negative numerator, positive denominator."""
    return (2 * numerator + denominator) // (2 * denominator)


def purchase_line_amounts(qty_milli: int, unit_cost: int, gst_rate_bp: int, supply_type: str) -> dict:
    """Purchase line, GST exclusive (spec 3b rule 8).

    taxable = qty x unit cost, half-up to the paisa.
    Intra-state: CGST = SGST = taxable x rate / 2, each rounded half-up. Inter-state: IGST = taxable x rate.
    """
    taxable = div_half_up(qty_milli * unit_cost, 1000)
    if supply_type == "intra":
        half = div_half_up(taxable * gst_rate_bp, 20000)
        cgst, sgst, igst = half, half, 0
    else:
        cgst, sgst, igst = 0, 0, div_half_up(taxable * gst_rate_bp, 10000)
    return {"taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": igst,
            "line_total": taxable + cgst + sgst + igst}
