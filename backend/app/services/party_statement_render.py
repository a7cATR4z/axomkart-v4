"""Printable party statements (customer/supplier ledgers). Read-only formatting only."""
import re
from html import escape

from app.services.receipt_render import _money


def _text(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def render_party_statement(statement: dict, identity: dict) -> str:
    party = statement.get("party") or {}
    is_customer = statement.get("party_type") == "customer"
    title = "CUSTOMER STATEMENT" if is_customer else "SUPPLIER STATEMENT"
    party_label = "Customer" if is_customer else "Supplier"
    balance_label = "Balance due" if is_customer else "Amount owed"
    neg_label = "Advance / on account" if is_customer else "Advance"

    rows = ['<tr class="opening"><td>' + statement["from_date"] + '</td><td colspan="2">Opening balance</td>'
            '<td class="amount"></td><td class="amount"></td><td class="amount"><b>' + _money(statement["opening_balance"]) + "</b></td></tr>"]
    for entry in statement.get("entries") or []:
        rows.append(
            "<tr><td>" + _text(entry.get("entry_date")) + "</td><td><b>" + _text(entry.get("document_ref") or "—")
            + "</b><small>" + _text(entry.get("journal_no")) + " · " + _text(entry.get("memo")) + "</small></td>"
            + "<td>" + _text(entry.get("source_type")) + '</td><td class="amount">' + _money(entry.get("debit"))
            + '</td><td class="amount">' + _money(entry.get("credit")) + '</td><td class="amount"><b>'
            + _money(entry.get("running_balance")) + "</b></td></tr>"
        )
    if not statement.get("entries"):
        rows.append('<tr><td colspan="6">No entries in this period.</td></tr>')
    rows.append('<tr class="closing"><td>' + statement["to_date"] + '</td><td colspan="2">Closing balance</td>'
                '<td class="amount"></td><td class="amount"></td><td class="amount"><b>' + _money(statement["closing_balance"]) + "</b></td></tr>")

    allocation_rows = "".join(
        "<tr><td>" + _text(item.get("allocated_at")) + "</td><td><b>" + _text(item.get("document_ref") or "—")
        + "</b><small>via " + _text(item.get("payment_ref") or "—") + '</small></td><td class="amount">'
        + _money(item.get("amount")) + "</td></tr>"
        for item in statement.get("allocations") or []
    ) or '<tr><td colspan="3">No allocations recorded in this period.</td></tr>'

    party_details = " · ".join(_text(party.get(key)) for key in ("code", "phone", "address") if party.get(key))
    identity_parts = [_text(identity.get("name") or "AxomKart")]
    for key in ("tagline", "address", "phone"):
        if identity.get(key):
            identity_parts.append(_text(identity[key]))
    check = "Reconciles with the party balance summary" if statement.get("ok") else (
        "Does not reconcile with the party balance summary (difference " + _money(statement.get("difference")) + "); review before relying on this statement"
    )
    template = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>##TITLE## · ##PARTY_NAME##</title>
<style>
@page{size:A4 portrait;margin:12mm}*{box-sizing:border-box}body{margin:0;color:#182230;background:#fff;font:12px Arial,sans-serif}
.toolbar{display:flex;justify-content:center;gap:8px;margin:12px}.toolbar button{padding:8px 16px;cursor:pointer}
main{max-width:190mm;margin:0 auto}.top{display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #24364a;padding-bottom:12px}
h2{font-size:16px;margin:0;color:#34495e}.brand{font-size:20px;font-weight:bold}
.meta{display:grid;grid-template-columns:1fr 1fr;gap:8px 24px;padding:14px 0}.meta>div{display:flex;gap:8px}.meta>div>b{min-width:112px}
.party strong{display:block;font-size:14px}.party small{display:block;margin-top:3px;color:#526174}
table{width:100%;border-collapse:collapse;margin-top:14px}th,td{padding:8px 6px;border-bottom:1px solid #c8d0d8;text-align:left;vertical-align:top}th{font-size:9px;color:#526174}td small{display:block;color:#526174;margin-top:3px}.amount{text-align:right;white-space:nowrap}
.opening,.closing{background:#eef2f6}
.totals{margin:12px 0 0 auto;width:300px}.totals div{display:flex;justify-content:space-between;padding:3px}.totals .grand{font-size:16px;font-weight:bold;border-top:1px solid #24364a;margin-top:5px;padding-top:8px}
footer{margin-top:18px;padding-top:9px;border-top:1px solid #bdc7d2;font-size:10px;line-height:1.5;color:#455365}
@media print{.toolbar{display:none}main{max-width:none}}
</style></head><body><div class="toolbar"><button type="button" onclick="window.print()">Print</button><button type="button" onclick="window.close()">Close</button></div>
<main><header class="top"><div><div class="brand">##SHOP##</div><h2>##TITLE##</h2></div><div><b>Period</b> ##FROM## to ##TO##</div></header>
<section class="meta"><div><b>##PARTY_LABEL##</b><span class="party"><strong>##PARTY_NAME##</strong><small>##PARTY_DETAILS##</small></span></div>
<div><b>Period</b><span>##FROM## to ##TO##</span></div></section>
<table><thead><tr><th>DATE</th><th>DOCUMENT</th><th>SOURCE</th><th class="amount">DEBIT</th><th class="amount">CREDIT</th><th class="amount">RUNNING BALANCE</th></tr></thead><tbody>##ROWS##</tbody></table>
<section class="totals"><div><span>Opening balance</span><b>##OPENING##</b></div><div><span>Total debit in period</span><b>##TDEBIT##</b></div><div><span>Total credit in period</span><b>##TCREDIT##</b></div><div class="grand"><span>Closing balance</span><b>##CLOSING##</b></div></section>
<h3>Allocations in this period (detail only; they do not change the balance above)</h3>
<table><thead><tr><th>DATE</th><th>DOCUMENT SETTLED</th><th class="amount">AMOUNT</th></tr></thead><tbody>##ALLOCATIONS##</tbody></table>
<footer><b>How to read this statement.</b> Running balance is the posted ledger balance on the ##ACCOUNT## control account: ##READING##. Closing balance is the ledger balance at ##TO##; entries after this period are not included. ##CHECK##. This statement is an AxomKart operational record generated from posted entries; printing it creates no accounting entry.</footer></main></body></html>'''
    values = {
        "TITLE": _text(title), "SHOP": "<br>".join(identity_parts),
        "PARTY_LABEL": _text(party_label), "PARTY_NAME": _text(party.get("name") or party_label),
        "PARTY_DETAILS": party_details, "FROM": _text(statement["from_date"]), "TO": _text(statement["to_date"]),
        "ROWS": "".join(rows), "ALLOCATIONS": allocation_rows,
        "OPENING": _money(statement["opening_balance"]), "TDEBIT": _money(statement["total_debit"]),
        "TCREDIT": _money(statement["total_credit"]), "CLOSING": _money(statement["closing_balance"]),
        "ACCOUNT": "1200 Customer Receivables" if is_customer else "2000 Supplier Payables",
        "READING": "debit less credit; positive means due from the customer, negative means an advance/on-account credit"
        if is_customer else "credit less debit; positive means owed to the supplier, negative means an advance",
        "CHECK": _text(check),
    }
    # `balance_label`/`neg_label` document the sign reading for API consumers; keep print text explicit above.
    _ = (balance_label, neg_label)
    return re.sub(r"##([A-Z_]+)##", lambda match: values.get(match.group(1), match.group(0)), template)
