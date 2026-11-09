"""Sales billing core (Module 5): price a bill, take stock out at weighted-average cost, record payments, post the journal.

One call creates and posts a bill inside a single transaction. The database checks that the header equals its lines and
that the payments add up to the net total. Offers, loyalty, returns and voids are not part of this module.
"""
from app.services.errors import ServiceError
from app.services.ledger import atomic, now_ist, post_journal, require_active_user
from app.services.money import div_half_up
from app.services.sales_math import bill_round_off, sale_line_amounts

PAY_ACCOUNT = {"cash": "1000", "upi": "1010", "card": "1010", "other": "1010"}
HEADER_COLUMNS = ("id, invoice_no, bill_at, customer_id, cashier_id, tax_mode, taxable, cgst, sgst, igst, "
                  "round_off, net_total, credit_due, status")
LINE_COLUMNS = ("id, bill_id, line_no, item_id, product, hsn, batch_id, qty_milli, unit_price, discount, taxable, "
                "gst_rate_bp, cgst, sgst, igst, line_total, unit_cost, cogs")


def _yes(value) -> bool:
    return str(value).strip().lower() in ("yes", "true", "1")


def _settings(db) -> dict:
    rows = db.all("SELECT key, value FROM settings WHERE key IN "
                  "('tax_mode_default', 'round_bills_to_rupee', 'round_noncash_too')")
    return {r["key"]: r["value"] for r in rows}


def get_bill(db, bill_id: int) -> dict:
    header = db.one(f"SELECT {HEADER_COLUMNS} FROM bills WHERE id = :id", {"id": bill_id})
    if header is None:
        raise ServiceError(404, "Bill not found")
    returned_qty = (
        "COALESCE((SELECT SUM(srl.qty_milli) FROM sales_return_lines srl "
        "JOIN sales_returns sr ON sr.id=srl.return_id AND sr.status='posted' "
        "WHERE srl.bill_line_id=bl.id),0)"
    )
    header["lines"] = db.all(
        f"SELECT {LINE_COLUMNS}, {returned_qty} AS returned_qty_milli, "
        f"bl.qty_milli - {returned_qty} AS returnable_qty_milli "
        "FROM bill_lines bl WHERE bl.bill_id = :id ORDER BY bl.line_no",
        {"id": bill_id},
    )
    header["payments"] = db.all(
        "SELECT id, mode, amount, ref, tendered, "
        "CASE WHEN tendered IS NULL THEN NULL ELSE tendered - amount END AS change "
        "FROM payments WHERE bill_id = :id ORDER BY id", {"id": bill_id})
    header["change_due"] = sum(p["change"] or 0 for p in header["payments"])
    return header


def list_bills(db, customer_id: int | None, limit: int) -> list[dict]:
    sql, params = f"SELECT {HEADER_COLUMNS} FROM bills", {"limit": limit}
    if customer_id is not None:
        sql += " WHERE customer_id = :c"
        params["c"] = customer_id
    return db.all(sql + " ORDER BY id DESC LIMIT :limit", params)


def _price(db, body: dict) -> dict:
    """Check the references and work out every line and the bill totals. Changes nothing."""
    settings = _settings(db)
    tax_mode = body.get("tax_mode") or settings.get("tax_mode_default") or "inclusive"
    if tax_mode not in ("inclusive", "exclusive"):
        raise ServiceError(400, "Setting tax_mode_default must be inclusive or exclusive")
    if body.get("customer_id") is not None:
        customer = db.one("SELECT active FROM customers WHERE id = :id", {"id": body["customer_id"]})
        if customer is None:
            raise ServiceError(400, "Customer not found")
        if not customer["active"]:
            raise ServiceError(400, "Customer is not active")

    lines = []
    for number, line in enumerate(body["lines"], start=1):
        item = db.one(
            "SELECT i.id, i.sku, i.name, i.active, i.allow_fraction, i.gst_rate_bp, i.hsn, i.sell_price, i.cost_price, "
            "i.base_item_id, i.base_units_milli, b.cost_price AS base_cost_price "
            "FROM items i LEFT JOIN items b ON b.id = i.base_item_id WHERE i.id = :id", {"id": line["item_id"]})
        if item is None:
            raise ServiceError(400, f"Line {number}: item not found")
        if not item["active"]:
            raise ServiceError(400, f"Line {number}: item {item['sku']} is not active")
        if line["qty_milli"] % 1000 != 0 and not item["allow_fraction"]:
            raise ServiceError(400, f"Line {number}: {item['sku']} is sold in whole units only")
        pack = item["base_item_id"] is not None
        stock_qty = line["qty_milli"]
        if pack:
            if (line["qty_milli"] * item["base_units_milli"]) % 1000 != 0:
                raise ServiceError(400, f"Line {number}: {item['sku']} does not divide into whole base units")
            stock_qty = line["qty_milli"] * item["base_units_milli"] // 1000
        price = line["unit_price"] if line.get("unit_price") is not None else item["sell_price"]
        amounts = sale_line_amounts(line["qty_milli"], price, line.get("discount_bp") or 0, item["gst_rate_bp"], tax_mode)
        lines.append({
            "item": item, "item_id": item["id"], "product": item["name"], "hsn": item["hsn"],
            "batch_id": line.get("batch_id"), "qty_milli": line["qty_milli"], "unit_price": price,
            "discount_bp": line.get("discount_bp") or 0, "gst_rate_bp": item["gst_rate_bp"],
            "stock_item_id": item["base_item_id"] if pack else item["id"], "stock_qty": stock_qty, **amounts,
        })

    totals = {k: sum(l[k] for l in lines) for k in ("taxable", "cgst", "sgst", "igst")}
    sum_of_lines = sum(l["line_total"] for l in lines)
    # A bill counts as "cash" when any payment is cash; a preview with no payments assumes cash.
    modes = [p["mode"] for p in body.get("payments") or []]
    is_cash = "cash" in modes if modes else True
    round_it = _yes(settings.get("round_bills_to_rupee")) and (is_cash or _yes(settings.get("round_noncash_too")))
    round_off = bill_round_off(sum_of_lines, round_it)
    return {"tax_mode": tax_mode, "lines": lines, **totals, "sum_of_lines": sum_of_lines,
            "round_off": round_off, "net_total": sum_of_lines + round_off}


