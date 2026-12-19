"""All-or-nothing V3 workbook import (prompt-pack C7).

One call creates suppliers, customers, items, barcodes and the opening entry inside a single BEGIN IMMEDIATE
transaction, then reconciles the posted ledger with the workbook figures before committing. Any failure, including a
mismatch found after posting, rolls everything back, so the database is exactly as it was and the import can simply be
run again. Nothing here touches the existing master-data endpoints; it reuses opening._post_locked unchanged.

Before any write the workbook figures are compared with what V4 would post. A mismatch blocks the import (HTTP 422)
with an explanation of what to correct; there is no override and no adjustment entry.
"""
from app.services import opening, reconciliation
from app.services.errors import ServiceError
from app.services import c6_support
from app.services.ledger import atomic, require_active_user
from app.services.money import div_half_up

ITEM_DEFAULTS = {"allow_fraction": 0, "cost_price": 0, "gst_rate_bp": 0, "reorder_level_milli": 0, "track_expiry": 0}
ITEM_COLUMNS = ("sku", "name", "category", "brand", "unit", "allow_fraction", "cost_price", "sell_price", "gst_rate_bp",
                "hsn", "reorder_level_milli", "track_expiry", "base_units_milli")
GST_INPUT_CODES = {"input_cgst": "1201", "input_sgst": "1202", "input_igst": "1203"}
GST_OUTPUT_CODES = {"output_cgst": "2100", "output_sgst": "2101", "output_igst": "2102"}
GST_PAYABLE_CODE = "2200"
GST_IMPORT_CODES = tuple(GST_INPUT_CODES.values()) + tuple(GST_OUTPUT_CODES.values()) + (GST_PAYABLE_CODE,)


def _dups(values) -> list:
    seen, dup = set(), []
    for v in values:
        if v in seen and v not in dup:
            dup.append(v)
        seen.add(v)
    return dup


def _batch_label(line: dict):
    """Same rule as the opening posting: a line is batched when it carries a batch number or an expiry date."""
    if line.get("batch_no") or line.get("expiry_date"):
        return line.get("batch_no") or "OPENING"
    return None


def validate_payload(body: dict) -> list[str]:
    """Structural checks that need no database. Everything here would otherwise fail halfway through the load."""
    problems = []
    suppliers, customers, items = body.get("suppliers") or [], body.get("customers") or [], body.get("items") or []
    lines = body.get("stock_lines") or []
    problems += [f"Duplicate supplier code {c}." for c in _dups(s["code"] for s in suppliers)]
    problems += [f"Duplicate customer code {c}." for c in _dups(c["code"] for c in customers)]
    problems += [f"Duplicate SKU {s}." for s in _dups(i["sku"] for i in items)]
    problems += [f"Duplicate barcode {b}." for b in _dups(i["barcode"] for i in items if i.get("barcode"))]
    problems += reconciliation.workbook_figures((body.get("workbook") or {}).get("accounts"))[1]
    gst_sheet, _ = reconciliation.workbook_figures((body.get("workbook") or {}).get("accounts"))
    gst_nonzero = any(gst_sheet.get(code, (0, 0)) != (0, 0) for code in GST_IMPORT_CODES)
    gst_present = set(GST_IMPORT_CODES) & set(gst_sheet)
    if gst_nonzero and gst_present != set(GST_IMPORT_CODES):
        missing = ", ".join(sorted(set(GST_IMPORT_CODES) - gst_present))
        problems.append("GST opening position is incomplete; add every GST account row, including explicit zero balances, "
                        f"before importing nonzero GST balances. Missing: {missing}.")
    oversized_gst = [code for code in GST_IMPORT_CODES
                     if any(amount > opening.MAX_GST_OPENING_PAISE for amount in gst_sheet.get(code, (0, 0)))]
    if oversized_gst:
        problems.append(f"GST opening balances exceed {opening.MAX_GST_OPENING_PAISE} paise per account: "
                        + ", ".join(sorted(oversized_gst)) + ".")

    by_sku = {i["sku"]: i for i in items}
    supplier_codes = {s["code"] for s in suppliers}
    for item in items:
        sku = item["sku"]
        if item.get("supplier_code") and item["supplier_code"] not in supplier_codes:
            problems.append(f"Item {sku}: supplier {item['supplier_code']} is not in the supplier list.")
        base_sku, size = item.get("base_sku"), item.get("base_units_milli")
        if base_sku is None:
            if size is not None:
                problems.append(f"Item {sku}: a pack size is set but no base SKU is named.")
            continue
        base = by_sku.get(base_sku)
        if base is None:
            problems.append(f"Pack {sku}: base SKU {base_sku} is not in the item list.")
            continue
        if base.get("base_sku"):
            problems.append(f"Pack {sku}: base {base_sku} is itself a pack (a pack of a pack is not allowed).")
        if not size or size <= 0:
            problems.append(f"Pack {sku}: the pack size (base units per pack) must be greater than zero.")
        if item.get("active", True) and not base.get("active", True):
            problems.append(f"Pack {sku} is active but its base {base_sku} is inactive; an inactive base cannot have an active pack.")

    batches = set()
    for n, line in enumerate(lines, 1):
        sku = line["sku"]
        item = by_sku.get(sku)
        if item is None:
            problems.append(f"Stock line {n}: SKU {sku} is not in the item list.")
            continue
        if item.get("base_sku"):
            problems.append(f"Stock line {n}: {sku} is a pack; opening stock is held on its base item.")
        if line["qty_milli"] <= 0:
            problems.append(f"Stock line {n}: quantity for {sku} must be positive.")
        if not item.get("allow_fraction") and line["qty_milli"] % 1000:
            problems.append(f"Stock line {n}: {sku} ({item['unit']}) does not allow fractions; quantity {line['qty_milli'] / 1000:g} "
                            "is not a whole number.")
        label = _batch_label(line)
        if label is not None:
            if (sku, label) in batches:
                problems.append(f"Stock line {n}: duplicate batch {label} for {sku}.")
            batches.add((sku, label))

    figures = expected_figures(body)
    if not any(figures["totals"].values()) and not any(c["opening_balance"] for c in customers) \
            and not any(s["opening_balance"] for s in suppliers):
        problems.append("Nothing to post: no cash, bank, stock value or party balance in the import.")
    return problems


