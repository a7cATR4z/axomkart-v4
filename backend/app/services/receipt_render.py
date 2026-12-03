"""Printable renderings of posted bills. This module formats saved values; it never recalculates sale amounts."""
from html import escape

from app.services.errors import ServiceError


def _text(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def _money(paise: int | None) -> str:
    value = 0 if paise is None else int(paise)
    sign = "-" if value < 0 else ""
    rupees, cents = divmod(abs(value), 100)
    digits = str(rupees)
    if len(digits) > 3:
        groups = [digits[-3:]]
        digits = digits[:-3]
        while digits:
            groups.append(digits[-2:])
            digits = digits[:-2]
        grouped_rupees = ",".join(reversed(groups))
    else:
        grouped_rupees = digits
    return f"{sign}₹{grouped_rupees}.{cents:02d}"


def _quantity(milli: int) -> str:
    units, fraction = divmod(int(milli), 1000)
    return f"{units}.{fraction:03d}"


def _rate(basis_points: int) -> str:
    whole, fraction = divmod(int(basis_points), 100)
    return f"{whole}.{fraction:02d}".rstrip("0").rstrip(".") + "%"


def _row(label: str, amount: int | None, *, cls: str = "") -> str:
    return f'<div class="amount-row {cls}"><span>{_text(label)}</span><b>{_money(amount)}</b></div>'


def _line(line: dict) -> str:
    title = _text(line["product"])
    hsn = _text(line.get("hsn") or "—")
    qty = _quantity(line["qty_milli"])
    unit = _text(line.get("unit") or "")
    quantity = f"{qty} {unit}".rstrip()
    rate = _rate(line["gst_rate_bp"])
    returned_qty = int(line.get("returned_qty_milli") or 0)
    return_note = (
        f'<div class="return-note">Returned {_quantity(returned_qty)} {_text(line.get("unit") or "")} · {_text(line["product"])}</div>'
        if returned_qty else ""
    )
    return (
        '<article class="sale-line">'
        f'<div class="line-title"><b>{title}</b><span>{_money(line["line_total"])}</span></div>'
        f'<div class="line-sub">HSN {hsn} · Qty {quantity} · {rate} GST</div>'
        '<div class="line-breakdown">'
        f'<span>Unit {_money(line["unit_price"])}</span>'
        f'<span>Discount {_money(line["discount"])}</span>'
        f'<span>Taxable {_money(line["taxable"])}</span>'
        f'<span>CGST {_money(line["cgst"])}</span>'
        f'<span>SGST {_money(line["sgst"])}</span>'
        f'<span>IGST {_money(line["igst"])}</span>'
        f'</div>{return_note}</article>'
    )


def render_posted_bill(bill: dict, print_format: str) -> str:
    if print_format not in ("80mm", "a5"):
        raise ServiceError(422, "format must be 80mm or a5")
    if bill.get("voided"):
        raise ServiceError(409, "A voided sale cannot be printed")
    if bill["status"] != "posted":
        raise ServiceError(409, "Only a posted sale can be printed")
    item_html = "".join(_line(line) for line in bill["lines"])
    has_returns = any(int(line.get("returned_qty_milli") or 0) > 0 for line in bill["lines"])
    fully_returned = bool(bill["lines"]) and all(
        int(line.get("returned_qty_milli") or 0) >= int(line["qty_milli"]) for line in bill["lines"]
    )
    if fully_returned:
        return_notice = '<div class="return-banner">FULL RETURN RECORDED · See the return record for refund details.</div>'
    elif has_returns:
        return_notice = '<div class="return-banner">RETURN RECORDED · Returned quantities are marked by item.</div>'
    else:
        return_notice = ""
    payment_html = "".join(
        '<div class="payment-row">'
        f'<span>{_text(payment["mode"])}</span><b>{_money(payment["amount"])}</b>'
        + (f'<small>Cash received {_money(payment["tendered"])} · Change {_money(payment["change"])}</small>'
           if payment.get("tendered") is not None else "")
        + "</div>"
        for payment in bill["payments"]
    )
    customer = "Walk-in customer" if bill["customer_id"] is None else f"Customer ID {bill['customer_id']}"
    page_title = "80 mm sales receipt" if print_format == "80mm" else "A5 sales copy"
    page_rule = "auto" if print_format == "80mm" else "A5 portrait"
    body_class = "slip" if print_format == "80mm" else "a5"
    discount_total = sum(int(line.get("discount") or 0) for line in bill["lines"])
    discount_row = _row("Discount", discount_total) if discount_total else ""
    totals = "".join((
        _row("Taxable", bill["taxable"]), _row("CGST", bill["cgst"]), _row("SGST", bill["sgst"]),
        _row("IGST", bill["igst"]), discount_row, _row("Round off", bill["round_off"]),
        _row("Original bill total" if has_returns else "Bill total", bill["net_total"], cls="grand-total"),
        _row("Credit given on this sale", bill["credit_due"]),
        _row("Change", bill["change_due"]),
    ))
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_text(page_title)} · {_text(bill['invoice_no'])}</title>
<style>
@page{{size:{page_rule};margin:{'3mm' if print_format == '80mm' else '10mm'}}}
*{{box-sizing:border-box}} body{{font:12px Arial,sans-serif;color:#111;margin:0;background:#fff}}
.paper{{width:{'74mm' if print_format == '80mm' else '128mm'};max-width:100%;margin:12px auto}}
.toolbar{{display:flex;justify-content:center;gap:8px;margin:10px}} button{{padding:9px 16px;cursor:pointer}}
header{{text-align:center;border-bottom:1px dashed #555;padding-bottom:10px;margin-bottom:10px}}
h1{{font-size:{'18px' if print_format == '80mm' else '24px'};margin:0 0 4px}} h2{{font-size:15px;margin:9px 0 4px}}
.shop-details{{font-size:11px;line-height:1.4}} .meta,.amounts{{margin:8px 0}} .meta div{{display:flex;justify-content:space-between;gap:10px;margin:3px 0}}
.sale-line{{padding:8px 0;border-bottom:1px dotted #888;break-inside:avoid;page-break-inside:avoid}} .line-title{{display:flex;justify-content:space-between;gap:8px;min-width:0}} .line-title>b{{min-width:0;overflow-wrap:anywhere;word-break:break-word}} .line-title>span{{flex:0 0 auto}}
.line-sub,.line-breakdown{{font-size:10px;margin-top:4px}} .line-sub,.return-note{{overflow-wrap:anywhere}} .line-breakdown{{display:grid;grid-template-columns:1fr 1fr;gap:3px}}
.amount-row{{display:flex;justify-content:space-between;gap:10px;padding:3px 0}} .grand-total{{font-size:16px;border-top:1px solid #111;margin-top:5px;padding-top:7px}}
.payments{{border-top:1px dashed #555;margin-top:8px;padding-top:5px}} .payment-row{{display:grid;grid-template-columns:1fr auto;gap:3px;padding:4px 0}}
.payment-row small{{grid-column:1/-1}} footer{{text-align:center;border-top:1px dashed #555;margin-top:12px;padding-top:8px;font-size:10px;line-height:1.4;break-inside:avoid;page-break-inside:avoid}}
.return-banner{{padding:6px;border:1px solid #111;text-align:center;font-weight:bold;margin:8px 0}} .return-note{{font-size:10px;font-weight:bold;margin:3px 0}}
.fine{{color:#444}} .not-tax-invoice{{display:inline-block;margin:2px 0 6px;padding:3px 8px;border:2px solid #111;font-size:13px;font-weight:bold;letter-spacing:.5px}}
@media print{{body{{print-color-adjust:exact}} .toolbar{{display:none}} .paper{{width:100%;margin:0}}}}
</style></head><body class="{body_class}">
<div class="toolbar"><button type="button" onclick="window.print()">Print</button><button type="button" onclick="window.close()">Close</button></div>
<main class="paper"><header><h1>AxomKart</h1><h2>SALES RECEIPT</h2><div class="not-tax-invoice">NOT A TAX INVOICE</div><div class="shop-details">Operational copy from the saved sale</div></header>
<section class="meta"><div><b>Bill no.</b><span>{_text(bill['invoice_no'])}</span></div><div><b>Date</b><span>{_text(bill['bill_at'])}</span></div>
<div><b>Customer</b><span>{_text(customer)}</span></div><div><b>Cashier ID</b><span>{_text(bill['cashier_id'])}</span></div></section>
{return_notice}<section class="items">{item_html}</section><section class="amounts">{totals}</section>
<section class="payments"><b>Payment</b>{payment_html}</section>
<footer><b>AxomKart V4</b><div>E. &amp; O.E.</div><div class="fine">Operational copy · not a GST tax-invoice format</div></footer></main></body></html>'''


def render_print_error(detail: str) -> str:
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cannot print sale</title><style>body{{font:16px Arial,sans-serif;max-width:38rem;margin:4rem auto;padding:0 1rem;color:#222}}h1{{font-size:1.4rem}}.detail{{padding:1rem;background:#f4f4f4;border-left:4px solid #555}}</style></head>
<body><h1>Cannot print this sale</h1><p class="detail">{_text(detail)}</p><p>You can close this tab and return to AxomKart.</p></body></html>'''
