"""Load a V3 workbook (Product_Master, Suppliers, Customers, Expiry_Tracking, Opening_Balances) into the V4 API.

    python tools\\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --dry-run
    python tools\\import_v3_workbook.py --workbook MyShop.xlsx --as-of 2026-11-01 --user Owner --equity-account 3000
    python tools\\import_v3_workbook.py --workbook MyShop.xlsx --reconcile --user Owner --equity-account 3000

Needs a running API on a database with no items, customers or suppliers (see README). Since M3 the tool logs in: --user is the
name of a user who may post the opening entry, and the PIN is typed at a hidden prompt (never on the command line). The opening
entry is recorded against that logged-in user.
The import is ALL-OR-NOTHING: the whole workbook goes to POST /api/migration/import, which loads the master data and
posts the opening entry in one transaction and checks it against the workbook before committing. If anything is wrong
nothing is saved, the database is unchanged and you simply fix the cause and run again; no database reset is needed.
A workbook whose Opening_Balances figures do not tie to the other sheets is rejected before any write. V4 never posts
an adjustment to force a tie. --equity-account (3000 or 9990) is always your explicit choice; it is not read from the
workbook. --reconcile (read-only) compares the workbook with the opening entry already posted in V4.
"""
import argparse
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import openpyxl

# Units that may be sold in parts (V3 test pack: Kg, g, L, ml take decimals; Dozen takes halves).
FRACTION_UNITS = {"kg", "g", "l", "ml", "dozen"}

SUPPORTED_ACCOUNTS = {"1000": "Cash", "1010": "Bank/UPI", "1100": "Inventory", "1200": "Customer Receivables",
                      "2000": "Supplier Payables", "1201": "Input CGST", "1202": "Input SGST", "1203": "Input IGST",
                      "2100": "Output CGST", "2101": "Output SGST", "2102": "Output IGST", "2200": "GST Payable",
                      "3000": "Owner Capital", "9990": "Opening Balance Suspense"}
GST_INPUT_CODES = {"1201", "1202", "1203"}
GST_CREDIT_CODES = {"2100", "2101", "2102", "2200"}
GST_IMPORT_CODES = GST_INPUT_CODES | GST_CREDIT_CODES
MAX_GST_OPENING_PAISE = 100_000_000_000
MAX_ABS = Decimal("1e12")           # larger than any shop figure; stops 1e999999 style cells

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
    checks: list = field(default_factory=list)         # sheet 1100/1200/2000 against the other sheets
    extra_checks: list = field(default_factory=list)   # cash, bank and the chosen equity account
    sheet_accounts: dict = field(default_factory=dict)  # Opening_Balances: account code -> (debit paise, credit paise)
    equity_account: str = "3000"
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


class BadNumber(ValueError):
    pass


def number(value) -> Decimal:
    if value is None or str(value).strip() == "":
        return Decimal(0)
    if isinstance(value, bool):
        raise BadNumber(value)
    try:
        result = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise BadNumber(value) from exc
    if not result.is_finite() or abs(result) > MAX_ABS:
        raise BadNumber(value)
    return result


def _bad(where: str, value, parsed: Parsed) -> int:
    parsed.errors.append(f"{where}: '{value}' is not a number (no text, no thousands separators)")
    return 0


def to_paise(value, where: str, parsed: Parsed, allow_negative: bool = False) -> int:
    try:
        exact = number(value) * 100
    except BadNumber:
        return _bad(where, value, parsed)
    if exact < 0 and not allow_negative:
        parsed.errors.append(f"{where}: {value} is negative; it must be zero or more")
        return 0
    rounded = int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if exact != rounded:
        parsed.warnings.append(f"{where}: {value} has fractions of a paisa; rounded to {rounded / 100:.2f}")
    return rounded


def to_milli(value, where: str, parsed: Parsed) -> int:
    try:
        exact = number(value) * 1000
    except BadNumber:
        return _bad(where, value, parsed)
    if exact != exact.to_integral_value():
        parsed.errors.append(f"{where}: {value} has more than 3 decimals")
        return 0
    if exact < 0:
        parsed.errors.append(f"{where}: {value} is negative; it must be zero or more")
        return 0
    return int(exact)


