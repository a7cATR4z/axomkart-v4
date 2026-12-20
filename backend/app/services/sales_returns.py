"""Sales returns and voids (Module 6).

A return uses the original bill line's saved price, tax and cost, never the current item master (spec 5). A void is a
posted return of everything still unreturned, plus a bill_voids row (spec 5 rule 3). Earned loyalty points are reversed
as returns reduce the eligible amount paid on the bill.
"""
from app.services.errors import ServiceError
from app.services import auth, c6_support as support, gst_supply, invoice_data
from app.services.ledger import atomic, next_document_no, now_ist, post_journal, require_active_user
from app.services.sales_math import return_line_amounts

REFUND_ACCOUNT = {"cash": "1000", "upi": "1010", "card": "1010"}
RETURN_COLUMNS = ("id, return_no, return_at, bill_id, customer_id, refund_mode, refund_amount, taxable, cgst, sgst, igst, "
                  "cogs, reason, cashier_id, approved_by, loyalty_points_reversed, status")
LINE_COLUMNS = "id, return_id, bill_line_id, item_id, qty_milli, taxable, cgst, sgst, igst, cogs"
CREATE_RETURN_ENDPOINT = "POST /api/returns"
VOID_ENDPOINT = "POST /api/bills/{bill_id}/void"
EXTERNAL_REFUND_NOTE_ENDPOINT = "POST /api/returns/external-refund-note"
OTHER_PAYMENT_REFUND_MESSAGE = (
    "Cash, UPI, card and credit-adjustment refunds are not available for a bill with an Other payment, because Other money "
    "is not cash, UPI or card money received. Handle it outside the app and record it with an external refund note")


def get_return(db, return_id: int) -> dict:
    header = db.one(f"SELECT {RETURN_COLUMNS} FROM sales_returns WHERE id = :id", {"id": return_id})
    if header is None:
        raise ServiceError(404, "Return not found")
    header["lines"] = db.all(f"SELECT {LINE_COLUMNS} FROM sales_return_lines WHERE return_id = :id ORDER BY id", {"id": return_id})
    return header


def list_returns(db, bill_id: int | None) -> list[dict]:
    sql, params = f"SELECT {RETURN_COLUMNS} FROM sales_returns", {}
    if bill_id is not None:
        sql += " WHERE bill_id = :b"
        params["b"] = bill_id
    return db.all(sql + " ORDER BY id", params)


def _get_bill(db, bill_id: int) -> dict:
    bill = db.one("SELECT id, invoice_no, customer_id, status, net_total, credit_due FROM bills WHERE id = :id", {"id": bill_id})
    if bill is None:
        raise ServiceError(404, "Bill not found")
    if bill["status"] != "posted":
        raise ServiceError(400, "Only a posted bill can be returned")
    return bill


def _refuse_incomplete_gst_seller_snapshot(db, bill: dict) -> None:
    """A GST return or void copies the original bill's seller snapshot, so refuse before any number or write."""
    gst = db.one("SELECT shop_name, shop_address, shop_gstin FROM bill_gst WHERE bill_id = :b", {"b": bill["id"]})
    if gst is None:                 # non-GST bill: existing behaviour
        return
    missing = invoice_data.missing_seller_snapshot(gst)
    if not missing:
        return
    what = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
    verb = "is" if len(missing) == 1 else "are"
    raise ServiceError(409, f"Invoice {bill['invoice_no']} cannot be returned or voided: the original bill's saved seller "
                            f"snapshot is incomplete (the shop {what} {verb} missing). The saved snapshot is never edited or "
                            f"backfilled. Ask the owner or accountant to handle this bill outside the app.")


def _role(db, user_id: int) -> str:
    return db.one("SELECT role FROM users WHERE id = :id", {"id": user_id})["role"]


def _check_actor(db, user_id: int, label: str) -> None:
    """Actor authorization runs before idempotency replay; viewers may not handle returns or voids."""
    require_active_user(db, user_id, label)
    if _role(db, user_id) == "viewer":
        raise ServiceError(400, "A viewer cannot handle returns")


