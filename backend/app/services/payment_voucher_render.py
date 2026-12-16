"""Printable CR/SP payment vouchers for receipts/payments that have already been posted.

This module only formats saved values read from the database. Printing or viewing a
voucher never creates or alters an accounting entry, an allocation, or stock.
"""
import re
from html import escape

from app.services.receipt_render import _money


def _text(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def _identity_block(identity: dict) -> str:
    parts = [_text(identity.get("name") or "AxomKart")]
    for key in ("tagline", "address", "phone"):
        if identity.get(key):
            parts.append(_text(identity[key]))
    return "<br>".join(parts)


def _render(*, title: str, number: str, when: str, party_label: str, party: dict,
            mode: str, amount: int, amount_label: str, allocated_total: int, unallocated: int,
            remaining_label: str, allocations: list[dict], allocation_ref_key: str,
            allocation_ref_label: str, notes: str | None, recorded_by: str | None,
            identity: dict) -> str:
    party_details = " · ".join(
        _text(party.get(key)) for key in ("code", "phone", "address") if party.get(key)
    )
    rows = "".join(
        '<tr><td>' + _text(item.get(allocation_ref_key) or f"#{item.get('bill_id') or item.get('purchase_id') or ''}")
        + '</td><td>' + _text(item.get("allocated_at") or "—")
        + '</td><td class="amount">' + _money(item.get("amount")) + "</td></tr>"
        for item in allocations
    ) or '<tr><td colspan="3">No allocations recorded; the full amount is ' + _text(remaining_label.lower()) + ".</td></tr>"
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
table{width:100%;border-collapse:collapse;margin-top:14px}th,td{padding:8px 6px;border-bottom:1px solid #c8d0d8;text-align:left}th{font-size:9px;color:#526174}.amount{text-align:right;white-space:nowrap}
.totals{margin:12px 0 0 auto;width:270px}.totals div{display:flex;justify-content:space-between;padding:3px}.totals .grand{font-size:17px;font-weight:bold;border-top:1px solid #24364a;margin-top:5px;padding-top:8px}
footer{margin-top:18px;padding-top:9px;border-top:1px solid #bdc7d2;font-size:10px;line-height:1.5;color:#455365}
@media print{.toolbar{display:none}main{max-width:none}}
</style></head><body><div class="toolbar"><button type="button" onclick="window.print()">Print</button><button type="button" onclick="window.close()">Close</button></div>
<main><header class="top"><div><div class="brand">##SHOP##</div><h2>##TITLE##</h2></div><div><b>Voucher no.</b> ##NUMBER##<br><b>Date &amp; time</b> ##WHEN##</div></header>
<section class="meta"><div><b>##PARTY_LABEL##</b><span class="party"><strong>##PARTY_NAME##</strong><small>##PARTY_DETAILS##</small></span></div>
<div><b>Mode</b><span>##MODE##</span></div><div><b>Recorded by</b><span>##RECORDED_BY##</span></div><div><b>Notes</b><span>##NOTES##</span></div></section>
<table><thead><tr><th>##ALLOC_REF_LABEL##</th><th>ALLOCATED AT</th><th class="amount">ALLOCATED AMOUNT</th></tr></thead><tbody>##LINES##</tbody></table>
<section class="totals"><div><span>##AMOUNT_LABEL##</span><b>##AMOUNT##</b></div><div><span>Allocated</span><b>##ALLOCATED##</b></div><div class="grand"><span>##REMAINING_LABEL##</span><b>##REMAINING##</b></div></section>
<footer><b>Operational voucher only.</b> This voucher documents a payment already recorded in AxomKart (##NUMBER##). Printing or reprinting it creates no additional receipt, payment, allocation, or accounting entry. Amounts shown are as recorded; re-verify allocation balances in the party ledger.</footer></main></body></html>'''
    values = {
        "TITLE": _text(title), "NUMBER": _text(number), "WHEN": _text(when or "—"),
        "SHOP": _identity_block(identity),
        "PARTY_LABEL": _text(party_label), "PARTY_NAME": _text(party.get("name") or party_label),
        "PARTY_DETAILS": party_details, "MODE": _text((mode or "").title()),
        "RECORDED_BY": _text(recorded_by or "—"), "NOTES": _text(notes or "—"),
        "ALLOC_REF_LABEL": _text(allocation_ref_label), "LINES": rows,
        "AMOUNT_LABEL": _text(amount_label), "AMOUNT": _money(amount), "ALLOCATED": _money(allocated_total),
        "REMAINING_LABEL": _text(remaining_label), "REMAINING": _money(unallocated),
    }
    return re.sub(r"##([A-Z_]+)##", lambda match: values.get(match.group(1), match.group(0)), template)


def render_customer_receipt_voucher(receipt: dict, identity: dict) -> str:
    allocated = sum(int(item.get("amount") or 0) for item in receipt.get("allocations") or [])
    return _render(
        title="CUSTOMER RECEIPT VOUCHER", number=receipt["receipt_no"], when=receipt.get("received_at"),
        party_label="Customer", party=receipt.get("party") or {}, mode=receipt.get("mode") or "",
        amount=int(receipt.get("amount") or 0), amount_label="Amount received", allocated_total=allocated,
        unallocated=int(receipt.get("unallocated") or 0), remaining_label="On account (unallocated)",
        allocations=receipt.get("allocations") or [], allocation_ref_key="bill_ref",
        allocation_ref_label="BILL ALLOCATED TO", notes=receipt.get("notes"),
        recorded_by=receipt.get("recorded_by"), identity=identity,
    )


def render_supplier_payment_voucher(payment: dict, identity: dict) -> str:
    allocated = sum(int(item.get("amount") or 0) for item in payment.get("allocations") or [])
    return _render(
        title="SUPPLIER PAYMENT VOUCHER", number=payment["payment_no"], when=payment.get("paid_at"),
        party_label="Supplier", party=payment.get("party") or {}, mode=payment.get("mode") or "",
        amount=int(payment.get("amount") or 0), amount_label="Amount paid", allocated_total=allocated,
        unallocated=int(payment.get("unallocated") or 0), remaining_label="Unallocated balance",
        allocations=payment.get("allocations") or [], allocation_ref_key="purchase_ref",
        allocation_ref_label="SUPPLIER BILL ALLOCATED TO", notes=payment.get("notes"),
        recorded_by=payment.get("recorded_by"), identity=identity,
    )