def to_bp(value, where: str, parsed: Parsed) -> int:
    try:
        exact = number(value) * 100
    except BadNumber:
        return _bad(where, value, parsed)
    if exact != exact.to_integral_value():
        parsed.errors.append(f"{where}: GST {value}% has more than 2 decimals")
        return 0
    if not 0 <= exact <= 10000:
        parsed.errors.append(f"{where}: GST {value}% must be between 0 and 100")
        return 0
    return int(exact)


def read_sheet(workbook, name: str, required: list[str], parsed: Parsed):
    """Yield one dict per data row, keyed by header text. Stops at the first row whose first column is empty
    (and reports an error if data is hidden below that blank row)."""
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
            hidden = [n for n, later in enumerate(rows, start=number_ + 1) if any(text(c) is not None for c in later)]
            if hidden:
                parsed.errors.append(f"Sheet '{name}': row {number_} is blank but there is data below it (row {hidden[0]}); "
                                     "those rows would be ignored. Delete the blank row.")
            return
        record["_row"] = number_
        yield record


# ---------- parsing ----------
def read_workbook(path: str, equity_account: str = "3000") -> Parsed:
    parsed = Parsed(equity_account=equity_account)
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

    batches, seen_batches = {}, set()
    if "Expiry_Tracking" in workbook.sheetnames:
        for r in read_sheet(workbook, "Expiry_Tracking", ["SKU", "Batch/Lot", "Expiry Date", "Qty"], parsed):
            where, sku, batch, expiry = f"Expiry_Tracking row {r['_row']}", text(r["SKU"]), text(r["Batch/Lot"]), text(r["Expiry Date"])
            if batch is None:
                parsed.errors.append(f"{where}: batch number is missing")
            if expiry is None:
                parsed.errors.append(f"{where}: expiry date is missing")
            else:
                try:
                    date.fromisoformat(expiry)
                except ValueError:
                    parsed.errors.append(f"{where}: '{expiry}' is not a valid date (use YYYY-MM-DD)")
            if (sku, batch) in seen_batches:
                parsed.errors.append(f"{where}: duplicate batch {batch} for {sku}")
            seen_batches.add((sku, batch))
            qty = to_milli(r["Qty"], where, parsed)
            if qty <= 0 and not any(where in e for e in parsed.errors):
                parsed.errors.append(f"{where}: quantity must be positive")
            batches.setdefault(sku, []).append({"batch_no": batch, "expiry_date": expiry, "qty_milli": qty, "_row": r["_row"]})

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
                lines = [{"sku": sku, "qty_milli": b["qty_milli"], "batch_no": b["batch_no"], "expiry_date": b["expiry_date"]}
                         for b in batch_list]
            else:
                if batch_list:
                    parsed.warnings.append(
                        f"{sku}: batch quantities total {sum(b['qty_milli'] for b in batch_list) / 1000:g} but opening "
                        f"stock is {opening_qty / 1000:g}; stock loaded without batches. Follow-up required: it is tracked stock with no batch, "
                        "so after the import move it into batches with a batch_assign stock adjustment (C5) before it is sold or expires")
                lines = [{"sku": sku, "qty_milli": opening_qty, "batch_no": None, "expiry_date": None}]
            for line in lines:
                if not item["allow_fraction"] and line["qty_milli"] % 1000:
                    parsed.errors.append(f"{where}: unit {unit} only takes whole units; stock {line['qty_milli'] / 1000:g} is not a whole number")
            parsed.stock_lines.extend(lines)

    for sku, batch_list in batches.items():
        if sku not in {i["sku"] for i in parsed.items}:
            for b in batch_list:
                parsed.errors.append(f"Expiry_Tracking row {b['_row']}: SKU {sku} is not in Product_Master")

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
    """Every figure on the Opening_Balances sheet is read and must tie to what V4 will post. Cash and bank are loaded from
    the sheet (debit column only); stock, receivables and payables are worked out from the other sheets and the sheet
    must agree; the selected equity account must equal the balancing figure. A difference is an ERROR that stops the
    import before anything is written: V4 does not post adjustments to force a tie."""
    if "Opening_Balances" not in workbook.sheetnames:
        parsed.errors.append("Sheet 'Opening_Balances' is missing: the opening figures cannot be reconciled")
        return
    sheet = {}
    for r in read_sheet(workbook, "Opening_Balances", ["Account Code", "Opening Debit", "Opening Credit"], parsed):
        code = text(r["Account Code"])
        where = f"Opening_Balances row {r['_row']} ({code})"
        if code in GST_IMPORT_CODES and (r["Opening Debit"] is None or str(r["Opening Debit"]).strip() == "" or
                                        r["Opening Credit"] is None or str(r["Opening Credit"]).strip() == ""):
            parsed.errors.append(f"{where}: GST debit and credit cells cannot be blank; both must contain an explicit number (use 0 for zero).")
        figures = (to_paise(r["Opening Debit"], where, parsed), to_paise(r["Opening Credit"], where, parsed))
        if code in GST_IMPORT_CODES and max(figures) > MAX_GST_OPENING_PAISE:
            parsed.errors.append(f"{where}: GST opening amount exceeds the {MAX_GST_OPENING_PAISE} paise per-account limit.")
        if code in sheet:
            parsed.errors.append(f"{where}: account {code} appears twice; keep one row per account")
            continue
        sheet[code] = figures
    parsed.sheet_accounts = sheet
    equity = parsed.equity_account
    parsed.cash = sheet.get("1000", (0, 0))[0]
    parsed.bank = sheet.get("1010", (0, 0))[0]
    rec = [c["opening_balance"] for c in parsed.customers]
    pay = [s["opening_balance"] for s in parsed.suppliers]
    inventory = stock_value(parsed)
    worked = {
        "1100": (inventory, 0),
        "1200": (sum(max(b, 0) for b in rec), sum(max(-b, 0) for b in rec)),
        "2000": (sum(max(-b, 0) for b in pay), sum(max(b, 0) for b in pay)),
    }
    gst_present = GST_IMPORT_CODES & set(sheet)
    gst_nonzero = any(sheet.get(code, (0, 0)) != (0, 0) for code in GST_IMPORT_CODES)
    gst_complete = gst_present == GST_IMPORT_CODES
    if gst_nonzero and not gst_complete:
        missing = ", ".join(sorted(GST_IMPORT_CODES - gst_present))
        parsed.errors.append("GST opening position is incomplete; add every GST account row, including explicit zero balances, "
                             f"before importing nonzero GST balances. Missing: {missing}.")
    elif not gst_complete:
        parsed.warnings.append("GST opening position is unresolved: the workbook does not list every GST account, including explicit zero rows. "
                               "V4 will not treat the missing rows as verified zero, and GST settlement will remain blocked.")
    balancing = parsed.cash + parsed.bank + inventory + worked["1200"][0] + worked["2000"][0] - worked["1200"][1] - worked["2000"][1]
    loaded = {"1000": (parsed.cash, 0), "1010": (parsed.bank, 0), equity: (max(-balancing, 0), max(balancing, 0))}

    if gst_complete:
        gst_net = 0
        for code in sorted(GST_INPUT_CODES):
            figures = (sheet[code][0], 0)
            loaded[code] = figures
            gst_net += figures[0]
        for code in sorted(GST_CREDIT_CODES):
            figures = (0, sheet[code][1])
            loaded[code] = figures
            gst_net -= figures[1]
        balancing += gst_net
        loaded[equity] = (max(-balancing, 0), max(balancing, 0))

    def check(code, expected, target, correction):
        name, got = SUPPORTED_ACCOUNTS[code], sheet.get(code, (0, 0))
        ok = got == expected
        line = (f"{name} ({code}): sheet Dr {got[0] / 100:.2f} Cr {got[1] / 100:.2f}, "
                f"{correction[0]} Dr {expected[0] / 100:.2f} Cr {expected[1] / 100:.2f} -> {'OK' if ok else 'DIFFERENT'}")
        target.append(line)
        if not ok:
            parsed.errors.append(f"{line}. Correct {correction[1]}; V4 does not post adjustments to force a tie.")

    for code in ("1100", "1200", "2000"):
        check(code, worked[code], parsed.checks, ("worked out", "the Opening_Balances row or the other sheets"))
    if gst_complete:
        for code in sorted(GST_IMPORT_CODES):
            check(code, loaded[code], parsed.checks, ("V4 loads", "the corresponding Opening_Balances GST account row"))
    check("1000", loaded["1000"], parsed.extra_checks, ("V4 loads", "the Opening_Balances cash row (debit column only; no credit cash)"))
    check("1010", loaded["1010"], parsed.extra_checks, ("V4 loads", "the Opening_Balances bank row (debit column only; no credit bank)"))
    check(equity, loaded[equity], parsed.extra_checks,
          ("balancing figure", f"the Opening_Balances row for {equity} (it must equal assets minus liabilities)"))
    for code, (debit, credit) in sheet.items():
        if code not in loaded and code not in worked and code not in GST_IMPORT_CODES and (debit or credit):
            parsed.errors.append(f"Opening_Balances: account {code} has Dr {debit / 100:.2f} Cr {credit / 100:.2f} but V4's opening entry "
                                 f"posts only cash, bank, inventory, receivables, payables, GST accounts and equity account {equity}. "
                                 "Remove it from the sheet or record it as a normal transaction after the opening.")


