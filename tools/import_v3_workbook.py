"""Load a V3 workbook (Product_Master, Suppliers, Customers, Expiry_Tracking, Opening_Balances) into the V4 API.

    python tools\\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user-id 1 --dry-run
    python tools\\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user-id 1

Needs a running API on an EMPTY database (see README) and an existing owner user. The import is NOT atomic: if it stops
half way, delete backend\\data\\axomkart.db*, run the Alembic upgrade again and re-run. Nothing is posted to the books
until the very last step (the opening entry); inactive items and customers are deactivated after it.
"""
import argparse
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

import openpyxl

# Units that may be sold in parts (V3 test pack: Kg, g, L, ml take decimals; Dozen takes halves).
FRACTION_UNITS = {"kg", "g", "l", "ml", "dozen"}

PRODUCT_HEADERS = ["SKU", "Product Name", "Unit", "Purchase Price", "Selling Price"]
SUPPLIER_HEADERS = ["Supplier ID", "Supplier Name"]
CUSTOMER_HEADERS = ["Customer ID", "Customer Name"]


class ImportProblem(Exception):
    pass


@dataclass
class Parsed:
    suppliers: list = field(default_factory=list)
    customers: list = field(default_factory=list)
    items: list = field(default_factory=list)          # each has "_supplier", "_base_sku", "_active", "_barcode"
    stock_lines: list = field(default_factory=list)    # {"sku", "qty_milli", "batch_no", "expiry_date"}
    cash: int = 0
    bank: int = 0
    checks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)


# ---------- cell helpers ----------
def text(value):
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))      # a phone or barcode typed as a number
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    value = str(value).strip()
    return value or None


def number(value) -> Decimal:
    if value is None or str(value).strip() == "":
        return Decimal(0)
    return Decimal(str(value).strip())


def to_paise(value, where: str, parsed: Parsed) -> int:
    exact = number(value) * 100
    rounded = int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if exact != rounded:
        parsed.warnings.append(f"{where}: {value} has fractions of a paisa; rounded to {rounded / 100:.2f}")
    return rounded


def to_milli(value, where: str, parsed: Parsed) -> int:
    exact = number(value) * 1000
    if exact != exact.to_integral_value():
        parsed.errors.append(f"{where}: {value} has more than 3 decimals")
        return 0
    return int(exact)


def to_bp(value, where: str, parsed: Parsed) -> int:
    exact = number(value) * 100
    if exact != exact.to_integral_value():
        parsed.errors.append(f"{where}: GST {value}% has more than 2 decimals")
        return 0
    return int(exact)


def read_sheet(workbook, name: str, required: list[str], parsed: Parsed):
    """Yield one dict per data row, keyed by header text. Stops at the first row whose first column is empty."""
    if name not in workbook.sheetnames:
        parsed.errors.append(f"Sheet '{name}' is missing")
        return
    rows = workbook[name].iter_rows(values_only=True)
    headers = [text(h) for h in next(rows, [])]
    missing = [h for h in required if h not in headers]
    if missing:
        parsed.errors.append(f"Sheet '{name}' has no column(s): {', '.join(missing)}")
        return
    for number_, row in enumerate(rows, start=2):
        record = dict(zip(headers, row))
        if text(record.get(required[0])) is None:
            return
        record["_row"] = number_
        yield record


