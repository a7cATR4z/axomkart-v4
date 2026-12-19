"""Opening position: the one entry that starts the books (stock, cash, bank, customer and supplier balances).

Customer and supplier opening balances are read from the master data (customers/suppliers.opening_balance), so the
ledger and the party balances start equal. Once this entry is posted those fields are locked.
"""
from app.services.errors import ServiceError
from app.services.ledger import atomic, post_journal, require_active_user
from app.services import c6_support
from app.services.money import div_half_up

SOURCE = "opening"
GST_STATUS_SETTING = "gst_opening_status"
GST_INPUT_ACCOUNTS = {"input_cgst": "1201", "input_sgst": "1202", "input_igst": "1203"}
GST_OUTPUT_ACCOUNTS = {"output_cgst": "2100", "output_sgst": "2101", "output_igst": "2102"}
GST_OPENING_FIELDS = tuple(GST_INPUT_ACCOUNTS) + tuple(GST_OUTPUT_ACCOUNTS) + ("gst_payable",)
GST_PAYABLE_ACCOUNT = "2200"
MAX_GST_OPENING_PAISE = 100_000_000_000


def _gst_opening_record(db, entry_id: int | None = None) -> dict:
    if entry_id is None:
        return {"status": "not_posted", "balances": None}
    status_value = c6_support.opening_gst_status(db, entry_id)  # legacy or inconsistent attestations fail closed
    if status_value != "verified":
        return {"status": "unresolved", "balances": None}
    lines = db.all(
        "SELECT a.code, COALESCE(SUM(l.debit), 0) AS debit, COALESCE(SUM(l.credit), 0) AS credit "
        "FROM journal_lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = :e GROUP BY a.code",
        {"e": entry_id},
    )
    by_code = {line["code"]: line for line in lines}
    balances = {field: by_code.get(code, {"debit": 0})["debit"] for field, code in GST_INPUT_ACCOUNTS.items()}
    balances.update({field: by_code.get(code, {"credit": 0})["credit"] for field, code in GST_OUTPUT_ACCOUNTS.items()})
    balances["gst_payable"] = by_code.get(GST_PAYABLE_ACCOUNT, {"credit": 0})["credit"]
    return {"status": "verified", "balances": balances}


def is_posted(db) -> bool:
    row = db.one(
        "SELECT id FROM journal_entries WHERE source_type = :s AND reverses_entry_id IS NULL", {"s": SOURCE}
    )
    return row is not None


def _party_totals(db) -> dict:
    cust = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(opening_balance), 0) AS total FROM customers WHERE opening_balance <> 0")
    supp = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(opening_balance), 0) AS total FROM suppliers WHERE opening_balance <> 0")
    return {"customers_with_balance": cust["n"], "receivables": cust["total"],
            "suppliers_with_balance": supp["n"], "payables": supp["total"]}


def status(db) -> dict:
    entry = db.one(
        "SELECT id, entry_date, memo FROM journal_entries WHERE source_type = :s AND reverses_entry_id IS NULL",
        {"s": SOURCE},
    )
    if entry is None:
        existing = db.one("SELECT (SELECT COUNT(*) FROM stock_movements) AS m, (SELECT COUNT(*) FROM journal_entries) AS j")
        return {"posted": False, "can_post": existing["m"] == 0 and existing["j"] == 0,
                "blocked_by_existing_entries": not (existing["m"] == 0 and existing["j"] == 0),
                "master_data": _party_totals(db), "gst_opening": _gst_opening_record(db)}
    lines = db.all(
        "SELECT a.code, SUM(l.debit) AS debit, SUM(l.credit) AS credit FROM journal_lines l "
        "JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = :e GROUP BY a.code ORDER BY a.code",
        {"e": entry["id"]},
    )
    return {"posted": True, "journal_entry_id": entry["id"], "as_of": entry["entry_date"],
            "lines": [{"account": l["code"], "debit": l["debit"], "credit": l["credit"]} for l in lines],
            "gst_opening": _gst_opening_record(db, entry["id"])}


def _batch_for_line(db, item_id: int, line: dict) -> int | None:
    if not line.get("expiry_date") and not line.get("batch_no"):
        return None
    label = line.get("batch_no") or "OPENING"
    existing = db.one("SELECT id, expiry_date FROM item_batches WHERE item_id = :i AND batch_no = :b",
                      {"i": item_id, "b": label})
    if existing is not None:
        if (existing["expiry_date"] or None) != (line.get("expiry_date") or None):
            raise ServiceError(400, f"Batch {label} already exists for this item with a different expiry date")
        return existing["id"]
    return db.execute(
        "INSERT INTO item_batches(item_id, batch_no, expiry_date, supplier_id) VALUES (:i, :b, :e, NULL)",
        {"i": item_id, "b": label, "e": line.get("expiry_date")},
    ).lastrowid


def post(db, body: dict) -> dict:
    with atomic(db, immediate=True):
        return _post_locked(db, body)


