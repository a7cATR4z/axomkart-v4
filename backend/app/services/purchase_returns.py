"""Purchase returns (prompt-pack C3): goods sent back to a supplier from a posted purchase.

A return uses the original purchase line's saved amounts, never the item master or today's price (spec 5 rule 4).
The frozen schema has NO triggers on purchase_returns / purchase_return_lines (no over-return guard, no immutability,
no header-equals-lines check), so every rule below is enforced here, under the write lock, and covered by
tests/test_purchase_returns.py. There is no edit or delete: a return is created already posted, in one transaction.

Settlement mode is the way the SUPPLIER actually settles the return, not the way the purchase was paid:
  * cash / upi / bank: allowed on any posted purchase, whatever its payment mode (a fully paid credit purchase is
    refunded this way). Dr Cash (1000) or Bank/UPI (1010).
  * credit_adjust: only on a credit purchase and only up to what is still outstanding on that same purchase.
    Dr Supplier Payables (2000). A supplier credit note against a cash/UPI/bank purchase, or credit beyond the
    outstanding amount (supplier-level credit), cannot be recorded under the frozen schema and is refused.

Rules that are not stated in the spec are recorded in docs/spec.md section 13 as owner decisions.
"""
from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import MODE_ACCOUNT, atomic, next_document_no, now_ist, post_journal, require_active_user
from app.services.money import div_half_up

RETURN_COLUMNS = ("id, return_no, return_at, purchase_id, supplier_id, settlement_mode, taxable, cgst, sgst, igst, total, "
                  "reason, cashier_id, status")
LINE_COLUMNS = "id, return_id, purchase_line_id, item_id, qty_milli, taxable, cgst, sgst, igst"
AMOUNT_KEYS = ("taxable", "cgst", "sgst", "igst")
CREATE_ENDPOINT = "POST /api/purchase-returns"


def get_return(db, return_id: int) -> dict:
    header = db.one(f"SELECT {RETURN_COLUMNS} FROM purchase_returns WHERE id = :id", {"id": return_id})
    if header is None:
        raise ServiceError(404, "Purchase return not found")
    header["lines"] = db.all(
        f"SELECT {LINE_COLUMNS} FROM purchase_return_lines WHERE return_id = :id ORDER BY id", {"id": return_id}
    )
    return header


def list_returns(db, purchase_id: int | None, supplier_id: int | None) -> list[dict]:
    sql, params, where = f"SELECT {RETURN_COLUMNS} FROM purchase_returns", {}, []
    if purchase_id is not None:
        where.append("purchase_id = :purchase_id")
        params["purchase_id"] = purchase_id
    if supplier_id is not None:
        where.append("supplier_id = :supplier_id")
        params["supplier_id"] = supplier_id
    if where:
        sql += " WHERE " + " AND ".join(where)
    return db.all(sql + " ORDER BY id", params)


def return_line_amounts(purchased_qty: int, line: dict, prior: dict, qty: int) -> dict:
    """Amounts for sending back `qty` of a purchased line: the saved taxable, CGST, SGST and IGST x qty / purchased qty,
    each half-up to the paisa and never more than is still left on the line. The piece that brings the line fully back
    takes whatever is left, so all returns of a line add up to that line exactly (spec 5 rule 1, applied to purchases).

    `prior` holds what earlier returns of this line already took (qty, taxable, cgst, sgst, igst).
    """
    brings_line_fully_back = prior["qty"] + qty == purchased_qty
    out = {}
    for key in AMOUNT_KEYS:
        left = line[key] - prior[key]
        out[key] = left if brings_line_fully_back else min(left, div_half_up(line[key] * qty, purchased_qty))
    out["total"] = sum(out[key] for key in AMOUNT_KEYS)
    return out


def _get_purchase(db, purchase_id: int) -> dict:
    purchase = db.one(
        "SELECT id, supplier_id, bill_no, payment_mode, status FROM purchases WHERE id = :id", {"id": purchase_id}
    )
    if purchase is None:
        raise ServiceError(404, "Purchase not found")
    if purchase["status"] != "posted":
        raise ServiceError(400, "Only a posted purchase can be returned")
    return purchase


def _check_cashier(db, user_id: int) -> None:
    """Who records the return: any active user who is not a viewer (owner decision 4: no separate approver; the schema
    has no approver column on purchase returns)."""
    require_active_user(db, user_id, "Cashier")
    if db.one("SELECT role FROM users WHERE id = :id", {"id": user_id})["role"] == "viewer":
        raise ServiceError(400, "A viewer cannot record purchase returns")