def expected_figures(body: dict) -> dict:
    """What opening._post_locked will post for this payload, in integer paise (same maths, same rounding)."""
    cost = {i["sku"]: i.get("cost_price", 0) for i in body.get("items") or []}
    cash, bank = body.get("cash", 0), body.get("bank", 0)
    inventory = sum(div_half_up(l["qty_milli"] * cost.get(l["sku"], 0), 1000) for l in body.get("stock_lines") or [] if l["qty_milli"] > 0)
    cust = [c["opening_balance"] for c in body.get("customers") or []]
    supp = [s["opening_balance"] for s in body.get("suppliers") or []]
    rec_dr, rec_cr = sum(max(b, 0) for b in cust), sum(max(-b, 0) for b in cust)
    pay_dr, pay_cr = sum(max(-b, 0) for b in supp), sum(max(b, 0) for b in supp)
    sheet, _ = reconciliation.workbook_figures((body.get("workbook") or {}).get("accounts"))
    gst_opening = {"status": "unresolved"}
    gst_accounts = {}
    if set(GST_IMPORT_CODES).issubset(sheet):
        gst_opening = {"status": "verified"}
        for field, code in GST_INPUT_CODES.items():
            gst_opening[field] = sheet[code][0]
            gst_accounts[code] = (sheet[code][0], 0)
        for field, code in GST_OUTPUT_CODES.items():
            gst_opening[field] = sheet[code][1]
            gst_accounts[code] = (0, sheet[code][1])
        gst_opening["gst_payable"] = sheet[GST_PAYABLE_CODE][1]
        gst_accounts[GST_PAYABLE_CODE] = (0, sheet[GST_PAYABLE_CODE][1])
    elif any(sheet.get(code, (0, 0)) != (0, 0) for code in GST_IMPORT_CODES):
        # validate_payload will reject this partial position before any database write.
        for code in GST_IMPORT_CODES:
            gst_accounts[code] = (0, 0)
    gst_net = sum(debit - credit for debit, credit in gst_accounts.values())
    equity = (cash + bank + inventory + rec_dr + pay_dr) - (rec_cr + pay_cr) + gst_net  # + = credit (capital), - = debit
    accounts = {"1000": (cash, 0), "1010": (bank, 0), "1100": (inventory, 0), "1200": (rec_dr, rec_cr),
                "2000": (pay_dr, pay_cr), **gst_accounts,
                body["equity_account"]: (max(-equity, 0), max(equity, 0))}
    return {"accounts": accounts, "gst_opening": gst_opening,
            "totals": {"cash": cash, "bank": bank, "inventory": inventory, "rec": rec_dr + rec_cr, "pay": pay_dr + pay_cr,
                       "gst": sum(abs(debit) + abs(credit) for debit, credit in gst_accounts.values())}}


def _verification_figures(body: dict) -> dict:
    """The figures the posted ledger must tie to: the workbook sheet plus the per-party and per-item lists being loaded."""
    cost = {i["sku"]: i.get("cost_price", 0) for i in body.get("items") or []}
    per_item: dict = {}
    for line in body.get("stock_lines") or []:
        row = per_item.setdefault(line["sku"], {"sku": line["sku"], "qty_milli": 0, "value": 0})
        row["qty_milli"] += line["qty_milli"]
        row["value"] += div_half_up(line["qty_milli"] * cost.get(line["sku"], 0), 1000)
    return {"equity_account": body["equity_account"], "accounts": body["workbook"]["accounts"],
            "customers": [{"code": c["code"], "balance": c["opening_balance"]} for c in body.get("customers") or []],
            "suppliers": [{"code": s["code"], "balance": s["opening_balance"]} for s in body.get("suppliers") or []],
            "items": list(per_item.values())}