def _post_locked(db, body: dict) -> dict:
    c6_support.require_role(db, body["user_id"], ("owner", "manager"), "Posting user")
    if is_posted(db):
        raise ServiceError(409, "The opening entry is already posted")
    existing = db.one("SELECT (SELECT COUNT(*) FROM stock_movements) AS m, (SELECT COUNT(*) FROM journal_entries) AS j")
    if existing["m"] or existing["j"]:
        raise ServiceError(409, "The opening entry must be the first entry: stock movements or journals already exist")

    gst = body.get("gst_opening")
    if gst is None:
        gst = {"status": "unresolved"}
    if not isinstance(gst, dict) or gst.get("status") not in ("verified", "unresolved"):
        raise ServiceError(422, "GST opening status must be verified or unresolved")
    unexpected = set(gst) - {"status", *GST_OPENING_FIELDS}
    if unexpected:
        raise ServiceError(422, "Unknown GST opening field(s): " + ", ".join(sorted(unexpected)))
    if gst["status"] == "verified":
        missing = [field for field in GST_OPENING_FIELDS if type(gst.get(field)) is not int or gst[field] < 0]
        if missing:
            raise ServiceError(422, "A verified GST opening position requires nonnegative integer paise for every head, including zeros: "
                                    + ", ".join(missing))
        oversized = [field for field in GST_OPENING_FIELDS if gst[field] > MAX_GST_OPENING_PAISE]
        if oversized:
            raise ServiceError(422, f"GST opening amounts cannot exceed {MAX_GST_OPENING_PAISE} paise per head: "
                                    + ", ".join(oversized))
    elif any(field in gst and gst[field] is not None for field in GST_OPENING_FIELDS):
        raise ServiceError(422, "An unresolved GST opening position cannot include balance amounts")

    # Work out every stock line first, so a bad line is reported before anything is written.
    stock_lines, inventory = [], 0
    for number, line in enumerate(body.get("lines") or [], start=1):
        item = db.one("SELECT sku, active, base_item_id, cost_price FROM items WHERE id = :id", {"id": line["item_id"]})
        if item is None:
            raise ServiceError(400, f"Line {number}: item not found")
        if not item["active"]:
            raise ServiceError(400, f"Line {number}: item {item['sku']} is not active")
        if item["base_item_id"] is not None:
            raise ServiceError(400, f"Line {number}: {item['sku']} is a pack; enter the stock on its base item")
        unit_cost = line["unit_cost"] if line.get("unit_cost") is not None else item["cost_price"]
        value = div_half_up(line["qty_milli"] * unit_cost, 1000)
        inventory += value
        stock_lines.append({**line, "value": value})

    customers = db.all("SELECT id, opening_balance FROM customers WHERE opening_balance <> 0 ORDER BY id")
    suppliers = db.all("SELECT id, opening_balance FROM suppliers WHERE opening_balance <> 0 ORDER BY id")

    # Debit side: cash, bank, inventory, customers who owe us, suppliers we overpaid (negative balance).
    # Credit side: customers with advances, suppliers we owe. Equity takes the balancing figure.
    journal = []
    if body["cash"]:
        journal.append(("1000", body["cash"], 0, None, None))
    if body["bank"]:
        journal.append(("1010", body["bank"], 0, None, None))
    if inventory:
        journal.append(("1100", inventory, 0, None, None))
    if gst["status"] == "verified":
        for field, code in GST_INPUT_ACCOUNTS.items():
            if gst[field]:
                journal.append((code, gst[field], 0, None, None))
        for field, code in GST_OUTPUT_ACCOUNTS.items():
            if gst[field]:
                journal.append((code, 0, gst[field], None, None))
        if gst["gst_payable"]:
            journal.append((GST_PAYABLE_ACCOUNT, 0, gst["gst_payable"], None, None))
    for c in customers:
        amount = c["opening_balance"]
        journal.append(("1200", max(amount, 0), max(-amount, 0), "customer", c["id"]))
    for s in suppliers:
        amount = s["opening_balance"]
        journal.append(("2000", max(-amount, 0), max(amount, 0), "supplier", s["id"]))
    debit = sum(j[1] for j in journal)
    credit = sum(j[2] for j in journal)
    equity = debit - credit                      # > 0: credit equity (normal); < 0: debit equity
    if equity == 0 and not journal:
        raise ServiceError(400, "Nothing to post: no stock, cash, bank or balances were entered")
    journal.append((body["equity_account"], max(-equity, 0), max(equity, 0), None, None))

    moved_at = f"{body['as_of']} 00:00:00"
    for line in stock_lines:
        batch_id = _batch_for_line(db, line["item_id"], line)
        db.execute(
            "INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason, "
            "ref_table, user_id) VALUES (:item, :batch, :at, :qty, :value, 'opening', 'opening', :user)",
            {"item": line["item_id"], "batch": batch_id, "at": moved_at, "qty": line["qty_milli"],
             "value": line["value"], "user": body["user_id"]},
        )
    entry_id = post_journal(
        db, journal_no="JE-OPENING", entry_date=body["as_of"], source_type=SOURCE, source_ref=SOURCE,
        memo=f"Opening balances; GST position {gst['status']}", posted_by=body["user_id"], lines=journal,
    )
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (:k, :v)",
               {"k": GST_STATUS_SETTING, "v": gst["status"]})
    return {"journal_entry_id": entry_id, "as_of": body["as_of"], "cash": body["cash"], "bank": body["bank"],
            "inventory": inventory, "stock_lines": len(stock_lines),
            "receivables": sum(c["opening_balance"] for c in customers),
            "payables": sum(s["opening_balance"] for s in suppliers),
            "equity_account": body["equity_account"], "equity_credit": equity,
            "gst_opening": _gst_opening_record(db, entry_id)}
