"""A5 GST tax invoice layout (V4 GST invoice step 3): HTML and CSS only.

All figures come from invoice_data (saved values). No shop identity is written here: every shop and buyer value is
passed in and escaped by one function. The page is A5 landscape with 8 mm margins (content 194 mm wide): seller, buyer
and invoice details across the top, a full-width item table with a repeating column header, and one closing block on
the last sheet. Up to HSN_INLINE_MAX HSN groups the closing block is a single row of three side-by-side parts (HSN
summary | words, payment and signatory | totals); longer summaries print as their own table with the totals and
closing block, so the item rows and final tax summary each stay with the relevant closing details.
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
@page{size:A5 landscape;margin:8mm}
:root{--ax-green:#176B45;--ax-lime:#A6CE39}
*{box-sizing:border-box}
body{margin:0;font:9px/1.25 Arial,"Segoe UI","Noto Sans",sans-serif;color:#111;background:#fff}
.paper{position:relative;width:194mm;max-width:100%}
.toolbar{display:flex;justify-content:center;gap:8px;margin:8px}
.toolbar button{padding:8px 14px;font-size:12px;cursor:pointer}
.banner{margin:6px 0;padding:6px;border:1px solid #111;font:12px Arial,sans-serif;text-align:center}
.title{margin:0;text-align:center;font-size:14px;letter-spacing:1px;color:var(--ax-green)}
.copy{position:absolute;top:0;right:0;font-weight:bold}
.accent{height:1px;background:var(--ax-lime);margin:2px 0}
.rule{border-top:1px solid var(--ax-green);margin:2px 0}
.top{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr) minmax(0,.7fr);gap:10px;overflow-wrap:anywhere}
.top h2{margin:0;font-size:12px;color:var(--ax-green)}
.namerow{display:flex;flex-wrap:wrap;align-items:baseline;gap:0 8px}
.tagline{font-style:italic}
.top div{margin:0}
.inline{display:flex;flex-wrap:wrap;gap:0 8px}
.buyer{overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse;table-layout:auto}
th,td{border:1px solid #444;padding:.5px 3px;vertical-align:top}
th{text-align:center;font-weight:bold;white-space:nowrap}
td[data-col="desc"]{width:30%;overflow-wrap:anywhere}
td[data-col="sl"],td[data-col="hsn"],td[data-col="unit"],td[data-col="h_hsn"]{white-space:nowrap}
.n{text-align:right;white-space:nowrap}
.c{text-align:center}
thead{display:table-header-group}
tr{break-inside:avoid;page-break-inside:avoid}
tr.keep{break-after:avoid;page-break-after:avoid}
tr.item-page-break{break-after:page;page-break-after:always}
.hsn tr.hsn-page-break{break-after:page;page-break-after:always}
.meta th{text-align:left;border:0;padding:0 0 1px;font-weight:normal}
.lastrow>td{border:0;padding:1px 0 0}
.foot{display:grid;gap:3px 10px;align-items:start}
.foot.side{grid-template-columns:minmax(0,1.25fr) minmax(0,1fr) minmax(0,.7fr);grid-template-areas:"hsn mid arith" "hsn sign arith" "hsn foot foot"}
.foot.stack{grid-template-columns:minmax(0,1fr) minmax(0,.55fr);grid-template-areas:"mid arith"}
.foot .after{grid-area:mid}
.foot .arith{grid-area:arith}
.foot .hsn{grid-area:hsn}
.foot .sign{grid-area:sign}
.foot footer{grid-area:foot;align-self:end}
.arow{display:flex;justify-content:space-between;gap:6px}
.arow b{font-weight:bold}
.net{font-size:10px;border-top:1px solid #111;margin-top:1px;padding-top:1px}
.after{overflow-wrap:anywhere}
.after div{margin:1px 0}
.hsn th,.hsn td{font-size:8px;line-height:1.15;padding:0 3px}
.hsn tr.keep{break-after:avoid;page-break-after:avoid}
.closerow>td{border:0;padding:3px 0 0}
.closing{margin-top:3px;break-inside:avoid;page-break-inside:avoid}
.close-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:end}
.declaration{overflow-wrap:anywhere}
.signoff{text-align:right}
.signatory{margin-top:6mm;border-top:1px solid #444;display:inline-block;padding-top:1px}
footer{margin-top:2px;border-top:1px dashed #555;padding-top:2px;text-align:center;overflow-wrap:anywhere}
@media print{[data-banner],.toolbar{display:none}body{print-color-adjust:exact}}
""".strip()

