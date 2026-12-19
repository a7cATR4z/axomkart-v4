"""Printable operational notes for returns that have already been posted."""
import re

from html import escape

from app.services.receipt_render import _money, _quantity


def _text(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def _date(value) -> str:
    return _text(value or "—")


def render_return_note(*, note_type: str, number: str, note_date: str, party_label: str,
                       party_name: str, party_details: list, source_label: str, source_number: str,
                       source_date: str, settlement: str, reason: str | None, lines: list[dict], total: int,
                       tax: dict | None = None) -> str:
    if note_type not in ("credit", "debit"):
        raise ValueError("note_type must be credit or debit")
    title = "OPERATIONAL CREDIT NOTE" if note_type == "credit" else "OPERATIONAL DEBIT NOTE"
    if tax is not None:          # a GST credit note for a sale billed under the GST rules
        title = "CREDIT NOTE"
    show_rate = any(line.get("rate_text") for line in lines)
    rows, totals = [], {key: 0 for key in ("taxable", "cgst", "sgst", "igst")}
    for line in lines:
        for key in totals:
            totals[key] += int(line.get(key) or 0)
        unit = _text(line.get("unit") or "")
        quantity = _quantity(line.get("qty_milli") or 0) + (" " + unit if unit else "")
        line_total = sum(int(line.get(key) or 0) for key in totals)
        rate_cell = '<td class="amount">' + _text(line.get("rate_text")) + "</td>" if show_rate else ""
        rows.append(
            '<tr><td><b>' + _text(line.get("product") or "Item") + '</b><small>HSN/SAC ' +
            _text(line.get("hsn") or "—") + '</small></td><td class="qty">' + quantity + '</td>' + rate_cell +
            '<td class="amount">' + _money(line.get("taxable")) +
            '</td><td class="amount">' + _money(line.get("cgst")) +
            '</td><td class="amount">' + _money(line.get("sgst")) +
            '</td><td class="amount">' + _money(line.get("igst")) +
            '</td><td class="amount"><b>' + _money(line_total) + '</b></td></tr>'
        )
    party_extra = " · ".join(_text(value) for value in party_details if value)
    template = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>##TITLE## · ##NUMBER##</title>
<style>
@page{size:A5 landscape;margin:10mm}*{box-sizing:border-box}body{margin:0;color:#182230;background:#fff;font:12px Arial,sans-serif}
.toolbar{display:flex;justify-content:center;gap:8px;margin:12px}.toolbar button{padding:8px 16px;cursor:pointer}
main{max-width:190mm;margin:0 auto}.top{display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #24364a;padding-bottom:12px}
h1{font-size:23px;margin:0 0 5px}h2{font-size:16px;margin:0;color:#34495e}.brand{font-size:20px;font-weight:bold}
.meta{display:grid;grid-template-columns:1fr 1fr;gap:8px 24px;padding:14px 0}.meta>div{display:flex;gap:8px}.meta>div>b{min-width:112px}
.party strong{display:block;font-size:14px}.party small{display:block;margin-top:3px;color:#526174}
table{width:100%;border-collapse:collapse;margin-top:14px}th,td{padding:8px 6px;border-bottom:1px solid #c8d0d8;text-align:left}th{font-size:9px;color:#526174}td small{display:block;color:#526174;margin-top:3px}.amount{text-align:right;white-space:nowrap}.qty{white-space:nowrap}
.totals{margin:12px 0 0 auto;width:270px}.totals div{display:flex;justify-content:space-between;padding:3px}.totals .grand{font-size:17px;font-weight:bold;border-top:1px solid #24364a;margin-top:5px;padding-top:8px}
footer{margin-top:18px;padding-top:9px;border-top:1px solid #bdc7d2;font-size:10px;line-height:1.5;color:#455365}
@media print{.toolbar{display:none}main{max-width:none}}
</style></head><body><div class="toolbar"><button type="button" onclick="window.print()">Print</button><button type="button" onclick="window.close()">Close</button></div>
<main><header class="top"><div><div class="brand">AxomKart</div><h2>##TITLE##</h2></div><div><b>Note no.</b> ##NUMBER##<br><b>Date</b> ##DATE##</div></header>
<section class="meta"><div><b>##PARTY_LABEL##</b><span class="party"><strong>##PARTY_NAME##</strong><small>##PARTY_DETAILS##</small></span></div>
<div><b>##SOURCE_LABEL##</b><span class="party"><strong>##SOURCE_NUMBER##</strong><small>##SOURCE_DATE##</small></span></div>
<div><b>Settlement</b><span>##SETTLEMENT##</span></div><div><b>Reason</b><span>##REASON##</span></div></section>
<table><thead><tr><th>ITEM</th><th>QTY RETURNED</th>##RATE_HEAD##<th class="amount">TAXABLE</th><th class="amount">CGST</th><th class="amount">SGST</th><th class="amount">IGST</th><th class="amount">TOTAL</th></tr></thead><tbody>##LINES##</tbody></table>
<section class="totals"><div><span>Taxable</span><b>##TAXABLE##</b></div><div><span>CGST</span><b>##CGST##</b></div><div><span>SGST</span><b>##SGST##</b></div><div><span>IGST</span><b>##IGST##</b></div><div class="grand"><span>Return total</span><b>##TOTAL##</b></div></section>
<footer><b>Operational record only.</b> This note documents a return already recorded in AxomKart. It is not a GST tax document and printing it creates no additional refund, stock movement, or accounting entry.</footer></main></body></html>'''
    values = {
        "TITLE": _text(title), "NUMBER": _text(number), "DATE": _date(note_date),
        "PARTY_LABEL": _text(party_label), "PARTY_NAME": _text(party_name),
        "PARTY_DETAILS": party_extra, "SOURCE_LABEL": _text(source_label),
        "SOURCE_NUMBER": _text(source_number), "SOURCE_DATE": _date(source_date),
        "SETTLEMENT": _text((settlement or "").replace("_", " ").title()),
        "RATE_HEAD": '<th class="amount">RATE</th>' if show_rate else "",
        "REASON": _text(reason or "—"), "LINES": "".join(rows) or ('<tr><td colspan="8">No return lines.</td></tr>' if show_rate else '<tr><td colspan="7">No return lines.</td></tr>'),
        "TAXABLE": _money(totals["taxable"]), "CGST": _money(totals["cgst"]),
        "SGST": _money(totals["sgst"]), "IGST": _money(totals["igst"]), "TOTAL": _money(total),
    }
    if tax is not None:
        supplier = "<br>".join(_text(part) for part in (
            *str(tax["shop_address"] or "").splitlines(), f"GSTIN: {tax['shop_gstin']}",
            f"Place of supply: {tax['place_of_supply']}") if part)
        template = template.replace(
            '<div class="brand">AxomKart</div>', f'<div class="brand">{_text(tax["shop_name"])}</div><div>{supplier}</div>')
        start, end = template.index("<footer>"), template.index("</footer>")
        template = (template[:start] + f"<footer><b>For {_text(tax['shop_name'])}</b><br><br>Authorised Signatory"
                    + template[end:])
    return re.sub(r"##([A-Z_]+)##", lambda match: values.get(match.group(1), match.group(0)), template)
