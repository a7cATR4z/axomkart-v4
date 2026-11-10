"""Purchases: draft -> reviewed -> posted. Posting writes stock movements and the journal in one transaction."""
from app.services.errors import ServiceError
from app.services.ledger import MODE_ACCOUNT, atomic, now_ist, post_journal, require_active_user
from app.services.money import purchase_line_amounts

HEADER_COLUMNS = ("id, supplier_id, bill_no, bill_date, supply_type, payment_mode, taxable, cgst, sgst, igst, "
                  "total, source, reviewed_by, reviewed_at, status")
LINE_COLUMNS = ("id, purchase_id, item_id, hsn, qty_milli, unit_cost, gst_rate_bp, taxable, cgst, sgst, igst, "
                "line_total, batch_no, expiry_date")


def get_purchase(db, purchase_id: int) -> dict:
    header = db.one(f"SELECT {HEADER_COLUMNS} FROM purchases WHERE id = :id", {"id": purchase_id})
    if header is None:
        raise ServiceError(404, "Purchase not found")
    header["lines"] = db.all(
        f"SELECT {LINE_COLUMNS} FROM purchase_lines WHERE purchase_id = :id ORDER BY id", {"id": purchase_id}
    )
    return header


def list_purchases(db, status: str | None, supplier_id: int | None) -> list[dict]:
    sql, params, where = f"SELECT {HEADER_COLUMNS} FROM purchases", {}, []
    if status is not None:
        where.append("status = :status")
        params["status"] = status
    if supplier_id is not None:
        where.append("supplier_id = :supplier_id")
        params["supplier_id"] = supplier_id
    if where:
        sql += " WHERE " + " AND ".join(where)
    return db.all(sql + " ORDER BY id", params)


def _prepare(db, body: dict) -> tuple[list[dict], dict]:
    """Check the references and work out every line and the header totals (all in paise)."""
    supplier = db.one("SELECT active FROM suppliers WHERE id = :id", {"id": body["supplier_id"]})
    if supplier is None:
        raise ServiceError(400, "Supplier not found")
    if not supplier["active"]:
        raise ServiceError(400, "Supplier is not active")

    lines = []
    for number, line in enumerate(body["lines"], start=1):
        item = db.one(
            "SELECT sku, active, base_item_id, gst_rate_bp, hsn FROM items WHERE id = :id", {"id": line["item_id"]}
        )
        if item is None:
            raise ServiceError(400, f"Line {number}: item not found")
        if not item["active"]:
            raise ServiceError(400, f"Line {number}: item {item['sku']} is not active")
        if item["base_item_id"] is not None:
            raise ServiceError(400, f"Line {number}: {item['sku']} is a pack; buy its base item (stock is kept on the base item)")
        rate = line["gst_rate_bp"] if line.get("gst_rate_bp") is not None else item["gst_rate_bp"]
        amounts = purchase_line_amounts(line["qty_milli"], line["unit_cost"], rate, body["supply_type"])
        lines.append({
            "item_id": line["item_id"], "hsn": line.get("hsn") or item["hsn"], "qty_milli": line["qty_milli"],
            "unit_cost": line["unit_cost"], "gst_rate_bp": rate, "batch_no": line.get("batch_no"),
            "expiry_date": line.get("expiry_date"), **amounts,
        })
    totals = {key: sum(l[key] for l in lines) for key in ("taxable", "cgst", "sgst", "igst")}
    totals["total"] = totals["taxable"] + totals["cgst"] + totals["sgst"] + totals["igst"]
    return lines, totals


HEADER_INPUT = ("supplier_id", "bill_no", "bill_date", "supply_type", "payment_mode")
TOTAL_KEYS = ("taxable", "cgst", "sgst", "igst", "total")


def _header_params(body: dict, totals: dict) -> dict:
    return {**{k: body[k] for k in HEADER_INPUT}, **{k: totals[k] for k in TOTAL_KEYS}}


LINE_INPUT = ("item_id", "hsn", "qty_milli", "unit_cost", "gst_rate_bp", "taxable", "cgst", "sgst", "igst",
              "line_total", "batch_no", "expiry_date")


def _insert_lines(db, purchase_id: int, lines: list[dict]) -> None:
    for line in lines:
        db.execute(
            "INSERT INTO purchase_lines(purchase_id, item_id, hsn, qty_milli, unit_cost, gst_rate_bp, taxable, "
            "cgst, sgst, igst, line_total, batch_no, expiry_date) "
            "VALUES (:purchase_id, :item_id, :hsn, :qty_milli, :unit_cost, :gst_rate_bp, :taxable, "
            ":cgst, :sgst, :igst, :line_total, :batch_no, :expiry_date)",
            {**{k: line[k] for k in LINE_INPUT}, "purchase_id": purchase_id},
        )


def create_draft(db, body: dict) -> dict:
    with atomic(db, immediate=True):
        lines, totals = _prepare(db, body)
        purchase_id = db.execute(
            "INSERT INTO purchases(supplier_id, bill_no, bill_date, supply_type, payment_mode, taxable, cgst, sgst, "
            "igst, total, source) VALUES (:supplier_id, :bill_no, :bill_date, :supply_type, :payment_mode, "
            ":taxable, :cgst, :sgst, :igst, :total, 'manual')",
            _header_params(body, totals),
        ).lastrowid
        _insert_lines(db, purchase_id, lines)
        return get_purchase(db, purchase_id)