PORTRAIT_CSS = """
@page{size:A5 portrait;margin:6mm}
body.portrait{font:7.5px/1.15 Arial,"Segoe UI","Noto Sans",sans-serif}
body.portrait .paper{width:136mm}
body.portrait .paper{min-height:198mm;display:flex;flex-direction:column}
body.portrait .paper>table:not(.hsn){flex:1}
body.portrait .title{font-size:12px}
body.portrait .top{grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:3px 8px}
body.portrait .copy{font-size:7px}
body.portrait .paper>table:not(.hsn){table-layout:fixed;font-size:6.5px;line-height:1.05}
body.portrait .paper>table:not(.hsn)>thead>tr:not(.meta)>th{white-space:normal;overflow-wrap:anywhere;padding:2px 1px;font-size:6px}
body.portrait .paper>table:not(.hsn)>tbody>tr:not(.lastrow)>td{padding:4px 1px}
body.portrait .foot.side{grid-template-columns:minmax(0,1fr);grid-template-areas:"arith" "after" "hsn" "sign" "foot";gap:2px}
body.portrait .paper>table:not(.hsn) td[data-col="cgst"],body.portrait .paper>table:not(.hsn) td[data-col="sgst"]{white-space:normal}
body.portrait .nb{white-space:nowrap}
body.portrait .foot.side .after{grid-area:after}
body.portrait .foot.side .arith{width:50%;justify-self:end}
body.portrait .hsn th,body.portrait .hsn td{font-size:7px;line-height:1.1;padding:2.5px 3px}
body.portrait .closing{margin-top:2px}
body.portrait .signatory{margin-top:2mm}
""".strip()


PORTRAIT_COL_PCT = (3.5, 22.5, 7, 6.5, 5.5, 9, 8, 10, 9, 9, 10)     # sums to 100; set on <col> because the first header row is colspan


def _portrait_colgroup() -> str:
    return "<colgroup>" + "".join(f'<col style="width:{w}%">' for w in PORTRAIT_COL_PCT) + "</colgroup>"


def _item_table_css(orientation: str, count: int, lines: list[dict]) -> str:
    """Use available room for larger type, with fixed readable sizes for long bills."""
    if orientation == "portrait":
        if count <= 8:
            size, heading, leading = 8.5, 7.5, 1.12
        elif count <= 15:
            size, heading, leading = 7.5, 6.5, 1.08
        elif count < 30:
            size, heading, leading = 7, 6, 1.05
        else:
            size, heading, leading = 8, 7, 1.1
        has_wide_content = any(
            len(str(line.get("product") or "")) > 80
            or any(len(str(line.get(key) or "")) >= 9
                   for key in ("unit_price", "discount", "taxable", "line_total"))
            for line in lines
        )
        if has_wide_content:
            size, heading, leading = 6.5, 6, 1.05
        return (f"body.portrait .paper>table:not(.hsn){{font-size:{size}px;line-height:{leading}}}\n"
                f"body.portrait .paper>table:not(.hsn)>thead>tr:not(.meta)>th{{font-size:{heading}px}}")
    size = 10 if count <= 8 else 9
    return f"body:not(.portrait) .paper>table:not(.hsn){{font-size:{size}px}}"