# ---------- loading ----------
def line_value(qty_milli: int, cost_paise: int) -> int:
    """Value of one stock line in paise, half-up (same rule as V4's opening entry)."""
    return (qty_milli * cost_paise * 2 + 1000) // 2000


def accounts_payload(parsed: Parsed) -> list:
    return [{"code": code, "debit": debit, "credit": credit} for code, (debit, credit) in parsed.sheet_accounts.items()]


def build_payload(parsed: Parsed, as_of: str, equity_account: str = "3000", user_id: int | None = None) -> dict:
    """The one request body for POST /api/migration/import: plain JSON, integers only (paise and milli-units).
    The API never accepts a user id (it uses the logged-in user); user_id exists only for service-level callers."""
    body = {
        "as_of": as_of, "equity_account": equity_account, "cash": parsed.cash, "bank": parsed.bank,
        "workbook": {"accounts": accounts_payload(parsed)},
        "suppliers": [dict(s) for s in parsed.suppliers],
        "customers": [{**{k: v for k, v in c.items() if not k.startswith("_")}, "active": c["_active"]} for c in parsed.customers],
        "items": [{**{k: v for k, v in i.items() if not k.startswith("_")}, "supplier_code": i["_supplier"],
                   "base_sku": i["_base_sku"], "barcode": i["_barcode"], "active": i["_active"]} for i in parsed.items],
        "stock_lines": [dict(l) for l in parsed.stock_lines],
    }
    if user_id is not None:
        body["user_id"] = user_id
    return body