def _compute(db, purchase: dict, lines: list[dict]) -> dict:
    """Check the lines and work out the amounts. Changes nothing."""
    seen = [l["purchase_line_id"] for l in lines]
    if len(set(seen)) != len(seen):
        raise ServiceError(422, "List each purchase line once")
    computed = []
    for number, req in enumerate(lines, start=1):
        pl = db.one(
            "SELECT id, purchase_id, item_id, qty_milli, taxable, cgst, sgst, igst, batch_no, expiry_date "
            "FROM purchase_lines WHERE id = :id", {"id": req["purchase_line_id"]})
        if pl is None or pl["purchase_id"] != purchase["id"]:
            raise ServiceError(400, f"Line {number}: purchase line does not belong to this purchase")
        # Every return row counts, posted or not: the schema has no over-return trigger, so be strict.
        prior = db.one(
            "SELECT COALESCE(SUM(qty_milli),0) AS qty, COALESCE(SUM(taxable),0) AS taxable, COALESCE(SUM(cgst),0) AS cgst, "
            "COALESCE(SUM(sgst),0) AS sgst, COALESCE(SUM(igst),0) AS igst FROM purchase_return_lines "
            "WHERE purchase_line_id = :id", {"id": pl["id"]})
        remaining = pl["qty_milli"] - prior["qty"]
        if req["qty_milli"] > remaining:
            raise ServiceError(400, f"Line {number}: only {remaining} milli-units are left to return")
        item = db.one("SELECT sku, allow_fraction FROM items WHERE id = :id", {"id": pl["item_id"]})
        if req["qty_milli"] % 1000 != 0 and not item["allow_fraction"]:
            raise ServiceError(400, f"Line {number}: {item['sku']} is returned in whole units only")
        amounts = return_line_amounts(pl["qty_milli"], pl, prior, req["qty_milli"])
        if min(amounts[key] for key in AMOUNT_KEYS) < 0:
            raise ServiceError(500, f"Line {number}: return amounts could not be split; nothing was saved")
        computed.append({"purchase_line": pl, "qty_milli": req["qty_milli"], **amounts})
    totals = {key: sum(l[key] for l in computed) for key in (*AMOUNT_KEYS, "total")}
    return {"lines": computed, **totals}


def _check_credit_left(db, purchase: dict, total: int) -> None:
    """credit_adjust reduces what we owe on THIS purchase, so it needs a credit purchase and cannot be larger than the
    amount still outstanding on it (the schema's allocation rule assumes allocated + credit-adjusted never passes the
    purchase total). Frozen-schema limitation: there is nowhere to record a supplier credit note against a cash/UPI/bank
    purchase, or credit beyond the outstanding amount; those returns must be settled by cash, UPI or bank."""
    if purchase["payment_mode"] != "credit":
        raise ServiceError(
            400,
            f"credit_adjust is only possible on a credit purchase; this purchase was paid by {purchase['payment_mode']}. "
            "A supplier credit note against it cannot be recorded, so settle by cash, upi or bank",
        )
    row = db.one("SELECT outstanding FROM purchase_outstanding WHERE purchase_id = :id", {"id": purchase["id"]})
    owed = row["outstanding"] if row is not None else 0
    if total > owed:
        raise ServiceError(
            400,
            f"Credit adjust of {total} paise is more than the {owed} paise still owed on this purchase; "
            "settle the rest by cash, upi or bank (supplier credit beyond the outstanding amount cannot be recorded)",
        )


def _batch_of(db, purchase: dict, line: dict) -> int | None:
    """The batch the purchase created for this line (same label rule as purchasing.post), or none."""
    if not line["expiry_date"] and not line["batch_no"]:
        return None
    label = line["batch_no"] or purchase["bill_no"]
    batch = db.one("SELECT id FROM item_batches WHERE item_id = :i AND batch_no = :b", {"i": line["item_id"], "b": label})
    if batch is None:
        raise ServiceError(500, "The batch of this purchase line is missing; nothing was saved")
    return batch["id"]


def _value_out(db, item_id: int, qty_out: int) -> int:
    """Stock leaves at the weighted-average cost: value on hand x qty out / qty on hand (schema comment on stock_valuation).
    Called after earlier lines of the same return have moved, so the last unit out takes exactly what is left."""
    on_hand = db.one(
        "SELECT COALESCE(SUM(qty_change_milli),0) AS qty, COALESCE(SUM(value_change),0) AS value "
        "FROM stock_movements WHERE item_id = :i", {"i": item_id})
    if on_hand["qty"] < qty_out:
        raise ServiceError(400, f"Insufficient stock: {on_hand['qty']} milli-units on hand, {qty_out} to return")
    if on_hand["value"] < 0:
        raise ServiceError(409, "Stock value of this item is negative; correct the stock ledger before returning it")
    if qty_out == on_hand["qty"]:
        return on_hand["value"]
    return div_half_up(on_hand["value"] * qty_out, on_hand["qty"])