def preview(db, body: dict) -> dict:
    """What the screen shows before payment. Nothing is saved."""
    priced = _price(db, body)
    keep = ("item_id", "product", "qty_milli", "unit_price", "discount_bp", "gross", "discount", "taxable",
            "gst_rate_bp", "cgst", "sgst", "line_total")
    priced["lines"] = [{k: l[k] for k in keep} for l in priced["lines"]]
    return priced


def _check_payments(body: dict, priced: dict) -> list[dict]:
    payments = body.get("payments")
    if not payments:
        raise ServiceError(422, "At least one payment is required")
    modes = [p["mode"] for p in payments]
    if len(set(modes)) != len(modes):
        raise ServiceError(422, "Use one payment row per mode")
    for p in payments:
        if p.get("tendered") is not None and (p["mode"] != "cash" or p["tendered"] < p["amount"]):
            raise ServiceError(422, "Tendered applies to cash only and cannot be less than the cash amount")
    paid = sum(p["amount"] for p in payments)
    if paid != priced["net_total"]:
        raise ServiceError(400, f"Payments add up to {paid} paise but the bill net total is {priced['net_total']} paise")
    if "credit" in modes and body.get("customer_id") is None:
        raise ServiceError(400, "A credit payment needs a customer")
    return payments


def _next_invoice_no(db) -> str:
    """The UPDATE takes the write lock first, so two requests cannot get the same number."""
    db.execute("UPDATE settings SET value = CAST(value AS INTEGER) + 1 WHERE key = 'next_invoice_no'")
    row = db.one("SELECT CAST(value AS INTEGER) - 1 AS n FROM settings WHERE key = 'next_invoice_no'")
    if row is None or row["n"] is None:
        raise ServiceError(500, "Setting next_invoice_no is missing")
    return str(row["n"])


def _fallback_unit_cost(item: dict) -> int:
    """Cost per base stock unit when the stock has no usable value (spec 3b rule 10): master price, else 0."""
    if item["base_item_id"] is None:
        return item["cost_price"]
    if item["base_cost_price"]:
        return item["base_cost_price"]
    return div_half_up(item["cost_price"] * 1000, item["base_units_milli"])


def _take_stock(db, line: dict, bill_id: int, moved_at: str, user_id: int, override_by: int | None) -> int:
    """Take the line's stock out at the running weighted-average cost and return the cost (paise)."""
    stock_item, need = line["stock_item_id"], line["stock_qty"]
    row = db.one("SELECT qty_milli, value_paise FROM stock_valuation WHERE item_id = :i", {"i": stock_item})
    on_hand, value = (row["qty_milli"], row["value_paise"]) if row else (0, 0)
    item = line["item"]
    if need > on_hand and override_by is None:
        raise ServiceError(400, f"Insufficient stock for {item['sku']}: {on_hand} on hand, {need} needed (milli-units). "
                                "A manager can override.")
    fallback = _fallback_unit_cost(item)
    if on_hand > 0 and value > 0:
        if need <= on_hand:
            cogs = div_half_up(value * need, on_hand)
        else:  # override: all remaining value, and the excess at the master price
            cogs = value + div_half_up(fallback * (need - on_hand), 1000)
    else:
        cogs = div_half_up(fallback * need, 1000)
    db.execute(
        "INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason, ref_table, "
        "ref_id, user_id, override_by) VALUES (:i, :batch, :at, :qty, :value, 'sale', 'bills', :ref, :user, :ov)",
        {"i": stock_item, "batch": line["batch_id"], "at": moved_at, "qty": -need, "value": -cogs, "ref": bill_id,
         "user": user_id, "ov": override_by if need > on_hand else None})
    return cogs