def reconcile_payload(parsed: Parsed, equity_account: str | None = None) -> dict:
    """What the read-only report compares with the posted opening entry: sheet figures and the per-party / per-item lists."""
    cost = {i["sku"]: i["cost_price"] for i in parsed.items}
    items: dict = {}
    for line in parsed.stock_lines:
        row = items.setdefault(line["sku"], {"sku": line["sku"], "qty_milli": 0, "value": 0})
        row["qty_milli"] += line["qty_milli"]
        row["value"] += line_value(line["qty_milli"], cost[line["sku"]])
    return {"equity_account": equity_account or parsed.equity_account, "accounts": accounts_payload(parsed),
            "customers": [{"code": c["code"], "balance": c["opening_balance"]} for c in parsed.customers],
            "suppliers": [{"code": s["code"], "balance": s["opening_balance"]} for s in parsed.suppliers],
            "items": list(items.values())}


def _failure(response) -> str:
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    if isinstance(detail, dict) and detail.get("problems"):
        return f"HTTP {response.status_code}: {detail.get('message', '')}\n" + "\n".join(f"  - {p}" for p in detail["problems"])
    return f"HTTP {response.status_code} {detail if detail is not None else response.text}"


def call(client, method: str, url: str, what: str, **kwargs):
    response = client.request(method, url, **kwargs)
    if response.status_code >= 300:
        raise ImportProblem(f"{what}: {_failure(response)}")
    return response.json()


def run_import(client, parsed: Parsed, as_of: str, equity_account: str = "3000", log=print) -> dict:
    """One atomic request. Returns the opening-entry result (inventory, receivables, payables, equity_credit, ...)."""
    result = call(client, "POST", "/api/migration/import", "Import", json=build_payload(parsed, as_of, equity_account))
    log(f"imported: {result['counts']}")
    log(f"opening entry posted: {result['opening']}")
    for line in format_report(result["report"]):
        log(line)
    return result["opening"]


def reconcile(client, parsed: Parsed, equity_account: str | None = None) -> dict:
    """Read-only: compare the workbook figures with the opening entry already posted in V4."""
    return call(client, "POST", "/api/reconciliation/opening", "Reconciliation", json=reconcile_payload(parsed, equity_account))