# ---------- parsing ----------
def read_workbook(path: str) -> Parsed:
    parsed = Parsed()
    workbook = openpyxl.load_workbook(path, data_only=True)

    for r in read_sheet(workbook, "Suppliers", SUPPLIER_HEADERS, parsed):
        parsed.suppliers.append({
            "code": text(r["Supplier ID"]), "name": text(r["Supplier Name"]), "phone": text(r.get("Phone")),
            "gstin": text(r.get("GSTIN")), "address": text(r.get("Address")),
            "state_code": text(r.get("State Code (GST)")),
            "opening_balance": to_paise(r.get("Opening Balance"), f"Suppliers row {r['_row']}", parsed),
        })

    for r in read_sheet(workbook, "Customers", CUSTOMER_HEADERS, parsed):
        parsed.customers.append({
            "code": text(r["Customer ID"]), "name": text(r["Customer Name"]), "phone": text(r.get("Phone")),
            "gstin": text(r.get("GSTIN")), "address": text(r.get("Address")),
            "opening_balance": to_paise(r.get("Opening Balance"), f"Customers row {r['_row']}", parsed),
            "created_at": text(r.get("Created On")), "notes": text(r.get("Notes")),
            "_active": (text(r.get("Status")) or "").lower() != "inactive",
        })

    batches = {}
    for r in read_sheet(workbook, "Expiry_Tracking", ["SKU", "Batch/Lot", "Expiry Date", "Qty"], parsed) \
            if "Expiry_Tracking" in workbook.sheetnames else []:
        batches.setdefault(text(r["SKU"]), []).append(
            {"batch_no": text(r["Batch/Lot"]), "expiry_date": text(r["Expiry Date"]),
             "qty_milli": to_milli(r["Qty"], f"Expiry_Tracking row {r['_row']}", parsed)})

    for r in read_sheet(workbook, "Product_Master", PRODUCT_HEADERS, parsed):
        where = f"Product_Master row {r['_row']} ({text(r['SKU'])})"
        sku = text(r["SKU"])
        unit = text(r["Unit"])
        base_sku = text(r.get("Base SKU (this is a pack of)"))
        item = {
            "sku": sku, "name": text(r["Product Name"]), "unit": unit,
            "category": text(r.get("Category")), "brand": text(r.get("Brand")),
            "allow_fraction": 1 if (unit or "").lower() in FRACTION_UNITS else 0,
            "cost_price": to_paise(r["Purchase Price"], where, parsed),
            "sell_price": to_paise(r["Selling Price"], where, parsed),
            "gst_rate_bp": to_bp(r.get("GST %"), where, parsed),
            "hsn": text(r.get("HSN/SAC")),
            "reorder_level_milli": to_milli(r.get("Reorder Level"), where, parsed),
            "track_expiry": 1 if sku in batches else 0,
            "base_units_milli": to_milli(r.get("Base units in 1 pack"), where, parsed) if base_sku else None,
            "_supplier": text(r.get("Supplier")), "_base_sku": base_sku,
            "_active": (text(r.get("Active")) or "yes").lower() != "no", "_barcode": text(r.get("Barcode")),
        }
        parsed.items.append(item)

        opening_qty = to_milli(r.get("Opening Stock"), where, parsed)
        if opening_qty and base_sku:
            parsed.errors.append(f"{where}: a pack cannot hold opening stock; enter it on {base_sku}")
        elif opening_qty:
            batch_list = batches.get(sku)
            if batch_list and sum(b["qty_milli"] for b in batch_list) == opening_qty:
                for b in batch_list:
                    parsed.stock_lines.append({"sku": sku, **b})
            else:
                if batch_list:
                    parsed.warnings.append(
                        f"{sku}: batch quantities total {sum(b['qty_milli'] for b in batch_list) / 1000:g} but opening "
                        f"stock is {opening_qty / 1000:g}; stock loaded without batches")
                parsed.stock_lines.append({"sku": sku, "qty_milli": opening_qty, "batch_no": None, "expiry_date": None})

    validate(parsed)
    read_opening_balances(workbook, parsed)
    return parsed