def replace_draft(db, purchase_id: int, body: dict) -> dict:
    with atomic(db, immediate=True):
        current = get_purchase(db, purchase_id)  # 404 if missing
        if current["status"] != "draft":
            raise ServiceError(409, "Posted purchases cannot be edited")
        lines, totals = _prepare(db, body)
        # An edited draft must be reviewed again.
        db.execute(
            "UPDATE purchases SET supplier_id = :supplier_id, bill_no = :bill_no, bill_date = :bill_date, "
            "supply_type = :supply_type, payment_mode = :payment_mode, taxable = :taxable, cgst = :cgst, "
            "sgst = :sgst, igst = :igst, total = :total, reviewed_by = NULL, reviewed_at = NULL WHERE id = :id",
            {**_header_params(body, totals), "id": purchase_id},
        )
        db.execute("DELETE FROM purchase_lines WHERE purchase_id = :id", {"id": purchase_id})
        _insert_lines(db, purchase_id, lines)
        return get_purchase(db, purchase_id)


def discard_draft(db, purchase_id: int) -> dict:
    """Permanently remove an unposted purchase and its lines; posted records are immutable."""
    with atomic(db, immediate=True):
        current = get_purchase(db, purchase_id)
        if current["status"] != "draft":
            raise ServiceError(409, "Posted purchases cannot be discarded")
        db.execute("DELETE FROM purchase_lines WHERE purchase_id = :id", {"id": purchase_id})
        db.execute("DELETE FROM purchases WHERE id = :id", {"id": purchase_id})
        return {"id": purchase_id, "status": "discarded"}


def review(db, purchase_id: int, user_id: int) -> dict:
    current = get_purchase(db, purchase_id)
    if current["status"] != "draft":
        raise ServiceError(409, "Purchase is already posted")
    require_active_user(db, user_id, "Reviewer")
    with atomic(db):
        db.execute(
            "UPDATE purchases SET reviewed_by = :u, reviewed_at = :at WHERE id = :id",
            {"u": user_id, "at": now_ist(), "id": purchase_id},
        )
    return get_purchase(db, purchase_id)


def _batch_for_line(db, purchase: dict, line: dict) -> int | None:
    """Create (or reuse) the batch for a line that has an expiry date or batch number. Label defaults to the bill number."""
    if not line["expiry_date"] and not line["batch_no"]:
        return None
    label = line["batch_no"] or purchase["bill_no"]
    existing = db.one(
        "SELECT id, expiry_date FROM item_batches WHERE item_id = :i AND batch_no = :b",
        {"i": line["item_id"], "b": label},
    )
    if existing is not None:
        if (existing["expiry_date"] or None) != (line["expiry_date"] or None):
            raise ServiceError(400, f"Batch {label} already exists for this item with a different expiry date")
        return existing["id"]
    return db.execute(
        "INSERT INTO item_batches(item_id, batch_no, expiry_date, supplier_id) VALUES (:i, :b, :e, :s)",
        {"i": line["item_id"], "b": label, "e": line["expiry_date"], "s": purchase["supplier_id"]},
    ).lastrowid


def post(db, purchase_id: int, user_id: int) -> dict:
    with atomic(db, immediate=True):
        # Read the draft under the write lock so discard/edit cannot invalidate this snapshot.
        purchase = get_purchase(db, purchase_id)
        if purchase["status"] != "draft":
            raise ServiceError(409, "Purchase is already posted")
        require_active_user(db, user_id, "Posting user")
        moved_at = now_ist()
        # The database checks that the purchase is reviewed and that header totals equal its lines.
        db.execute("UPDATE purchases SET status = 'posted' WHERE id = :id", {"id": purchase_id})
        for line in purchase["lines"]:
            batch_id = _batch_for_line(db, purchase, line)
            db.execute(
                "INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason, "
                "ref_table, ref_id, user_id) VALUES (:item_id, :batch_id, :moved_at, :qty, :value, 'purchase', "
                "'purchases', :ref, :user)",
                {"item_id": line["item_id"], "batch_id": batch_id, "moved_at": moved_at,
                 "qty": line["qty_milli"], "value": line["taxable"], "ref": purchase_id, "user": user_id},
            )
        # Dr Inventory + Input GST; Cr Payables for credit, otherwise Cash or Bank.
        if purchase["payment_mode"] == "credit":
            credit_line = ("2000", 0, purchase["total"], "supplier", purchase["supplier_id"])
        else:
            credit_line = (MODE_ACCOUNT[purchase["payment_mode"]], 0, purchase["total"], None, None)
        post_journal(
            db,
            journal_no=f"JE-PUR-{purchase_id}",
            entry_date=purchase["bill_date"],
            source_type="purchase",
            source_ref=str(purchase_id),
            memo=f"Purchase {purchase['bill_no']}",
            posted_by=user_id,
            lines=[
                ("1100", purchase["taxable"], 0, None, None),
                ("1201", purchase["cgst"], 0, None, None),
                ("1202", purchase["sgst"], 0, None, None),
                ("1203", purchase["igst"], 0, None, None),
                credit_line,
            ],
        )
    return get_purchase(db, purchase_id)