def _post(db, purchase: dict, computed: dict, *, return_no: str, settlement_mode: str, cashier_id: int,
          reason: str | None) -> int:
    """Write the return, take the stock out and post the journal. Call inside atomic()."""
    at = now_ist()
    return_id = db.execute(
        "INSERT INTO purchase_returns(return_no, return_at, purchase_id, supplier_id, settlement_mode, taxable, cgst, "
        "sgst, igst, total, reason, cashier_id) VALUES (:no, :at, :p, :s, :mode, :taxable, :cgst, :sgst, :igst, :total, "
        ":reason, :cashier)",
        {"no": return_no, "at": at, "p": purchase["id"], "s": purchase["supplier_id"], "mode": settlement_mode,
         "taxable": computed["taxable"], "cgst": computed["cgst"], "sgst": computed["sgst"], "igst": computed["igst"],
         "total": computed["total"], "reason": reason, "cashier": cashier_id}).lastrowid
    inventory_out = 0
    for line in computed["lines"]:
        pl = line["purchase_line"]
        db.execute(
            "INSERT INTO purchase_return_lines(return_id, purchase_line_id, item_id, qty_milli, taxable, cgst, sgst, igst) "
            "VALUES (:r, :pl, :item, :qty, :taxable, :cgst, :sgst, :igst)",
            {"r": return_id, "pl": pl["id"], "item": pl["item_id"], "qty": line["qty_milli"], "taxable": line["taxable"],
             "cgst": line["cgst"], "sgst": line["sgst"], "igst": line["igst"]})
        value_out = _value_out(db, pl["item_id"], line["qty_milli"])
        # The database also refuses stock (or a batch) going below zero.
        db.execute(
            "INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason, ref_table, "
            "ref_id, user_id) VALUES (:i, :batch, :at, :qty, :value, 'purchase_return', 'purchase_returns', :ref, :user)",
            {"i": pl["item_id"], "batch": _batch_of(db, purchase, pl), "at": at, "qty": -line["qty_milli"],
             "value": -value_out, "ref": return_id, "user": cashier_id})
        inventory_out += value_out
    # No database trigger checks the header against its lines, so check it here before posting.
    written = db.one("SELECT COALESCE(SUM(taxable+cgst+sgst+igst),0) AS total FROM purchase_return_lines WHERE return_id = :id",
                     {"id": return_id})["total"]
    if written != computed["total"]:
        raise ServiceError(500, "Return header does not equal its lines; nothing was saved")
    db.execute("UPDATE purchase_returns SET status = 'posted' WHERE id = :id", {"id": return_id})

    total = computed["total"]
    if settlement_mode == "credit_adjust":
        debit_line = ("2000", total, 0, "supplier", purchase["supplier_id"])
    else:
        debit_line = (MODE_ACCOUNT[settlement_mode], total, 0, None, None)
    # Stock leaves at average cost; the supplier credits the saved purchase price. The gap is Purchase Price Variance:
    # credit when we get back more than the stock was carried at, debit when less.
    variance = computed["taxable"] - inventory_out
    journal_lines = [debit_line, ("1100", 0, inventory_out, None, None), ("1201", 0, computed["cgst"], None, None),
                     ("1202", 0, computed["sgst"], None, None),
                     ("1203", 0, computed["igst"], None, None), ("5700", max(0, -variance), max(0, variance), None, None)]
    if total or inventory_out:                       # returning free goods that carry no value needs no entry
        post_journal(
            db, journal_no=f"JE-PRET-{return_id}", entry_date=at[:10], source_type="purchase_return",
            source_ref=str(return_id), memo=f"Return {return_no} of purchase {purchase['bill_no']}",
            posted_by=cashier_id, lines=journal_lines)
    return return_id


def create_return(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    digest = support.request_hash(body)
    with atomic(db, immediate=True):
        # Everything is read under the write lock, so two returns of the same line cannot both pass the quantity check.
        purchase = _get_purchase(db, body["purchase_id"])
        _check_cashier(db, body["cashier_id"])
        prior = support.replay(db, key, CREATE_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        computed = _compute(db, purchase, body["lines"])
        if body["settlement_mode"] == "credit_adjust":
            _check_credit_left(db, purchase, computed["total"])
        return_no = next_document_no(db, "purchase_return", "PR-")
        return_id = _post(db, purchase, computed, return_no=return_no, settlement_mode=body["settlement_mode"],
                          cashier_id=body["cashier_id"], reason=(body.get("reason") or "").strip() or None)
        document = get_return(db, return_id)
        support.finish(db, key=key, endpoint=CREATE_ENDPOINT, digest=digest, user_id=body["cashier_id"],
                       action="purchase_return", reference=document["return_no"], document=document, amount=document["total"])
        return document, False