def validate(parsed: Parsed) -> None:
    def duplicates(values):
        seen, dup = set(), set()
        for v in values:
            (dup if v in seen else seen).add(v)
        return sorted(dup)

    for label, values in (("supplier code", [s["code"] for s in parsed.suppliers]),
                          ("customer code", [c["code"] for c in parsed.customers]),
                          ("SKU", [i["sku"] for i in parsed.items]),
                          ("barcode", [i["_barcode"] for i in parsed.items if i["_barcode"]])):
        for d in duplicates(values):
            parsed.errors.append(f"Duplicate {label}: {d}")
    supplier_codes = {s["code"] for s in parsed.suppliers}
    skus = {i["sku"] for i in parsed.items}
    for i in parsed.items:
        if i["_supplier"] and i["_supplier"] not in supplier_codes:
            parsed.errors.append(f"{i['sku']}: supplier {i['_supplier']} is not in the Suppliers sheet")
        if i["_base_sku"] and i["_base_sku"] not in skus:
            parsed.errors.append(f"{i['sku']}: base SKU {i['_base_sku']} is not in Product_Master")
        if i["_base_sku"]:
            base = next((b for b in parsed.items if b["sku"] == i["_base_sku"]), None)
            if base and base["_base_sku"]:
                parsed.errors.append(f"{i['sku']}: base {i['_base_sku']} is itself a pack (packs of packs are not allowed)")
            if base and not base["_active"] and i["_active"]:
                parsed.errors.append(f"{base['sku']}: inactive base cannot have active pack {i['sku']}; deactivate the pack or activate the base")
        if i["_base_sku"] and not i["base_units_milli"]:
            parsed.errors.append(f"{i['sku']}: pack has no 'Base units in 1 pack'")
        if not i["name"] or not i["unit"]:
            parsed.errors.append(f"{i['sku']}: name and unit are required")