def _check_batch(db, line: dict, number: int, today: str) -> None:
    if line["batch_id"] is None:
        return
    batch = db.one("SELECT item_id, batch_no, expiry_date FROM item_batches WHERE id = :id", {"id": line["batch_id"]})
    if batch is None or batch["item_id"] != line["stock_item_id"]:
        raise ServiceError(400, f"Line {number}: batch does not belong to this item (batches are kept on the base item)")
    if batch["expiry_date"] and batch["expiry_date"] < today:
        raise ServiceError(400, f"Line {number}: batch {batch['batch_no']} expired on {batch['expiry_date']}")


def create_bill(db, body: dict) -> dict:
    require_active_user(db, body["cashier_id"], "Cashier")
    role = db.one("SELECT role FROM users WHERE id = :id", {"id": body["cashier_id"]})["role"]
    if role == "viewer":
        raise ServiceError(400, "A viewer cannot create bills")
    override_by = body.get("override_by")
    if override_by is not None:
        require_active_user(db, override_by, "Override user")
        if db.one("SELECT role FROM users WHERE id = :id", {"id": override_by})["role"] not in ("manager", "owner"):
            raise ServiceError(400, "Only a manager or owner can override")

    priced = _price(db, body)
    payments = _check_payments(body, priced)
    moved_at = now_ist()
    today = moved_at[:10]
    for number, line in enumerate(priced["lines"], start=1):
        _check_batch(db, line, number, today)
    credit_due = sum(p["amount"] for p in payments if p["mode"] == "credit")

    with atomic(db):
        invoice_no = _next_invoice_no(db)
        bill_id = db.execute(
            "INSERT INTO bills(invoice_no, bill_at, customer_id, cashier_id, tax_mode, taxable, cgst, sgst, igst, "
            "round_off, net_total, credit_due) VALUES (:inv, :at, :cust, :cashier, :mode, :taxable, :cgst, :sgst, "
            ":igst, :ro, :net, :credit)",
            {"inv": invoice_no, "at": moved_at, "cust": body.get("customer_id"), "cashier": body["cashier_id"],
             "mode": priced["tax_mode"], "taxable": priced["taxable"], "cgst": priced["cgst"], "sgst": priced["sgst"],
             "igst": priced["igst"], "ro": priced["round_off"], "net": priced["net_total"], "credit": credit_due},
        ).lastrowid
        total_cogs = 0
        for number, line in enumerate(priced["lines"], start=1):
            cogs = _take_stock(db, line, bill_id, moved_at, body["cashier_id"], override_by)
            total_cogs += cogs
            db.execute(
                "INSERT INTO bill_lines(bill_id, line_no, item_id, product, hsn, batch_id, qty_milli, unit_price, "
                "discount, taxable, gst_rate_bp, cgst, sgst, igst, line_total, unit_cost, cogs) VALUES (:bill, :no, "
                ":item, :product, :hsn, :batch, :qty, :price, :discount, :taxable, :rate, :cgst, :sgst, :igst, "
                ":total, :unit_cost, :cogs)",
                {"bill": bill_id, "no": number, "item": line["item_id"], "product": line["product"], "hsn": line["hsn"],
                 "batch": line["batch_id"], "qty": line["qty_milli"], "price": line["unit_price"],
                 "discount": line["discount"], "taxable": line["taxable"], "rate": line["gst_rate_bp"],
                 "cgst": line["cgst"], "sgst": line["sgst"], "igst": line["igst"], "total": line["line_total"],
                 "unit_cost": div_half_up(cogs * 1000, line["qty_milli"]), "cogs": cogs})
        for p in payments:
            db.execute("INSERT INTO payments(bill_id, mode, amount, ref, tendered) VALUES (:b, :m, :a, :r, :t)",
                       {"b": bill_id, "m": p["mode"], "a": p["amount"], "r": p.get("ref"), "t": p.get("tendered")})
        # The database checks that the header equals its lines and that payments equal the net total.
        db.execute("UPDATE bills SET status = 'posted' WHERE id = :id", {"id": bill_id})

        customer_id = body.get("customer_id")
        journal = []
        for p in payments:
            if p["mode"] == "credit":
                journal.append(("1200", p["amount"], 0, "customer", customer_id))
            else:
                journal.append((PAY_ACCOUNT[p["mode"]], p["amount"], 0, None, None))
        ro = priced["round_off"]
        journal += [("4000", 0, priced["taxable"], None, None), ("2100", 0, priced["cgst"], None, None),
                    ("2101", 0, priced["sgst"], None, None),
                    ("4900", max(-ro, 0), max(ro, 0), None, None),
                    ("5000", total_cogs, 0, None, None), ("1100", 0, total_cogs, None, None)]
        post_journal(db, journal_no=f"JE-SALE-{bill_id}", entry_date=today, source_type="sale", source_ref=str(bill_id),
                     memo=f"Sale invoice {invoice_no}", posted_by=body["cashier_id"], lines=journal)
    return get_bill(db, bill_id)