def format_report(report: dict) -> list[str]:
    def rs(paise):
        return "-" if paise is None else f"{paise / 100:,.2f}"
    lines = []
    gst = report.get("gst_opening")
    if gst:
        state = "UNRESOLVED" if gst.get("status") != "verified" else "VERIFIED"
        comparison = "not compared" if not gst.get("compared") else "compared"
        lines.append(f"  GST opening position: {state} ({comparison})")
    for r in report.get("accounts", []):
        state = "not compared" if r["ok"] is None else ("OK" if r["ok"] else "DIFFERENT")
        lines.append(f"  {r['account']:<5}{r['name']:<26} workbook Dr {rs(r['workbook_debit'])} Cr {rs(r['workbook_credit'])} | "
                     f"V4 opening Dr {rs(r['v4_debit'])} Cr {rs(r['v4_credit'])} | {state}")
    for p in report.get("problems", []):
        lines.append(f"  PROBLEM: {p}")
    for warning in report.get("warnings", []):
        lines.append(f"  WARNING: {warning}")
    current = (report.get("current_position") or {}).get("accounts", [])
    if current:
        lines.append("  Current ledger balances (information only, not compared with opening): " +
                     ", ".join(f"{a['account']} {rs(a['net'])}" for a in current))
    if report.get("ok"):
        result = "all compared figures tie" if report.get("complete", True) else "compared figures tie; GST opening unresolved, so not all figures were compared"
    else:
        result = "DIFFERENCES FOUND"
    lines.append("  Result: " + result)
    return lines


def reconciliation_exit_code(report: dict) -> int:
    """0 means complete and matching, 3 means a mismatch, 4 means some figures were not compared."""
    if not report.get("ok"):
        return 3
    if not report.get("complete", True):
        return 4
    return 0


def summary(parsed: Parsed) -> str:
    return (f"{len(parsed.suppliers)} suppliers, {len(parsed.customers)} customers, {len(parsed.items)} items, "
            f"{len(parsed.stock_lines)} opening stock lines worth Rs {stock_value(parsed) / 100:,.2f}; "
            f"cash Rs {parsed.cash / 100:,.2f}, bank Rs {parsed.bank / 100:,.2f}")


def log_in(client, name: str, pin: str) -> None:
    """Log in through the real API; the session cookie stays in the client. The PIN is never printed or stored."""
    response = client.request("POST", "/api/auth/login", json={"name": name, "pin": pin})
    if response.status_code >= 300:
        raise ImportProblem(f"Login failed: {_failure(response)}")


def main(argv=None, pin_reader=None) -> int:
    if pin_reader is None:
        import getpass
        pin_reader = getpass.getpass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workbook", required=True)
    ap.add_argument("--as-of", help="opening date, YYYY-MM-DD (needed to import)")
    ap.add_argument("--user", help="name of the user to log in as (needed to import or reconcile); the PIN is asked for at a hidden prompt")
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--equity-account", choices=["3000", "9990"], default="3000",
                    help="account that takes the balancing figure; always your explicit choice")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="read and check the workbook; change nothing")
    mode.add_argument("--reconcile", action="store_true",
                      help="read-only: compare the workbook with the opening entry already posted in V4")
    args = ap.parse_args(argv)
    if not args.dry_run and not args.user:
        ap.error("--user is required to import or reconcile")
    if not (args.dry_run or args.reconcile) and not args.as_of:
        ap.error("--as-of is required to import")
    if args.as_of:
        date.fromisoformat(args.as_of)

    parsed = read_workbook(args.workbook, equity_account=args.equity_account)
    print(summary(parsed))
    for line in parsed.checks + parsed.extra_checks:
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

    with httpx.Client(base_url=args.api, timeout=60, headers={"X-AxomKart-Request": "1"}) as client:
        try:
            log_in(client, args.user, pin_reader(f"PIN for {args.user} (hidden): "))
        except ImportProblem as exc:
            print("STOPPED:", exc)
            return 2
        if args.reconcile:
            try:
                report = reconcile(client, parsed)
            except ImportProblem as exc:
                print("STOPPED:", exc)
                return 2
            print("\n".join(format_report(report)))
            return reconciliation_exit_code(report)
        try:
            run_import(client, parsed, args.as_of, args.equity_account)
        except ImportProblem as exc:
            print("STOPPED:", exc)
            print("Nothing was saved: the import is all-or-nothing, so the database is unchanged. Fix the cause and run again.")
            return 2
    print("Done. Run with --reconcile or open GET /api/reconciliation/opening to see the report again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