def _check_staff(db, approved_by: int | None) -> None:
    """Check approval policy and approver standing on first execution, after replay lookup."""
    needs_approval = str(db.one("SELECT value FROM settings WHERE key = 'require_pin_returns'")["value"]).strip().lower() == "yes"
    if approved_by is None:
        if needs_approval:
            raise ServiceError(400, "A manager or owner must approve returns (approved_by)")
        return
    require_active_user(db, approved_by, "Approver")
    if _role(db, approved_by) not in ("manager", "owner"):
        raise ServiceError(400, "Only a manager or owner can approve")


def _verify_approver(db, user_id: int, approved_by: int | None, approver_pin: str | None) -> tuple[int, str] | None:
    if approved_by is None or approved_by == user_id:
        return None
    return auth.verify_approver_in_transaction(db, approver_id=approved_by, pin=approver_pin)


def _has_other_payment(db, bill_id: int) -> bool:
    return db.one("SELECT 1 AS found FROM payments WHERE bill_id = :b AND mode = 'other' LIMIT 1", {"b": bill_id}) is not None


def _check_refund_mode(db, bill: dict, refund_mode: str) -> None:
    if _has_other_payment(db, bill["id"]):            # D14: Other is not money received, so no automated refund or credit
        raise ServiceError(409, OTHER_PAYMENT_REFUND_MESSAGE)
    if refund_mode == "credit_adjust":
        if bill["customer_id"] is None:
            raise ServiceError(400, "credit_adjust needs a bill with a customer")
        return
    applied = db.one(
        "SELECT COALESCE(SUM(effective), 0) AS amount FROM sales_return_credit_application "
        "WHERE bill_id = :b AND effective > 0", {"b": bill["id"]})
    if applied["amount"] > 0:
        raise ServiceError(409, "Cash, UPI and card refunds are not allowed because this bill was settled with return credit; "
                                "use a credit adjustment (Adjust customer credit) so the credit goes back to the customer")