def _preflight(db, body: dict) -> None:
    c6_support.require_role(db, body["user_id"], ("owner", "manager"), "Posting user")
    if opening.is_posted(db):
        raise ServiceError(409, "The opening entry is already posted; the migration import cannot run again on this database.")
    if db.one("SELECT 1 AS x FROM stock_movements LIMIT 1") or db.one("SELECT 1 AS x FROM journal_entries LIMIT 1"):
        raise ServiceError(409, "The opening entry must be the first posting; this database already has stock movements or journal entries.")
    for table in ("items", "customers", "suppliers", "item_barcodes", "item_batches"):
        if db.one(f"SELECT 1 AS x FROM {table} LIMIT 1"):
            raise ServiceError(409, "The migration import needs a database with no items, customers or suppliers yet "
                                    f"({table} already has rows). Nothing was changed.")


def _insert(db, table: str, data: dict) -> int:
    cols = list(data)
    return db.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})", data).lastrowid


def _load_masters(db, body: dict) -> dict:
    supplier_ids = {s["code"]: _insert(db, "suppliers", {k: s.get(k) for k in
                    ("code", "name", "phone", "gstin", "address", "state_code")} | {"opening_balance": s.get("opening_balance", 0)})
                    for s in body.get("suppliers") or []}
    customer_ids = {c["code"]: _insert(db, "customers", {k: c.get(k) for k in
                    ("code", "name", "phone", "gstin", "address", "created_at", "notes")} | {"opening_balance": c.get("opening_balance", 0)})
                    for c in body.get("customers") or []}
    items = body.get("items") or []
    item_ids, barcodes = {}, 0
    for item in [i for i in items if not i.get("base_sku")] + [i for i in items if i.get("base_sku")]:      # bases before packs
        data = {c: item.get(c, ITEM_DEFAULTS.get(c)) for c in ITEM_COLUMNS}
        for key, default in ITEM_DEFAULTS.items():
            if data[key] is None:
                data[key] = default
        data["default_supplier_id"] = supplier_ids.get(item.get("supplier_code"))
        data["base_item_id"] = item_ids.get(item.get("base_sku"))
        item_ids[item["sku"]] = _insert(db, "items", data)
        if item.get("barcode"):
            db.execute("INSERT INTO item_barcodes(barcode, item_id) VALUES (:b, :i)", {"b": item["barcode"], "i": item_ids[item["sku"]]})
            barcodes += 1
    return {"suppliers": supplier_ids, "customers": customer_ids, "items": item_ids, "barcodes": barcodes}


def run(db, body: dict) -> dict:
    problems = validate_payload(body)
    expected = expected_figures(body)
    workbook = {"equity_account": body["equity_account"], "accounts": body["workbook"]["accounts"]}
    rows = reconciliation.compare_accounts(expected["accounts"], workbook)
    problems += [r["explain"] for r in rows if not r["ok"]]
    if problems:
        raise ServiceError(422, {"message": "Nothing was imported: the workbook does not tie to what V4 would post. "
                                            "Correct the workbook and run the import again.",
                                 "problems": problems,
                                 "report": {"ok": False, "compared": True, "accounts": rows, "problems": problems}})

    with atomic(db, immediate=True):
        _preflight(db, body)
        ids = _load_masters(db, body)
        lines = [{"item_id": ids["items"][l["sku"]], "qty_milli": l["qty_milli"], "batch_no": l.get("batch_no"),
                  "expiry_date": l.get("expiry_date")} for l in body.get("stock_lines") or []]
        posted = opening._post_locked(db, {"as_of": body["as_of"], "user_id": body["user_id"], "cash": body.get("cash", 0),
                                           "bank": body.get("bank", 0), "equity_account": body["equity_account"], "lines": lines,
                                           "gst_opening": expected["gst_opening"]})
        report = reconciliation.opening_report(db, _verification_figures(body))
        if not report["ok"]:
            raise ServiceError(500, {"message": "Import rolled back: the posted opening entry does not tie to the workbook.",
                                     "problems": report["problems"]})
        for item in sorted((i for i in body.get("items") or [] if i.get("active") is False), key=lambda i: not i.get("base_sku")):
            db.execute("UPDATE items SET active = 0 WHERE id = :id", {"id": ids["items"][item["sku"]]})     # packs before bases
        for cust in body.get("customers") or []:
            if cust.get("active") is False:
                db.execute("UPDATE customers SET active = 0 WHERE id = :id", {"id": ids["customers"][cust["code"]]})
    return {"ok": True, "opening": posted, "report": report,
            "counts": {"suppliers": len(ids["suppliers"]), "customers": len(ids["customers"]), "items": len(ids["items"]),
                       "stock_lines": len(lines), "barcodes": ids["barcodes"]}}