def _item_page_breaks(count: int, limit: int) -> set[int]:
    """Balance item rows across the minimum number of sheets allowed by the per-format cap."""
    pages = (count + limit - 1) // limit
    if pages <= 1:
        return set()
    rows, remainder = divmod(count, pages)
    breaks = set()
    boundary = 0
    for page in range(pages - 1):
        boundary += rows + (1 if page < remainder else 0)
        breaks.add(boundary)
    return breaks


def _item_page_row_heights(count: int, limit: int, orientation: str, inline_tail: bool) -> list[int]:
    """Expand long multi-page item rows to use more of each A5 sheet without reducing type size."""
    # Keep just-over-one-sheet bills on the original packing rules; their closing block needs the room.
    if count <= limit or count < 30:
        return []
    portrait = orientation == "portrait"
    page_area = 748 if portrait else 499
    # Landscape's wider columns do not reduce the height of the seller/buyer/details block.
    # Keep the same measured header reservations as portrait so expanded rows don't spill onto a mostly empty page.
    first_header = 128
    repeat_header = 28
    closing = 170 if inline_tail else 0
    max_row_height = 36
    ends = sorted(_item_page_breaks(count, limit)) + [count]
    heights = []
    first = 0
    for page_index, end in enumerate(ends):
        rows = end - first
        reserved = (first_header if page_index == 0 else repeat_header) + repeat_header
        if page_index == len(ends) - 1:
            reserved += closing
        row_height = max(16, min(max_row_height, (page_area - reserved) // rows))
        heights.extend([row_height] * rows)
        first = end
    return heights


def _seller(data) -> str:
    shop = data["shop"]
    trade = f'<span class="trade-name" data-row="shop_trade_name">{_e(shop["trade_name"])}</span>' if shop.get("trade_name") else ""
    tagline = f'<span class="tagline">{_e(shop["tagline"])}</span>' if shop["tagline"] else ""
    rows = [f'<div class="namerow"><h2>{_e(shop["name"])}</h2>{trade}{tagline}</div>']
    rows.append(f'<div>{_multiline(shop["address"])}</div>')
    ids = f'<span>GSTIN: {_e(shop["gstin"])}</span>'
    if shop["pan"]:
        ids += f'<span>PAN: {_e(shop["pan"])}</span>'
    ids += f'<span data-row="shop_state">State: {_e(shop["state"])}</span>'
    rows.append(f'<div class="inline">{ids}</div>')
    contact = "".join(f"<span>{label}: {_e(shop[key])}</span>"
                      for label, key in (("Phone", "phone"), ("Email", "email"), ("FSSAI", "fssai")) if shop[key])
    if contact:
        rows.append(f'<div class="inline">{contact}</div>')
    bank_details = "".join(
        f"<span>{label}: {_e(shop[key])}</span>"
        for label, key in (
            ("Bank", "bank_name"), ("A/c name", "account_name"), ("A/c No.", "account_number"),
            ("IFSC", "ifsc"), ("Branch", "bank_branch"),
        ) if shop[key]
    )
    if bank_details:
        rows.append(f'<div class="inline" data-row="bank_details">{bank_details}</div>')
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
    delivery = data.get("delivery")
    if delivery:
        rows.append(f'<div data-row="delivery">Deliver to: {_multiline(delivery["address"])} · State: {_e(delivery["state"])}</div>')
    return f'<div class="buyer" data-block="buyer">{"".join(rows)}</div>'


def _line_row(line, keep: bool = False, portrait: bool = False, page_break: bool = False,
              row_height: int | None = None, interstate: bool = False) -> str:
    rate = half_rate_text(line["gst_rate_bp"])
    # Portrait: rate and amount are two no-break pieces, so a narrow cell wraps between them, never inside a number.
    cgst = f'<span class="nb">{rate}</span> <span class="nb">{plain_money(line["cgst"])}</span>' if portrait else f'{rate} {plain_money(line["cgst"])}'
    sgst = f'<span class="nb">{rate}</span> <span class="nb">{plain_money(line["sgst"])}</span>' if portrait else f'{rate} {plain_money(line["sgst"])}'
    if interstate:          # one IGST cell across the two tax columns, so the sheet layout stays the same
        full = half_rate_text(int(line["gst_rate_bp"]) * 2)
        tax_cells = f'<td class="n" data-col="igst" colspan="2">{full} {plain_money(line["igst"])}</td>'
    else:
        tax_cells = f'<td class="n" data-col="cgst">{cgst}</td><td class="n" data-col="sgst">{sgst}</td>'
    classes = " ".join(name for name, enabled in (("keep", keep), ("item-page-break", page_break)) if enabled)
    class_attr = f' class="{classes}"' if classes else ""
    height_attr = f' data-row-height="{row_height}" style="height:{row_height}px"' if row_height else ""
    return (
        f'<tr data-line="{int(line["line_no"])}"{class_attr}{height_attr}>'
        f'<td class="c" data-col="sl">{int(line["line_no"])}</td>'
        f'<td data-col="desc">{_e(line["product"])}</td>'
        f'<td data-col="hsn">{_e(clean_hsn(line.get("hsn")))}</td>'
        f'<td class="n" data-col="qty">{_e(_quantity(line["qty_milli"]))}</td>'
        f'<td data-col="unit">{_e(line.get("unit") or "")}</td>'
        f'<td class="n" data-col="rate">{plain_money(line["unit_price"])}</td>'
        f'<td class="n" data-col="discount">{plain_money(line["discount"])}</td>'
        f'<td class="n" data-col="taxable">{plain_money(line["taxable"])}</td>'
        f'{tax_cells}'
        f'<td class="n" data-col="total">{plain_money(line["line_total"])}</td></tr>'
    )


def _arithmetic(data) -> str:
    t = data["totals"]
    taxes = ((("igst", "IGST", plain_money(t["igst"])),) if data.get("interstate") else
             (("cgst", "CGST", plain_money(t["cgst"])), ("sgst", "SGST", plain_money(t["sgst"]))))
    rows = (
        ("taxable", "Taxable value", plain_money(t["taxable"])),
        *taxes,
        ("round_off", "Round off", plain_money(t["round_off"])),
    )
    body = "".join(f'<div class="arow" data-row="{k}"><span>{label}</span><b>{value}</b></div>' for k, label, value in rows)
    body += (f'<div class="arow net" data-row="net_total"><span>Net total</span><b>{_money(t["net_total"])}</b></div>')
    return f'<div class="arith" data-block="arithmetic">{body}</div>'


def _hsn_summary(data, closing: str = "", repeat_invoice_meta: bool = False,
                 page_breaks: set[int] | None = None) -> str:
    """HSN-wise summary. With `closing`, the declaration, signatory and footer become the table's last row and the
    last rows of the summary are kept with it, so the closing block never prints alone on a sheet."""
    invoice_meta = ""
    if repeat_invoice_meta:
        when = f'{_e(data["date"])} {_e(data["time"])}'.strip()
        invoice_meta = (f'<tr class="meta"><th colspan="5">HSN summary · Invoice no. '
                        f'{_e(data["invoice_no"])} · {when}</th></tr>')
    interstate = bool(data.get("interstate"))
    tax_head = '<th colspan="2">IGST</th>' if interstate else "<th>CGST</th><th>SGST</th>"

    def group_tax(g):
        if interstate:
            return f'<td class="n" data-col="h_igst" colspan="2">{half_rate_text(g["rate_bp"] * 2)} {plain_money(g.get("igst", 0))}</td>'
        return (f'<td class="n" data-col="h_cgst">{half_rate_text(g["rate_bp"])} {plain_money(g["cgst"])}</td>'
                f'<td class="n" data-col="h_sgst">{half_rate_text(g["rate_bp"])} {plain_money(g["sgst"])}</td>')

    head = (f"<thead>{invoice_meta}<tr><th>HSN</th><th>Taxable value</th>{tax_head}"
            "<th>Total tax</th></tr></thead>")
    groups = data["hsn_groups"]
    page_breaks = page_breaks or set()
    keep_from = len(groups) - 3 if closing else len(groups) + 1     # the last three groups and the total row
    rows = "".join(
        f'<tr data-hsn-row{" class=\"" + " ".join(c for c, enabled in (("keep", n >= keep_from), ("hsn-page-break", n + 1 in page_breaks)) if enabled) + "\"" if n >= keep_from or n + 1 in page_breaks else ""}><td data-col="h_hsn">{_e(g["hsn"])}</td>'
        f'<td class="n" data-col="h_taxable">{plain_money(g["taxable"])}</td>'
        f'{group_tax(g)}'
        f'<td class="n" data-col="h_tax">{plain_money(g["total_tax"])}</td></tr>'
        for n, g in enumerate(groups)
    )
    total_tax = (f'<td class="n" colspan="2"><b>{plain_money(sum(g.get("igst", 0) for g in groups))}</b></td>' if interstate else
                 f'<td class="n"><b>{plain_money(sum(g["cgst"] for g in groups))}</b></td>'
                 f'<td class="n"><b>{plain_money(sum(g["sgst"] for g in groups))}</b></td>')
    total = (
        f'<tr{" class=keep" if closing else ""}><td><b>Total</b></td>'
        f'<td class="n"><b>{plain_money(sum(g["taxable"] for g in groups))}</b></td>'
        f'{total_tax}'
        f'<td class="n"><b>{plain_money(sum(g["total_tax"] for g in groups))}</b></td></tr>'
    )
    last = f'<tr class="closerow"><td colspan="5">{closing}</td></tr>' if closing else ""
    return f'<table class="hsn">{head}<tbody>{rows}{total}{last}</tbody></table>'


def _declaration_and_signatory(data) -> str:
    shop = data["shop"]["name"]
    return (
        '<div class="declaration">We declare that this invoice shows the actual price of the goods described '
        'and that all particulars are true and correct.</div>'
        f'<div class="signoff">For {_e(shop)}<br><span class="signatory">Authorised Signatory</span></div>'
    )


def _footer_line(data) -> str:
    shop = data["shop"]["name"]
    duplicate = " <b>DUPLICATE</b>" if data["is_duplicate"] else ""
    return (f'<footer data-block="footer">Thank you for shopping with {_e(shop)}! · E. &amp; O.E. · '
            f'This is a computer-generated invoice.{duplicate}</footer>')


def _closing(data) -> str:
    return (f'<div class="closing"><div class="close-row">{_declaration_and_signatory(data)}</div>'
            f'{_footer_line(data)}</div>')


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
    """DOM order is arithmetic, summary lines, HSN summary, signatory, footer (the order the tests read); the grid
    areas in the CSS place them as HSN summary | words, payment and signatory | totals."""
    if inline_tail:
        inner = (_arithmetic(data) + _summary_lines(data) + _hsn_summary(data)
                 + f'<div class="sign close-row">{_declaration_and_signatory(data)}</div>' + _footer_line(data))
        block = f'<div class="foot side">{inner}</div>'
    else:
        block = f'<div class="foot stack">{_arithmetic(data)}{_summary_lines(data)}</div>'
    return f'<tr class="lastrow"><td colspan="{COLUMNS}">{block}</td></tr>'


def render_invoice_a5(data: dict, orientation: str = "landscape") -> str:
    if orientation not in ("landscape", "portrait"):
        raise ValueError("orientation must be landscape or portrait")
    css = CSS if orientation == "landscape" else CSS + "\n" + PORTRAIT_CSS
    body_tag = '<body class="portrait">' if orientation == "portrait" else "<body>"
    portrait = orientation == "portrait"
    rate_note = "(incl. GST)" if data["tax_mode"] == "inclusive" else "(excl. GST)"
    when = f'{_e(data["date"])} {_e(data["time"])}'.strip()
    banners = ""
    if data["walk_in"]:
        banners += ('<div class="banner" data-banner="walkin">Walk-in sale: no buyer details. '
                    'Choose a customer before saving the sale.</div>')
    if data["missing_hsn"]:
        banners += (f'<div class="banner" data-banner="hsn">{int(data["missing_hsn"])} line(s) have no HSN. '
                    'Ask the owner to add the HSN to the item.</div>')
    buyer = data.get("buyer") or {}
    if str(buyer.get("gstin") or "").strip() and not str(buyer.get("address") or "").strip():
        banners += ('<div class="banner" data-banner="buyer_address">Buyer has a GSTIN but no address. '
                    'Ask the owner to add it to the customer.</div>')
    tax_head = '<th colspan="2">IGST</th>' if data.get("interstate") else "<th>CGST</th><th>SGST</th>"
    head = (
        f'<tr class="meta"><th colspan="{COLUMNS}">Invoice no. {_e(data["invoice_no"])} · {when}</th></tr>'
        '<tr><th>Sl.</th><th>Description</th><th>HSN</th><th>Qty</th><th>Unit</th>'
        f'<th>Rate <small>{rate_note}</small></th><th>Discount</th><th>Taxable value</th>'
        f'{tax_head}<th>Total</th></tr>'
    )
    interstate = bool(data.get("interstate"))
    count = len(data["lines"])
    item_limit = 20 if portrait else 15
    page_breaks = _item_page_breaks(count, item_limit)
    inline_tail = len(data["hsn_groups"]) <= HSN_INLINE_MAX
    row_heights = _item_page_row_heights(count, item_limit, orientation, inline_tail)
    body = "".join(
        _line_row(line, keep=n >= count - 3, portrait=portrait,
                  page_break=n + 1 in page_breaks,
                  row_height=row_heights[n] if row_heights else None, interstate=interstate)
        for n, line in enumerate(data["lines"])
    )
    css += "\n" + _item_table_css(orientation, count, data["lines"])
    if not inline_tail:
        css += "\n.paper>table.hsn{break-before:page;page-break-before:always}"
    closing = _closing(data)
    if not inline_tail:                    # totals, words and closing travel with the HSN summary
        closing = f'<div class="foot stack">{_arithmetic(data)}{_summary_lines(data)}</div>' + closing
    # The landscape HSN table has no seller block above it; 30 groups plus totals/closing fit on one A5 sheet.
    summary_breaks = _item_page_breaks(len(data["hsn_groups"]), 30) if orientation == "landscape" else set()
    outside = "" if inline_tail else _hsn_summary(
        data, closing, repeat_invoice_meta=portrait, page_breaks=summary_breaks
    )
    last_row = "" if not inline_tail else _last_row(data, inline_tail)
    colgroup = _portrait_colgroup() if portrait else ""
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{_e(data["title"])} · {_e(data["invoice_no"])}</title><style>\n{css}\n</style></head>{body_tag}'
        '<div class="toolbar"><button type="button" onclick="window.print()">Print</button>'
        '<button type="button" onclick="window.close()">Close</button></div>'
        f'{banners}<main class="paper">'
        f'<header data-block="title"><h1 class="title">{_e(data["title"])}</h1></header>'
        f'<div class="copy" data-block="copy">{_e(data["copy_label"])}</div>'
        '<div class="accent"></div>'
        f'<section class="top">{_seller(data)}{_buyer(data)}{_details(data)}</section><div class="rule"></div>'
        f'<table>{colgroup}<thead>{head}</thead><tbody>{body}{last_row}</tbody></table>{outside}'
        '</main></body></html>'
    )