def _points_to_reverse(db, bill: dict, refund_amount: int) -> int:
    """Reverse the earned points no longer supported by the bill's paid, unreturned amount.

    This implements the workbook rule: points are floor(paid amount / Rs 100); returns reduce that
    eligible amount, and the final return removes any remaining earned points.
    """
    if bill["customer_id"] is None:
        return 0
    earned = db.one(
        "SELECT COALESCE(SUM(points), 0) AS points FROM loyalty_ledger "
        "WHERE reason = 'earned' AND ref_table = 'bills' AND ref_id = :bill",
        {"bill": bill["id"]},
    )["points"]
    if earned <= 0:
        return 0
    prior_refunds = db.one(
        "SELECT COALESCE(SUM(refund_amount), 0) AS amount FROM sales_returns "
        "WHERE bill_id = :bill AND status = 'posted'",
        {"bill": bill["id"]},
    )["amount"]
    prior_reversed = db.one(
        "SELECT COALESCE(SUM(-l.points), 0) AS points FROM loyalty_ledger l "
        "JOIN sales_returns r ON r.id = l.ref_id "
        "WHERE l.reason = 'return_reversal' AND l.ref_table = 'sales_returns' AND r.bill_id = :bill",
        {"bill": bill["id"]},
    )["points"]
    point_value = int(db.one("SELECT value FROM settings WHERE key = 'loyalty_paise_per_point'")["value"])
    remaining_paid = max(0, bill["net_total"] - bill["credit_due"] - prior_refunds - refund_amount)
    points_remaining = min(earned, remaining_paid // point_value)
    return max(0, earned - prior_reversed - points_remaining)


def _compute(db, bill: dict, lines: list[dict]) -> dict:
    """Check the lines and work out the amounts. Changes nothing."""
    seen = [l["bill_line_id"] for l in lines]
    if len(set(seen)) != len(seen):
        raise ServiceError(422, "List each bill line once")
    computed = []
    for number, req in enumerate(lines, start=1):
        bl = db.one(
            "SELECT id, bill_id, item_id, batch_id, qty_milli, taxable, cgst, sgst, igst, line_total, cogs "
            "FROM bill_lines WHERE id = :id", {"id": req["bill_line_id"]})
        if bl is None or bl["bill_id"] != bill["id"]:
            raise ServiceError(400, f"Line {number}: bill line does not belong to this bill")
        if bl["igst"] != 0 and db.one("SELECT 1 AS found FROM bill_gst WHERE bill_id = :b", {"b": bill["id"]}) is None:
            raise ServiceError(400, f"Line {number}: returns of inter-state sales are not supported yet")
        prior = db.one(
            "SELECT COALESCE(SUM(qty_milli),0) AS qty, COALESCE(SUM(taxable),0) AS taxable, COALESCE(SUM(cgst),0) AS cgst, "
            "COALESCE(SUM(sgst),0) AS sgst, COALESCE(SUM(igst),0) AS igst, COALESCE(SUM(cogs),0) AS cogs FROM sales_return_lines WHERE bill_line_id = :id",
            {"id": bl["id"]})
        remaining = bl["qty_milli"] - prior["qty"]
        if req["qty_milli"] > remaining:
            raise ServiceError(400, f"Line {number}: only {remaining} milli-units are left to return")
        item = db.one("SELECT sku, allow_fraction, base_item_id, base_units_milli FROM items WHERE id = :id", {"id": bl["item_id"]})
        if req["qty_milli"] % 1000 != 0 and not item["allow_fraction"]:
            raise ServiceError(400, f"Line {number}: {item['sku']} is returned in whole units only")
        stock_item, stock_qty = bl["item_id"], req["qty_milli"]
        if item["base_item_id"] is not None:
            if (req["qty_milli"] * item["base_units_milli"]) % 1000 != 0:
                raise ServiceError(400, f"Line {number}: {item['sku']} does not divide into whole base units")
            stock_item, stock_qty = item["base_item_id"], req["qty_milli"] * item["base_units_milli"] // 1000
        if stock_qty <= 0:
            raise ServiceError(400, f"Line {number}: quantity is too small to return")
        amounts = return_line_amounts(bl["qty_milli"], bl, prior, req["qty_milli"])
        if min(amounts["taxable"], amounts["cgst"], amounts["sgst"], amounts["igst"], amounts["cogs"]) < 0:
            raise ServiceError(500, f"Line {number}: return amounts could not be split; nothing was saved")
        computed.append({"bill_line_id": bl["id"], "item_id": bl["item_id"], "batch_id": bl["batch_id"],
                         "qty_milli": req["qty_milli"], "stock_item_id": stock_item, "stock_qty": stock_qty, **amounts})
    totals = {k: sum(l[k] for l in computed) for k in ("taxable", "cgst", "sgst", "igst", "cogs")}
    totals["refund_amount"] = sum(l["refund"] for l in computed)
    return {"lines": computed, **totals}


def preview(db, body: dict) -> dict:
    """The refund the cashier will hand over. Nothing is saved."""
    bill = _get_bill(db, body["bill_id"])
    _check_refund_mode(db, bill, body["refund_mode"])
    result = _compute(db, bill, body["lines"])
    keep = ("bill_line_id", "item_id", "qty_milli", "taxable", "cgst", "sgst", "refund", "cogs")
    if result["igst"]:
        keep += ("igst",)
    result["lines"] = [{k: l[k] for k in keep} for l in result["lines"]]
    return result


def _post(db, bill: dict, computed: dict, *, return_no: str, refund_mode: str, cashier_id: int,
          approved_by: int | None, reason: str | None) -> int:
    """Write the return, put the stock back at the saved cost and post the journal. Call inside atomic()."""
    at = now_ist()
    points_reversed = _points_to_reverse(db, bill, computed["refund_amount"])
    return_id = db.execute(
        "INSERT INTO sales_returns(return_no, return_at, bill_id, customer_id, refund_mode, refund_amount, taxable, cgst, "
        "sgst, igst, cogs, reason, cashier_id, approved_by, loyalty_points_reversed) "
        "VALUES (:no, :at, :bill, :cust, :mode, :refund, :taxable, :cgst, :sgst, :igst, :cogs, :reason, :cashier, :approver, :points)",
        {"no": return_no, "at": at, "bill": bill["id"], "cust": bill["customer_id"], "mode": refund_mode,
         "refund": computed["refund_amount"], "taxable": computed["taxable"], "cgst": computed["cgst"],
         "sgst": computed["sgst"], "igst": computed["igst"], "cogs": computed["cogs"], "reason": reason, "cashier": cashier_id,
         "approver": approved_by, "points": points_reversed}).lastrowid
    if points_reversed:
        db.execute(
            "INSERT INTO loyalty_ledger(customer_id, at, points, reason, ref_table, ref_id) "
            "VALUES (:customer, :at, :points, 'return_reversal', 'sales_returns', :return)",
            {"customer": bill["customer_id"], "at": at, "points": -points_reversed, "return": return_id},
        )
    for line in computed["lines"]:
        db.execute(
            "INSERT INTO sales_return_lines(return_id, bill_line_id, item_id, qty_milli, taxable, cgst, sgst, igst, cogs) "
            "VALUES (:r, :bl, :item, :qty, :taxable, :cgst, :sgst, :igst, :cogs)",
            {"r": return_id, "bl": line["bill_line_id"], "item": line["item_id"], "qty": line["qty_milli"],
             "taxable": line["taxable"], "cgst": line["cgst"], "sgst": line["sgst"], "igst": line["igst"], "cogs": line["cogs"]})
        db.execute(
            "INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason, ref_table, "
            "ref_id, user_id) VALUES (:i, :batch, :at, :qty, :value, 'sale_return', 'sales_returns', :ref, :user)",
            {"i": line["stock_item_id"], "batch": line["batch_id"], "at": at, "qty": line["stock_qty"],
             "value": line["cogs"], "ref": return_id, "user": cashier_id})
    # The database checks that the header equals its lines.
    db.execute("UPDATE sales_returns SET status = 'posted' WHERE id = :id", {"id": return_id})
    refund = computed["refund_amount"]
    if refund_mode == "credit_adjust":
        pay_line = ("1200", 0, refund, "customer", bill["customer_id"])
    else:
        pay_line = (REFUND_ACCOUNT[refund_mode], 0, refund, None, None)
    post_journal(
        db, journal_no=f"JE-SRET-{return_id}", entry_date=at[:10], source_type="sales_return", source_ref=str(return_id),
        memo=f"Return {return_no} of invoice {bill['invoice_no']}", posted_by=cashier_id,
        lines=[("4100", computed["taxable"], 0, None, None), ("2100", computed["cgst"], 0, None, None),
               ("2101", computed["sgst"], 0, None, None), ("2102", computed["igst"], 0, None, None), pay_line,
               ("1100", computed["cogs"], 0, None, None), ("5000", 0, computed["cogs"], None, None)])
    return return_id


def create_return(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    digest_body = {k: v for k, v in body.items() if k != "approver_pin"}
    digest = support.request_hash(digest_body)
    refusal = None
    document = None
    with atomic(db, immediate=True):
        _check_actor(db, body["cashier_id"], "Cashier")
        prior = support.replay(db, key, CREATE_RETURN_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        bill = _get_bill(db, body["bill_id"])
        _refuse_incomplete_gst_seller_snapshot(db, bill)
        _check_staff(db, body.get("approved_by"))
        refusal = _verify_approver(db, body["cashier_id"], body.get("approved_by"), body.get("approver_pin"))
        if refusal is None:
            _check_refund_mode(db, bill, body["refund_mode"])
            computed = _compute(db, bill, body["lines"])
            return_no = (gst_supply.next_number(db, "credit_note", now_ist()[:10]) if gst_supply.active(db)
                         else next_document_no(db, "sales_return", "SR-"))
            return_id = _post(db, bill, computed, return_no=return_no, refund_mode=body["refund_mode"],
                              cashier_id=body["cashier_id"], approved_by=body.get("approved_by"), reason=body.get("reason"))
            document = get_return(db, return_id)
            support.finish(db, key=key, endpoint=CREATE_RETURN_ENDPOINT, digest=digest,
                           user_id=body["cashier_id"], action="sales_return", reference=document["return_no"],
                           document=document, amount=document["refund_amount"])
    if refusal is not None:
        raise ServiceError(*refusal)
    return document, False


def void_bill(db, bill_id: int, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    """Void = a posted return of everything not yet returned, plus a bill_voids row."""
    key = support.require_key(idempotency_key)
    digest_body = {k: v for k, v in body.items() if k != "approver_pin"}
    digest_body["bill_id"] = bill_id
    digest = support.request_hash(digest_body)
    refusal = None
    document = None
    with atomic(db, immediate=True):
        _check_actor(db, body["voided_by"], "User")
        prior = support.replay(db, key, VOID_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        bill = _get_bill(db, bill_id)
        _refuse_incomplete_gst_seller_snapshot(db, bill)
        _check_staff(db, body.get("approved_by"))
        refusal = _verify_approver(db, body["voided_by"], body.get("approved_by"), body.get("approver_pin"))
        if refusal is None:
            reason = (body.get("reason") or "").strip()
            if not reason:
                raise ServiceError(422, "A void needs a reason")
            _check_refund_mode(db, bill, body["refund_mode"])
            if db.one("SELECT id FROM bill_voids WHERE bill_id = :b", {"b": bill_id}) is not None:
                raise ServiceError(409, "Bill is already voided")
            left = db.all(
                "SELECT bl.id AS bill_line_id, bl.qty_milli - COALESCE((SELECT SUM(qty_milli) FROM sales_return_lines "
                "WHERE bill_line_id = bl.id), 0) AS qty_milli FROM bill_lines bl WHERE bl.bill_id = :b ORDER BY bl.line_no", {"b": bill_id})
            lines = [l for l in left if l["qty_milli"] > 0]
            if not lines:
                raise ServiceError(400, "Nothing is left to return on this bill")
            computed = _compute(db, bill, lines)
            return_no = (gst_supply.next_number(db, "credit_note", now_ist()[:10]) if gst_supply.active(db)
                         else f"VD-{bill['invoice_no']}-1")
            return_id = _post(db, bill, computed, return_no=return_no, refund_mode=body["refund_mode"],
                              cashier_id=body["voided_by"], approved_by=body.get("approved_by"), reason=reason)
            voided_at = now_ist()
            db.execute(
                "INSERT INTO bill_voids(bill_id, return_id, voided_at, voided_by, approved_by, reason, amount_reversed) "
                "VALUES (:b, :r, :at, :by, :ap, :reason, :amt)",
                {"b": bill_id, "r": return_id, "at": voided_at, "by": body["voided_by"], "ap": body.get("approved_by"),
                 "reason": reason, "amt": computed["refund_amount"]})
            document = {"bill_id": bill_id, "voided_at": voided_at, "voided_by": body["voided_by"],
                        "approved_by": body.get("approved_by"), "reason": reason, "amount_reversed": computed["refund_amount"],
                        "return": get_return(db, return_id)}
            support.finish(db, key=key, endpoint=VOID_ENDPOINT, digest=digest, user_id=body["voided_by"],
                           action="bill_void", reference=bill["invoice_no"], document=document,
                           amount=document["amount_reversed"])
    if refusal is not None:
        raise ServiceError(*refusal)
    return document, False


def record_external_refund_note(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    """D14: a refund on a bill with an Other payment is made outside the app; this only records that it happened.

    One audit row (no return, journal, stock or payment change). Notes plus in-app returns for a bill cannot exceed what was paid on it (net total less credit_due).
    """
    key = support.require_key(idempotency_key)
    digest = support.request_hash(body)
    bill_id = body["bill_id"]
    document = None
    with atomic(db, immediate=True):
        support.require_role(db, body["user_id"], ("owner", "manager"), "Recording user")
        prior = support.replay(db, key, EXTERNAL_REFUND_NOTE_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        bill = _get_bill(db, bill_id)
        if not _has_other_payment(db, bill_id):
            raise ServiceError(409, "An external refund note is only for a bill with an Other payment; "
                                    "refund other bills through a sales return")
        recorded = db.one("SELECT COALESCE(SUM(amount), 0) AS amount FROM audit_log "
                          "WHERE action = 'external_refund_note' AND reference = :r", {"r": bill["invoice_no"]})["amount"]
        returned = db.one("SELECT COALESCE(SUM(refund_amount), 0) AS amount FROM sales_returns "
                          "WHERE bill_id = :b AND status = 'posted'", {"b": bill_id})["amount"]
        paid = bill["net_total"] - bill["credit_due"]                    # what was actually paid at the counter
        if recorded + returned + body["amount"] > paid:
            raise ServiceError(422, "External refund notes plus returns already made in the app cannot add up to more than "
                                    "what was paid on this bill")
        document = {"bill_id": bill_id, "invoice_no": bill["invoice_no"], "amount": body["amount"], "reason": body["reason"],
                    "reference": body["reference"], "recorded_by": body["user_id"], "recorded_at": now_ist()}
        support.finish(db, key=key, endpoint=EXTERNAL_REFUND_NOTE_ENDPOINT, digest=digest, user_id=body["user_id"],
                       action="external_refund_note", reference=bill["invoice_no"], document=document, amount=body["amount"])
    return document, False
