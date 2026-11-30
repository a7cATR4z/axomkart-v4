"""A5 GST tax invoice layout (V4 GST invoice step 3): HTML and CSS only.

All figures come from invoice_data (saved values). No shop identity is written here: every shop and buyer value is
passed in and escaped by one function. The page is A5 portrait with 10 mm margins (content 128 mm wide), a
repeating column header, and one final block (totals, words, payment, HSN summary, declaration, signatory, footer)
that is kept together on the last sheet.
"""
from html import escape

from app.services.invoice_data import half_rate_text, clean_hsn, plain_money
from app.services.receipt_render import _money, _quantity

COLUMNS = 11
HSN_INLINE_MAX = 20     # more HSN/rate groups than this: the summary gets its own table and header (audit R2)


def _e(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def _multiline(value) -> str:
    return "<br>".join(_e(part) for part in str(value or "").splitlines())


CSS = """
@page{size:A5 portrait;margin:10mm}
:root{--ax-green:#176B45;--ax-lime:#A6CE39}
*{box-sizing:border-box}
body{margin:0;font:8px/1.3 Arial,sans-serif;color:#111;background:#fff}
.paper{width:128mm;max-width:100%}
.toolbar{display:flex;justify-content:center;gap:8px;margin:8px}
.toolbar button{padding:8px 14px;font-size:12px;cursor:pointer}
.banner{margin:6px 0;padding:6px;border:1px solid #111;font:12px Arial,sans-serif;text-align:center}
.title{margin:0;text-align:center;font-size:14px;letter-spacing:1px;color:var(--ax-green)}
.copy{text-align:center;font-weight:bold;margin:1px 0 2px}
.accent{height:1px;background:var(--ax-lime);margin:2px 0}
.rule{border-top:1px solid var(--ax-green);margin:2px 0}
.top{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:6px;overflow-wrap:anywhere}
.top h2{margin:0 0 1px;font-size:11px;color:var(--ax-green)}
.tagline{font-style:italic}
.top div{margin:0}
.inline{display:flex;flex-wrap:wrap;gap:0 8px}
.buyer{margin:2px 0;overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse;table-layout:auto}
th,td{border:1px solid #444;padding:1px 2px;vertical-align:top}
th{text-align:center;font-weight:bold;white-space:nowrap}
td[data-col="desc"]{overflow-wrap:anywhere}
td[data-col="sl"],td[data-col="hsn"],td[data-col="unit"],td[data-col="h_hsn"]{white-space:nowrap}
.n{text-align:right;white-space:nowrap}
.c{text-align:center}
thead{display:table-header-group}
tr{break-inside:avoid;page-break-inside:avoid}
.meta th{text-align:left;border:0;padding:0 0 2px;font-weight:normal}
.lastrow td{border:0;padding:3px 0 0}
.arith{margin-left:auto;width:60%}
.arow{display:flex;justify-content:space-between;gap:6px}
.arow b{font-weight:bold}
.net{font-size:9px;border-top:1px solid #111;margin-top:1px;padding-top:1px}
.after{margin-top:2px;overflow-wrap:anywhere}
.after div{margin:1px 0}
.hsn{margin-top:3px}
.hsn th,.hsn td{font-size:7px}
.hsn tr.keep{break-after:avoid;page-break-after:avoid}
.closerow td{border:0;padding:3px 0 0}
.closing{margin-top:3px;break-inside:avoid;page-break-inside:avoid}
.close-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:end}
.declaration{overflow-wrap:anywhere}
.signoff{text-align:right}
.signatory{margin-top:8mm;border-top:1px solid #444;display:inline-block;padding-top:1px}
footer{margin-top:3px;border-top:1px dashed #555;padding-top:2px;text-align:center;overflow-wrap:anywhere}
@media print{[data-banner],.toolbar{display:none}body{print-color-adjust:exact}}
""".strip()


def _seller(data) -> str:
    shop = data["shop"]
    rows = [f'<h2>{_e(shop["name"])}</h2>']
    if shop["tagline"]:
        rows.append(f'<div class="tagline">{_e(shop["tagline"])}</div>')
    rows.append(f'<div>{_multiline(shop["address"])}</div>')
    ids = f'<span>GSTIN: {_e(shop["gstin"])}</span>'
    if shop["pan"]:
        ids += f'<span>PAN: {_e(shop["pan"])}</span>'
    rows.append(f'<div class="inline">{ids}</div>')
    rows.append(f'<div data-row="shop_state">State: {_e(shop["state"])}</div>')
    contact = "".join(f"<span>{label}: {_e(shop[key])}</span>"
                      for label, key in (("Phone", "phone"), ("Email", "email"), ("FSSAI", "fssai")) if shop[key])
    if contact:
        rows.append(f'<div class="inline">{contact}</div>')
    return f'<div data-block="seller">{"".join(rows)}</div>'


def _details(data) -> str:
    when = f'{_e(data["date"])} {_e(data["time"])}'.strip()
    return (
        '<div data-block="details">'
        f'<div>Invoice no.: <b>{_e(data["invoice_no"])}</b></div><div>Date: {when}</div>'
        f'<div data-row="place_of_supply">Place of supply: {_e(data["place_of_supply"])}</div>'
        '<div>Reverse charge: No</div></div>'
    )


def _buyer(data) -> str:
    buyer = data["buyer"]
    rows = [f'<div data-row="buyer_name">Bill to: <b>{_e(buyer["name"])}</b></div>']
    if buyer["address"]:
        rows.append(f'<div data-row="buyer_address">{_multiline(buyer["address"])}</div>')
    ids = ""
    if buyer["gstin"]:
        ids += f'<span data-row="buyer_gstin">GSTIN: {_e(buyer["gstin"])}</span>'
    if buyer["state"]:
        ids += f'<span data-row="buyer_state">State: {_e(buyer["state"])}</span>'
    if ids:
        rows.append(f'<div class="inline">{ids}</div>')
    return f'<div class="buyer" data-block="buyer">{"".join(rows)}</div>'


def _line_row(line) -> str:
    rate = half_rate_text(line["gst_rate_bp"])
    return (
        f'<tr data-line="{int(line["line_no"])}">'
        f'<td class="c" data-col="sl">{int(line["line_no"])}</td>'
        f'<td data-col="desc">{_e(line["product"])}</td>'
        f'<td data-col="hsn">{_e(clean_hsn(line.get("hsn")))}</td>'
        f'<td class="n" data-col="qty">{_e(_quantity(line["qty_milli"]))}</td>'
        f'<td data-col="unit">{_e(line.get("unit") or "")}</td>'
        f'<td class="n" data-col="rate">{plain_money(line["unit_price"])}</td>'
        f'<td class="n" data-col="discount">{plain_money(line["discount"])}</td>'
        f'<td class="n" data-col="taxable">{plain_money(line["taxable"])}</td>'
        f'<td class="n" data-col="cgst">{rate} {plain_money(line["cgst"])}</td>'
        f'<td class="n" data-col="sgst">{rate} {plain_money(line["sgst"])}</td>'
        f'<td class="n" data-col="total">{plain_money(line["line_total"])}</td></tr>'
    )


def _arithmetic(data) -> str:
    t = data["totals"]
    rows = (
        ("taxable", "Taxable value", plain_money(t["taxable"])),
        ("cgst", "CGST", plain_money(t["cgst"])),
        ("sgst", "SGST", plain_money(t["sgst"])),
        ("round_off", "Round off", plain_money(t["round_off"])),
    )
    body = "".join(f'<div class="arow" data-row="{k}"><span>{label}</span><b>{value}</b></div>' for k, label, value in rows)
    body += (f'<div class="arow net" data-row="net_total"><span>Net total</span><b>{_money(t["net_total"])}</b></div>')
    return f'<div class="arith" data-block="arithmetic">{body}</div>'


def _hsn_summary(data, closing: str = "") -> str:
    """HSN-wise summary. With `closing`, the declaration, signatory and footer become the table's last row and the
    last rows of the summary are kept with it, so the closing block never prints alone on a sheet."""
    head = ("<thead><tr><th>HSN</th><th>Taxable value</th><th>CGST</th><th>SGST</th><th>Total tax</th></tr></thead>")
    groups = data["hsn_groups"]
    keep_from = len(groups) - 3 if closing else len(groups) + 1     # the last three groups and the total row
    rows = "".join(
        f'<tr data-hsn-row{" class=keep" if n >= keep_from else ""}><td data-col="h_hsn">{_e(g["hsn"])}</td>'
        f'<td class="n" data-col="h_taxable">{plain_money(g["taxable"])}</td>'
        f'<td class="n" data-col="h_cgst">{half_rate_text(g["rate_bp"])} {plain_money(g["cgst"])}</td>'
        f'<td class="n" data-col="h_sgst">{half_rate_text(g["rate_bp"])} {plain_money(g["sgst"])}</td>'
        f'<td class="n" data-col="h_tax">{plain_money(g["total_tax"])}</td></tr>'
        for n, g in enumerate(groups)
    )
    total = (
        f'<tr{" class=keep" if closing else ""}><td><b>Total</b></td>'
        f'<td class="n"><b>{plain_money(sum(g["taxable"] for g in groups))}</b></td>'
        f'<td class="n"><b>{plain_money(sum(g["cgst"] for g in groups))}</b></td>'
        f'<td class="n"><b>{plain_money(sum(g["sgst"] for g in groups))}</b></td>'
        f'<td class="n"><b>{plain_money(sum(g["total_tax"] for g in groups))}</b></td></tr>'
    )
    last = f'<tr class="closerow"><td colspan="5">{closing}</td></tr>' if closing else ""
    return f'<table class="hsn">{head}<tbody>{rows}{total}{last}</tbody></table>'


def _closing(data) -> str:
    shop = data["shop"]["name"]
    duplicate = " <b>DUPLICATE</b>" if data["is_duplicate"] else ""
    return (
        '<div class="closing"><div class="close-row">'
        '<div class="declaration">We declare that this invoice shows the actual price of the goods described '
        'and that all particulars are true and correct.</div>'
        f'<div class="signoff">For {_e(shop)}<br><span class="signatory">Authorised Signatory</span></div></div>'
        f'<footer data-block="footer">Thank you for shopping with {_e(shop)}! · E. &amp; O.E. · '
        f'This is a computer-generated invoice.{duplicate}</footer></div>'
    )


def _summary_lines(data) -> str:
    rows = []
    if data["savings_text"]:
        rows.append(f'<div data-row="savings"><b>{_e(data["savings_text"])}</b></div>')
    rows.append(f'<div data-row="words">Amount in words: <b>{_e(data["words"])}</b></div>')
    facts = []
    if data["paid_text"]:
        facts.append(f'<span data-row="paid">{_e(data["paid_text"])}</span>')
    if data["credit_text"]:
        facts.append(f'<span data-row="on_credit">{_e(data["credit_text"])}</span>')
    facts.append(f'<span data-row="total_items">Total items: {int(data["total_items"])}</span>')
    if data["total_qty"] is not None:
        facts.append(f'<span data-row="total_qty">Total quantity: {_e(_quantity(data["total_qty"]))} '
                     f'{_e(data["total_qty_unit"])}</span>')
    rows.append(f'<div class="inline">{"".join(facts)}</div>')
    return f'<div class="after">{"".join(rows)}</div>'


def _last_row(data, inline_tail: bool) -> str:
    tail = _hsn_summary(data) + _closing(data) if inline_tail else ""
    return (f'<tr class="lastrow"><td colspan="{COLUMNS}">{_arithmetic(data)}'
            f'{_summary_lines(data)}{tail}</td></tr>')


def render_invoice_a5(data: dict) -> str:
    rate_note = "(incl. GST)" if data["tax_mode"] == "inclusive" else "(excl. GST)"
    when = f'{_e(data["date"])} {_e(data["time"])}'.strip()
    banners = ""
    if data["walk_in"]:
        banners += ('<div class="banner" data-banner="walkin">Walk-in sale: no buyer details. '
                    'Choose a customer before saving the sale.</div>')
    if data["missing_hsn"]:
        banners += (f'<div class="banner" data-banner="hsn">{int(data["missing_hsn"])} line(s) have no HSN. '
                    'Ask the owner to add the HSN to the item.</div>')
    head = (
        f'<tr class="meta"><th colspan="{COLUMNS}">Invoice no. {_e(data["invoice_no"])} · {when}</th></tr>'
        '<tr><th>Sl.</th><th>Description</th><th>HSN</th><th>Qty</th><th>Unit</th>'
        f'<th>Rate<br><small>{rate_note}</small></th><th>Discount</th><th>Taxable<br>value</th>'
        '<th>CGST</th><th>SGST</th><th>Total</th></tr>'
    )
    body = "".join(_line_row(line) for line in data["lines"])
    inline_tail = len(data["hsn_groups"]) <= HSN_INLINE_MAX
    outside = "" if inline_tail else _hsn_summary(data, _closing(data))
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{_e(data["title"])} · {_e(data["invoice_no"])}</title><style>\n{CSS}\n</style></head><body>'
        '<div class="toolbar"><button type="button" onclick="window.print()">Print</button>'
        '<button type="button" onclick="window.close()">Close</button></div>'
        f'{banners}<main class="paper">'
        f'<header data-block="title"><h1 class="title">{_e(data["title"])}</h1></header>'
        f'<div class="copy" data-block="copy">{_e(data["copy_label"])}</div>'
        '<div class="accent"></div>'
        f'<section class="top">{_seller(data)}{_details(data)}</section><div class="rule"></div>'
        f'{_buyer(data)}'
        f'<table><thead>{head}</thead><tbody>{body}{_last_row(data, inline_tail)}</tbody></table>{outside}'
        '</main></body></html>'
    )