def stock_value(parsed: Parsed) -> int:
    cost = {i["sku"]: i["cost_price"] for i in parsed.items}
    return sum((line["qty_milli"] * cost[line["sku"]] * 2 + 1000) // 2000 for line in parsed.stock_lines)


def read_opening_balances(workbook, parsed: Parsed) -> None:
    """Cash and bank come from the Opening_Balances sheet; stock, receivables and payables are worked out from the
    other sheets and only CHECKED against the sheet (a mismatch is a warning, never silently changed)."""
    if "Opening_Balances" not in workbook.sheetnames:
        parsed.warnings.append("No Opening_Balances sheet: cash and bank start at 0")
        return
    sheet = {}
    for r in read_sheet(workbook, "Opening_Balances", ["Account Code", "Opening Debit", "Opening Credit"], parsed):
        sheet[text(r["Account Code"])] = (to_paise(r["Opening Debit"], "Opening_Balances", parsed),
                                          to_paise(r["Opening Credit"], "Opening_Balances", parsed))
    parsed.cash = sheet.get("1000", (0, 0))[0]
    parsed.bank = sheet.get("1010", (0, 0))[0]
    computed = {
        "1100": ("Inventory", stock_value(parsed), 0),
        "1200": ("Customer Receivables", sum(max(c["opening_balance"], 0) for c in parsed.customers),
                 sum(max(-c["opening_balance"], 0) for c in parsed.customers)),
        "2000": ("Supplier Payables", sum(max(-s["opening_balance"], 0) for s in parsed.suppliers),
                 sum(max(s["opening_balance"], 0) for s in parsed.suppliers)),
    }
    for code, (name, debit, credit) in computed.items():
        if code in sheet:
            ok = sheet[code] == (debit, credit)
            parsed.checks.append(f"{name} ({code}): sheet Dr {sheet[code][0] / 100:.2f} Cr {sheet[code][1] / 100:.2f}, "
                                 f"worked out Dr {debit / 100:.2f} Cr {credit / 100:.2f} -> {'OK' if ok else 'DIFFERENT'}")
            if not ok:
                parsed.warnings.append(f"{name} on the Opening_Balances sheet differs from the other sheets; the other sheets are used")


# ---------- loading ----------
def call(client, method: str, url: str, what: str, **kwargs):
    response = client.request(method, url, **kwargs)
    if response.status_code >= 300:
        raise ImportProblem(f"{what}: HTTP {response.status_code} {response.text}")
    return response.json()


def run_import(client, parsed: Parsed, as_of: str, user_id: int, equity_account: str = "3000", log=print) -> dict:
    supplier_ids, customer_ids, item_ids = {}, {}, {}
    for s in parsed.suppliers:
        supplier_ids[s["code"]] = call(client, "POST", "/api/suppliers", f"Supplier {s['code']}", json=s)["id"]
    log(f"suppliers: {len(supplier_ids)}")
    for c in parsed.customers:
        body = {k: v for k, v in c.items() if not k.startswith("_")}
        customer_ids[c["code"]] = call(client, "POST", "/api/customers", f"Customer {c['code']}", json=body)["id"]
    log(f"customers: {len(customer_ids)}")

    # Base items first, then packs (a pack needs its base item's id).
    for item in sorted(parsed.items, key=lambda i: i["_base_sku"] is not None):
        body = {k: v for k, v in item.items() if not k.startswith("_") and v is not None}
        if item["_supplier"]:
            body["default_supplier_id"] = supplier_ids[item["_supplier"]]
        if item["_base_sku"]:
            body["base_item_id"] = item_ids[item["_base_sku"]]
        item_ids[item["sku"]] = call(client, "POST", "/api/items", f"Item {item['sku']}", json=body)["id"]
        if item["_barcode"]:
            call(client, "POST", f"/api/items/{item_ids[item['sku']]}/barcodes", f"Barcode of {item['sku']}",
                 json={"barcode": item["_barcode"]})
    log(f"items: {len(item_ids)}")

    lines = [{"item_id": item_ids[l["sku"]], "qty_milli": l["qty_milli"],
              **({"batch_no": l["batch_no"]} if l["batch_no"] else {}),
              **({"expiry_date": l["expiry_date"]} if l["expiry_date"] else {})} for l in parsed.stock_lines]
    result = call(client, "POST", "/api/opening", "Opening entry", json={
        "as_of": as_of, "user_id": user_id, "cash": parsed.cash, "bank": parsed.bank,
        "equity_account": equity_account, "lines": lines})
    log(f"opening entry posted: {result}")

    # Deactivate packs before bases so the API's active-pack guard is respected.
    for item in sorted(parsed.items, key=lambda i: i["_base_sku"] is None):
        if not item["_active"]:
            call(client, "POST", f"/api/items/{item_ids[item['sku']]}/deactivate", f"Deactivate {item['sku']}")
    for c in parsed.customers:
        if not c["_active"]:
            call(client, "POST", f"/api/customers/{customer_ids[c['code']]}/deactivate", f"Deactivate {c['code']}")
    return result


def summary(parsed: Parsed) -> str:
    return (f"{len(parsed.suppliers)} suppliers, {len(parsed.customers)} customers, {len(parsed.items)} items, "
            f"{len(parsed.stock_lines)} opening stock lines worth Rs {stock_value(parsed) / 100:,.2f}; "
            f"cash Rs {parsed.cash / 100:,.2f}, bank Rs {parsed.bank / 100:,.2f}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workbook", required=True)
    ap.add_argument("--as-of", required=True, help="opening date, YYYY-MM-DD")
    ap.add_argument("--user-id", type=int, required=True, help="id of the owner user who posts the opening entry")
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--equity-account", choices=["3000", "9990"], default="3000")
    ap.add_argument("--dry-run", action="store_true", help="read and check the workbook; change nothing")
    args = ap.parse_args(argv)
    date.fromisoformat(args.as_of)

    parsed = read_workbook(args.workbook)
    print(summary(parsed))
    for line in parsed.checks:
        print("check:", line)
    for line in parsed.warnings:
        print("WARNING:", line)
    if parsed.errors:
        for line in parsed.errors:
            print("ERROR:", line)
        print("Nothing was loaded. Fix the workbook and run again.")
        return 1
    if args.dry_run:
        print("Dry run finished; nothing was loaded.")
        return 0
    import httpx

    with httpx.Client(base_url=args.api, timeout=60) as client:
        try:
            run_import(client, parsed, args.as_of, args.user_id, args.equity_account)
        except ImportProblem as exc:
            print("STOPPED:", exc)
            print("The import is not atomic. Delete backend\\data\\axomkart.db*, run the Alembic upgrade and start again.")
            return 2
    print("Done. Check GET /api/stock/reconciliation.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
