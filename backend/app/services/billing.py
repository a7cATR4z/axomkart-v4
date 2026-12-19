"""Sales billing core (Module 5): price a bill, take stock out at weighted-average cost, record payments, post the journal.

One call creates and posts a bill inside a single transaction. The database checks that the header equals its lines and
that the payments add up to the net total. Offers, loyalty, returns and voids are not part of this module.
"""
import json
import unicodedata

from app.services.errors import ServiceError
from app.services import c6_support as support
from app.services import auth, customer_receipts, gst_document_titles, gst_supply, uqc_map
from app.services.gst_supply import late_credit_note_warning
from app.services.gst_states import state_name
from app.services.ledger import atomic, now_ist, post_journal, require_active_user
from app.services.money import div_half_up
from app.services.place_of_supply import place_of_supply_check, shop_state_code
from app.services.sales_math import bill_round_off, sale_line_amounts

PAY_ACCOUNT = {"cash": "1000", "upi": "1010", "card": "1010", "other": "1010"}
PAYMENT_REF_MAX = 100
PAYMENT_REF_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
PAYMENT_REF_VISUALLY_BLANK = frozenset("\u115f\u1160\u2800\u3164\uffa0")
PAYMENT_REF_BASE_CATEGORIES = frozenset({
    "Lu", "Ll", "Lt", "Lm", "Lo", "Nd", "Nl", "No",
    "Pc", "Pd", "Ps", "Pe", "Pi", "Pf", "Po", "Sm", "Sc", "Sk", "So",
})
HEADER_COLUMNS = ("id, invoice_no, bill_at, customer_id, cashier_id, tax_mode, taxable, cgst, sgst, igst, "
                  "round_off, net_total, credit_due, status")
LINE_COLUMNS = ("id, bill_id, line_no, item_id, product, hsn, batch_id, qty_milli, unit_price, discount, taxable, "
                "gst_rate_bp, cgst, sgst, igst, line_total, unit_cost, cogs")


def _yes(value) -> bool:
    return str(value).strip().lower() in ("yes", "true", "1")


def _settings(db) -> dict:
    rows = db.all("SELECT key, value FROM settings WHERE key IN "
                  "('tax_mode_default', 'round_bills_to_rupee', 'round_noncash_too', "
                  "'discount_cashier_limit_bp', 'discount_max_bp')")
    return {r["key"]: r["value"] for r in rows}


def _setting_bp(settings: dict, key: str, default: int, maximum: int) -> int:
    value = settings.get(key)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if 0 <= parsed <= maximum else default


def get_bill(db, bill_id: int) -> dict:
    header = db.one(f"SELECT {HEADER_COLUMNS} FROM bills WHERE id = :id", {"id": bill_id})
    if header is None:
        raise ServiceError(404, "Bill not found")
    header["voided"] = db.one("SELECT 1 AS found FROM bill_voids WHERE bill_id = :id", {"id": bill_id}) is not None
    returned_qty = (
        "COALESCE((SELECT SUM(srl.qty_milli) FROM sales_return_lines srl "
        "JOIN sales_returns sr ON sr.id=srl.return_id AND sr.status='posted' "
        "WHERE srl.bill_line_id=bl.id),0)"
    )
    qualified_line_columns = ", ".join(f"bl.{column.strip()}" for column in LINE_COLUMNS.split(","))
    header["lines"] = db.all(
        f"SELECT {qualified_line_columns}, i.unit AS unit, {returned_qty} AS returned_qty_milli, "
        f"bl.qty_milli - {returned_qty} AS returnable_qty_milli "
        "FROM bill_lines bl LEFT JOIN items i ON i.id = bl.item_id WHERE bl.bill_id = :id ORDER BY bl.line_no",
        {"id": bill_id},
    )
    header["payments"] = db.all(
        "SELECT id, mode, amount, ref, tendered, "
        "CASE WHEN tendered IS NULL THEN NULL ELSE tendered - amount END AS change "
        "FROM payments WHERE bill_id = :id ORDER BY id", {"id": bill_id})
    settlement = db.one("SELECT allocated, credit_adjusted, outstanding FROM bill_outstanding WHERE bill_id = :id",
                        {"id": bill_id})
    if settlement is not None:
        header["credit_allocated"] = settlement["allocated"]
        header["credit_adjusted"] = settlement["credit_adjusted"]
        header["credit_outstanding"] = settlement["outstanding"]
    header["change_due"] = sum(p["change"] or 0 for p in header["payments"])
    snapshot = db.one("SELECT * FROM bill_gst WHERE bill_id = :id", {"id": bill_id})
    if snapshot is not None:          # legacy bills keep exactly the shape they had
        header["gst"] = snapshot
        warning = late_credit_note_warning(str(header["bill_at"])[:10], now_ist()[:10])
        if warning:
            header["late_credit_note_warning"] = warning
        saved = {r["id"]: r for r in db.all("SELECT id, tax_class, uqc_code, unit_label FROM bill_lines WHERE bill_id = :id",
                                            {"id": bill_id})}
        for line in header["lines"]:
            extra = saved[line["id"]]
            line.update(tax_class=extra["tax_class"], uqc_code=extra["uqc_code"], unit=extra["unit_label"])
    return header


# The label the bill list shows for a bill with no customer. Keep it the same as who() in frontend/bills.js.
WALK_IN_LABEL = "Walk-in customer"


def _bill_search_clause(db, search: str | None, params: dict) -> str | None:
    """SQL condition for the bill-history search box, or None when there is nothing to search for.

    A plain, case-insensitive substring match (no LIKE, so '%' and '_' are ordinary characters) on the invoice number,
    the customer's name, and the walk-in label for bills that have no customer. Customer names are folded in Python so
    accents and non-English letters match in any case; SQLite's own lower() only folds A-Z.
    """
    term = (search or "").strip().lower()
    if not term:
        return None
    parts = ["instr(lower(bills.invoice_no), :search_term) > 0"]
    params["search_term"] = term
    matching = [row["id"] for row in db.all("SELECT id, name FROM customers") if term in str(row["name"]).lower()]
    if matching:
        parts.append("bills.customer_id IN (SELECT value FROM json_each(:search_customer_ids))")
        params["search_customer_ids"] = json.dumps(matching)
    if term in WALK_IN_LABEL.lower():
        parts.append("bills.customer_id IS NULL")
    return "(" + " OR ".join(parts) + ")"


def list_bills(db, customer_id: int | None, limit: int, search: str | None = None) -> list[dict]:
    sql, params = (f"SELECT {HEADER_COLUMNS}, EXISTS(SELECT 1 FROM bill_voids v WHERE v.bill_id = bills.id) AS voided "
                   ", COALESCE((SELECT SUM(srl.qty_milli) FROM sales_return_lines srl "
                   "JOIN sales_returns sr ON sr.id = srl.return_id AND sr.status = 'posted' "
                   "JOIN bill_lines bl ON bl.id = srl.bill_line_id WHERE bl.bill_id = bills.id), 0) AS returned_qty_milli "
                   ", COALESCE((SELECT SUM(bl.qty_milli) FROM bill_lines bl WHERE bl.bill_id = bills.id), 0) AS sold_qty_milli "
                   ", (SELECT c.name FROM customers c WHERE c.id = bills.customer_id) AS customer_name "
                   "FROM bills"), {"limit": limit}
    conditions = []
    if customer_id is not None:
        conditions.append("customer_id = :c")
        params["c"] = customer_id
    clause = _bill_search_clause(db, search, params)
    if clause:
        conditions.append(clause)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    return db.all(sql + " ORDER BY id DESC LIMIT :limit", params)


def _allocate_batches(db, lines: list[dict], today: str) -> dict[int, list[tuple[int, int]]]:
    """Plan, for each line marked auto_batch, which batches it draws on: {line number: [(batch_id, qty_milli), ...]},
    earliest expiry first (no expiry date last). It only plans; the line is priced once and then split (_split_line).

    Only unexpired batches that still hold stock are used, after what the bill's own named-batch lines already draw. A
    pack draws whole packs from its base item's batches. If the batches cannot cover the quantity the bill is refused;
    nothing is borrowed from stock that is in no batch. Lines without auto_batch are not in the plan.
    """
    plans: dict[int, list[tuple[int, int]]] = {}
    if not any(l.get("auto_batch") for l in lines):
        return plans
    info: dict[int, dict | None] = {}

    def item_of(item_id):
        if item_id not in info:
            info[item_id] = db.one("SELECT i.id, i.sku, i.allow_fraction, i.base_item_id, i.base_units_milli, "
                                   "COALESCE(b.track_expiry, i.track_expiry) AS track_expiry "
                                   "FROM items i LEFT JOIN items b ON b.id = i.base_item_id WHERE i.id = :id", {"id": item_id})
        return info[item_id]

    def stock_units(item, qty):
        return qty * item["base_units_milli"] // 1000 if item["base_item_id"] is not None else qty

    drawn: dict[int, int] = {}
    for line in lines:
        item = item_of(line["item_id"])
        if item is not None and line.get("batch_id") is not None:
            drawn[line["batch_id"]] = drawn.get(line["batch_id"], 0) + stock_units(item, line["qty_milli"])
    for number, line in enumerate(lines, start=1):
        item = item_of(line["item_id"])
        if not line.get("auto_batch") or item is None:            # a missing item is reported by the pricing loop
            continue
        if line.get("batch_id") is not None:
            raise ServiceError(400, f"Line {number}: choose a batch or earliest-expiry-first, not both")
        if not item["track_expiry"]:                              # nothing to choose: sold from stock as before
            continue
        stock_item = item["base_item_id"] if item["base_item_id"] is not None else item["id"]
        candidates = db.all(
            "SELECT batch_id, qty_milli FROM batch_stock WHERE item_id = :i AND qty_milli > 0 "
            "AND (expiry_date IS NULL OR expiry_date >= :today) ORDER BY expiry_date IS NULL, expiry_date, batch_id",
            {"i": stock_item, "today": today})
        remaining, parts, available = line["qty_milli"], [], 0
        for cand in candidates:
            free = cand["qty_milli"] - drawn.get(cand["batch_id"], 0)
            if free <= 0:
                continue
            cap = free * 1000 // item["base_units_milli"] if item["base_item_id"] is not None else free
            if not item["allow_fraction"]:
                cap -= cap % 1000
            available += cap
            take = min(remaining, cap)
            if take > 0:
                parts.append((cand["batch_id"], take))
                drawn[cand["batch_id"]] = drawn.get(cand["batch_id"], 0) + stock_units(item, take)
                remaining -= take
        if remaining > 0:
            raise ServiceError(400, f"Line {number}: not enough unexpired stock of {item['sku']} in batches "
                                    f"({available} available, {line['qty_milli']} needed, in sale units)")
        plans[number] = parts
    return plans


def _share(total: int, before: int, after: int, whole: int) -> int:
    """The part of `total` that falls between two cumulative quantities. Differences of cumulative half-up roundings, so
    the parts always add up to `total` exactly and the last part takes whatever rounding left."""
    return div_half_up(total * after, whole) - div_half_up(total * before, whole)


def _split_line(base: dict, amounts: dict, parts: list[tuple[int, int]], item: dict) -> list[dict]:
    """Split one priced line across batches. The line was priced once; each batch line gets its quantity's share of
    those amounts, so the lines add up to exactly what the single line came to (same discount, tax and total)."""
    whole, done, out = base["qty_milli"], 0, []
    for batch_id, take in parts:
        shares = {k: _share(amounts[k], done, done + take, whole)
                  for k in ("gross", "taxable", "cgst", "sgst", "igst", "discount", "whole_bill_discount_paise")}
        line_total = shares["taxable"] + shares["cgst"] + shares["sgst"] + shares["igst"]
        pack = item["base_item_id"] is not None
        out.append({**base, **shares, "qty_milli": take, "batch_id": batch_id, "line_total": line_total,
                    "stock_qty": take * item["base_units_milli"] // 1000 if pack else take})
        done += take
    return out


def _gst_context(db, body: dict, at: str) -> dict | None:
    """The GST snapshot for this sale, or None before the cutover."""
    if not gst_supply.active(db, at):
        if body.get("supply") is not None:
            raise ServiceError(409, "GST delivery details are not in use until the GST cutover")
        return None
    customer = None
    if body.get("customer_id") is not None:
        customer = db.one("SELECT id, name, address, gstin FROM customers WHERE id = :id", {"id": body["customer_id"]})
    return gst_supply.resolve(db, body.get("supply"), customer)


def _price(db, body: dict, at: str) -> dict:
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

    gst = _gst_context(db, body, at)
    interstate = gst is not None and gst["supply_type"] == "inter"
    today = at[:10]
    base_lines = []
    plans = _allocate_batches(db, body["lines"], today)
    discount_max = _setting_bp(settings, "discount_max_bp", 9999, 9999)
    for number, line in enumerate(body["lines"], start=1):
        item = db.one(
            "SELECT i.id, i.sku, i.name, i.active, i.allow_fraction, i.gst_rate_bp, i.hsn, i.sell_price, i.cost_price, "
            "i.base_item_id, i.base_units_milli, i.unit, i.tax_class, b.cost_price AS base_cost_price "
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
        discount_bp = line.get("discount_bp") or 0
        if discount_bp > discount_max:
            raise ServiceError(400, f"Line {number}: discount exceeds the configured maximum of {discount_max} basis points")
        amounts = sale_line_amounts(line["qty_milli"], price, discount_bp, item["gst_rate_bp"], tax_mode, interstate)
        priced_line = {
            "item": item, "item_id": item["id"], "product": item["name"], "hsn": item["hsn"],
            "batch_id": line.get("batch_id"), "qty_milli": line["qty_milli"], "unit_price": price,
            "discount_bp": discount_bp, "gst_rate_bp": item["gst_rate_bp"],
            "stock_item_id": item["base_item_id"] if pack else item["id"], "stock_qty": stock_qty,
            "whole_bill_discount_paise": 0, **amounts,
        }
        base_lines.append(priced_line)

    whole_discount = body.get("whole_bill_discount_paise", 0)
    weights = [line["gross"] - line["discount"] for line in base_lines]
    eligible_total = sum(weights)
    if whole_discount >= eligible_total and whole_discount > 0:
        raise ServiceError(400, "Whole-bill discount must leave at least one paisa payable")
    allocations = [0] * len(base_lines)
    if whole_discount:
        shares_and_remainders = []
        allocated = 0
        for index, weight in enumerate(weights):
            share, remainder = divmod(whole_discount * weight, eligible_total)
            allocations[index] = share
            allocated += share
            shares_and_remainders.append((remainder, index))
        left = whole_discount - allocated
        for _remainder, index in sorted(shares_and_remainders, key=lambda pair: (-pair[0], pair[1]))[:left]:
            allocations[index] += 1

    lines = []
    approval_lines = []
    for number, (line, allocation) in enumerate(zip(base_lines, allocations), start=1):
        before_discount = line["gross"]
        combined_discount = line["discount"] + allocation
        remaining = before_discount - combined_discount
        if remaining <= 0:
            raise ServiceError(400, f"Line {number}: discount must leave at least one paisa payable")
        approval_lines.append({"gross": before_discount, "discount": combined_discount})
        amounts = sale_line_amounts(1000, remaining, 0, line["gst_rate_bp"], tax_mode, interstate)
        amounts["gross"] = before_discount
        amounts["discount"] = combined_discount
        amounts["whole_bill_discount_paise"] = allocation
        line.update(amounts)
        line["gross"] = before_discount
        line["discount"] = combined_discount
        line["whole_bill_discount_paise"] = allocation
        lines.extend(_split_line(line, amounts, plans[number], line["item"]) if number in plans else [line])

    totals = {k: sum(l[k] for l in lines) for k in ("taxable", "cgst", "sgst", "igst")}
    sum_of_lines = sum(l["line_total"] for l in lines)
    # A bill counts as "cash" when any payment is cash; a preview with no payments assumes cash.
    modes = [p["mode"] for p in body.get("payments") or []]
    is_cash = "cash" in modes if modes else True
    # Bill-level rounding remains a legacy pre-cutover behavior. New GST-cutover
    # bills keep exact paise; returns for existing rounded bills are handled by
    # the separately approved legacy policy.
    round_it = gst is None and _yes(settings.get("round_bills_to_rupee")) and (is_cash or _yes(settings.get("round_noncash_too")))
    round_off = bill_round_off(sum_of_lines, round_it)
    if gst is not None:
        thresholds = gst_supply.buyer_details_thresholds(lines)
        gst_supply.check_full_details(gst, thresholds["app_capture_paise"])
        _check_title_readiness(gst, lines)
    return {"gst": gst, "tax_mode": tax_mode, "customer_id": body.get("customer_id"),
            "gross_total": sum(l["gross"] for l in lines),
            "whole_bill_discount_paise": whole_discount, "discount_total": sum(l["discount"] for l in lines),
            "_approval_lines": approval_lines,
            "lines": lines, **totals, "sum_of_lines": sum_of_lines,
            "round_off": round_off, "net_total": sum_of_lines + round_off}


def _line_class(line: dict) -> str | None:
    """A rate above 0 is taxable; a 0% item carries the class from the item master, or None while unresolved."""
    return "taxable" if line["gst_rate_bp"] > 0 else line["item"]["tax_class"]


def _check_title_readiness(gst: dict, lines: list[dict]) -> None:
    """Refuse a version-2 basket that cannot have a final GST title, before the bill is written.

    Version 1 is the historical snapshot path and stays ungated. Any other version uses the exact
    dispatcher, so an unknown future version is refused rather than printed under the wrong policy.
    """
    rules_version = gst.get("rules_version")
    historical = isinstance(rules_version, int) and not isinstance(rules_version, bool) and rules_version == 1
    if historical:
        return
    outcome = gst_document_titles.resolve_for_version(
        [{"tax_class": _line_class(line)} for line in lines],
        gst.get("recipient_type"),
        rules_version,
    )
    if not outcome.ok:
        raise ServiceError(409, f"This sale cannot be completed: {outcome.reason}")


def _discount_exceeds_limit(priced: dict, limit: int) -> bool:
    lines = priced.get("_approval_lines") or priced["lines"]
    line_over = any(line["discount"] > (limit * line["gross"] + 9999) // 10000 for line in lines)
    bill_gross = sum(line["gross"] for line in lines)
    total_over = priced["discount_total"] > (limit * bill_gross + 9999) // 10000
    return line_over or total_over


def _approval_required(db, body: dict, priced: dict) -> tuple[bool, int, str]:
    actor_id = body["cashier_id"]
    actor = db.one("SELECT role FROM users WHERE id = :id", {"id": actor_id})
    if actor is None:
        raise ServiceError(400, "Cashier not found")
    if actor["role"] in ("owner", "manager"):
        return False, 1000, actor["role"]
    limit = _setting_bp(_settings(db), "discount_cashier_limit_bp", 1000, 10000)
    return _discount_exceeds_limit(priced, limit), limit, actor["role"]


def _discount_approval(db, body: dict, priced: dict, required: bool, actor_role: str) -> tuple[int | None, tuple[int, str] | None]:
    """Return (approver id for audit, refusal) without raising inside the transaction."""
    if not required:
        if actor_role in ("owner", "manager"):
            limit = _setting_bp(_settings(db), "discount_cashier_limit_bp", 1000, 10000)
            if _discount_exceeds_limit(priced, limit):
                return body["cashier_id"], None
        return None, None
    actor_id = body["cashier_id"]
    approver_id = body.get("discount_approved_by")
    if approver_id is None and actor_role in ("owner", "manager"):
        approver_id = actor_id
    elif approver_id is None:
        return None, (400, "A high discount needs owner or manager approval")

    approver = db.one("SELECT role, active FROM users WHERE id = :id", {"id": approver_id})
    if approver is None or not approver["active"] or approver["role"] not in ("owner", "manager"):
        return None, (403, "Discount approver must be an active owner or manager")
    if approver_id != actor_id:
        refusal = auth.verify_approver_in_transaction(db, approver_id=approver_id, pin=body.get("approver_pin"))
        if refusal:
            return None, refusal
    return approver_id, None


def _customer_check(db, body: dict) -> tuple[dict | None, dict]:
    customer = None
    if body.get("customer_id") is not None:
        customer = db.one("SELECT id, code, gstin FROM customers WHERE id = :id", {"id": body["customer_id"]})
    return customer, place_of_supply_check(customer["gstin"] if customer else None, shop_state_code(db))


def _place_of_supply_approval(db, body: dict, check: dict, actor_role: str,
                              discount_approver: int | None) -> tuple[int | None, tuple[int, str] | None]:
    """Owner rule (2026-11-27): an out-of-state or unreadable buyer GSTIN needs owner/manager approval.

    Return (approver id for the log, refusal) without raising inside the transaction, like _discount_approval.
    A same-state bill ignores any approver sent with it.
    """
    if check["status"] != "needs_approval":
        return None, None
    actor_id = body["cashier_id"]
    approver_id = body.get("place_of_supply_approved_by")
    if approver_id is None and actor_role in ("owner", "manager"):
        approver_id = actor_id
    elif approver_id is None:
        return None, (400, check["message"])
    approver = db.one("SELECT role, active FROM users WHERE id = :id", {"id": approver_id})
    if approver is None or not approver["active"] or approver["role"] not in ("owner", "manager"):
        return None, (403, "Place-of-supply approver must be an active owner or manager")
    if approver_id != actor_id:
        if discount_approver is not None and discount_approver != actor_id and discount_approver != approver_id:
            return None, (400, "Use one approver for both approvals: the discount and the buyer GSTIN state.")
        if discount_approver != approver_id:
            refusal = auth.verify_approver_in_transaction(db, approver_id=approver_id, pin=body.get("approver_pin"))
            if refusal:
                return None, refusal
    return approver_id, None


def _stock_shortfalls(db, lines: list[dict]) -> list[dict]:
    """Stock items this bill would take below what is on hand, read-only: the same test _take_stock applies line by line
    (need > on_hand), added up per stock item because a pack and its base item, or two lines of one item, share the stock.
    Used by the preview (so the screen can ask for approval first) and by the override audit row."""
    needed: dict[int, int] = {}
    for line in lines:
        needed[line["stock_item_id"]] = needed.get(line["stock_item_id"], 0) + line["stock_qty"]
    out = []
    for stock_item_id, need in needed.items():
        row = db.one("SELECT qty_milli FROM stock_valuation WHERE item_id = :i", {"i": stock_item_id})
        on_hand = row["qty_milli"] if row else 0
        if need > on_hand:
            item = db.one("SELECT sku, name FROM items WHERE id = :i", {"i": stock_item_id})
            out.append({"item_id": stock_item_id, "sku": item["sku"], "name": item["name"],
                        "on_hand_milli": on_hand, "needed_milli": need})
    return out


def preview(db, body: dict) -> dict:
    """What the screen shows before payment. Nothing is saved."""
    at = now_ist()
    today = at[:10]
    priced = _price(db, body, at)
    _check_batches(db, priced["lines"], today)
    required, _limit, _role = _approval_required(db, body, priced)
    shortfalls = _stock_shortfalls(db, priced["lines"])
    keep = ("item_id", "product", "batch_id", "qty_milli", "unit_price", "discount_bp", "gross", "discount",
            "whole_bill_discount_paise", "taxable",
            "gst_rate_bp", "cgst", "sgst", "line_total")
    gst = priced.pop("gst")
    if gst is not None:
        keep += ("igst",)
    priced["lines"] = [{k: l[k] for k in keep} for l in priced["lines"]]
    priced.pop("_approval_lines", None)
    priced["approval_required"] = required
    priced["stock_shortfalls"] = shortfalls
    if gst is None:
        priced["place_of_supply_check"] = _customer_check(db, body)[1]
    else:
        priced["place_of_supply_check"] = {"status": "ok"}
        priced["gst"] = {"supply_type": gst["supply_type"], "pos_state_code": gst["pos_state_code"],
                         "pos_state_name": state_name(gst["pos_state_code"]), "recipient_type": gst["recipient_type"]}
    return priced


def _check_other_reference(raw_ref) -> str:
    if raw_ref is None:
        raw_ref = ""
    if not isinstance(raw_ref, str):
        raise ServiceError(422, "A payment reference must be text")
    ref = raw_ref.strip()
    if not ref:
        raise ServiceError(422, "An Other payment needs a reference, such as a transfer, cheque or wallet transaction ID")
    if any(unicodedata.category(ch) == "Cc" for ch in ref):
        raise ServiceError(422, "An Other payment reference cannot contain control characters")
    if any(ch in PAYMENT_REF_BIDI_CONTROLS for ch in ref):
        raise ServiceError(422, "An Other payment reference cannot contain bidirectional control characters")
    if not any(
        ch not in PAYMENT_REF_VISUALLY_BLANK and unicodedata.category(ch) in PAYMENT_REF_BASE_CATEGORIES
        for ch in ref
    ):
        raise ServiceError(422, "An Other payment reference must contain visible characters")
    if len(ref) > PAYMENT_REF_MAX:
        raise ServiceError(422, f"A payment reference can be at most {PAYMENT_REF_MAX} characters")
    return ref


def _check_payments(body: dict, priced: dict) -> list[dict]:
    payments = body.get("payments")
    if not payments:
        raise ServiceError(422, "At least one payment is required")
    modes = [p["mode"] for p in payments]
    if len(set(modes)) != len(modes):
        raise ServiceError(422, "Use one payment row per mode")
    checked = []
    for p in payments:
        if p.get("tendered") is not None and (p["mode"] != "cash" or p["tendered"] < p["amount"]):
            raise ServiceError(422, "Tendered applies to cash only and cannot be less than the cash amount")
        # Reference validation is Other-only on purpose: non-Other modes keep the pre-slice baseline
        # 58f7c2f API acceptance and stored values, intentionally differing from 0ab084d.
        checked.append(p if p["mode"] != "other" else {**p, "ref": _check_other_reference(p.get("ref"))})
    paid = sum(p["amount"] for p in checked)
    if paid != priced["net_total"]:
        raise ServiceError(400, f"Payments add up to {paid} paise but the bill net total is {priced['net_total']} paise")
    if "credit" in modes and body.get("customer_id") is None:
        raise ServiceError(400, "A credit payment needs a customer")
    return checked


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


def _check_batches(db, lines: list[dict], today: str) -> None:
    """Server-side batch rules; the screen's batch picker is a convenience, not the control.

    An item that tracks expiry must be sold from a batch: one the cashier names, or earliest-expiry-first (auto_batch), which
    the server turns into named batches before this check. Any batch that is named must belong to the item the stock
    comes from (a pack uses its base item), must not have expired, and must hold enough, counting every line of this bill
    that draws on it. These checks apply to a manager override too: a batch never goes below zero.

    An item that does not track expiry may be sold without a batch, but not while a batch of it holds expired stock: that
    stock has to be written off (or the sale made from a named, unexpired batch) first, so expired goods are never sold
    by leaving the batch out.
    """
    drawn: dict[int, int] = {}
    for number, line in enumerate(lines, start=1):
        stock_item = db.one("SELECT sku, track_expiry FROM items WHERE id = :id", {"id": line["stock_item_id"]})
        batch_id = line["batch_id"]
        if batch_id is None:
            if stock_item["track_expiry"]:
                raise ServiceError(400, f"Line {number}: {stock_item['sku']} tracks expiry; choose a batch to sell from")
            expired = db.one(
                "SELECT batch_no, expiry_date FROM batch_stock WHERE item_id = :i AND qty_milli > 0 "
                "AND expiry_date IS NOT NULL AND expiry_date < :today ORDER BY expiry_date LIMIT 1",
                {"i": line["stock_item_id"], "today": today})
            if expired:
                raise ServiceError(400, f"Line {number}: {stock_item['sku']} has expired stock in batch {expired['batch_no']} "
                                        f"(expired {expired['expiry_date']}); write it off before selling without a batch")
            continue
        batch = db.one("SELECT item_id, batch_no, expiry_date FROM item_batches WHERE id = :id", {"id": batch_id})
        if batch is None or batch["item_id"] != line["stock_item_id"]:
            raise ServiceError(400, f"Line {number}: batch does not belong to this item (batches are kept on the base item)")
        if batch["expiry_date"] and batch["expiry_date"] < today:
            raise ServiceError(400, f"Line {number}: batch {batch['batch_no']} expired on {batch['expiry_date']}")
        drawn[batch_id] = drawn.get(batch_id, 0) + line["stock_qty"]
        held = db.one("SELECT qty_milli FROM batch_stock WHERE batch_id = :id", {"id": batch_id})["qty_milli"]
        if drawn[batch_id] > held:
            raise ServiceError(400, f"Line {number}: batch {batch['batch_no']} holds only {held}, {drawn[batch_id]} needed")


CREATE_ENDPOINT = "POST /api/bills"


def _save_delivery(db, body: dict, gst: dict, invoice_no: str) -> None:
    """The cashier's explicit choice: only the two delivery columns change, in the sale's own transaction."""
    customer_id = body.get("customer_id")
    if customer_id is None or not gst["delivery_address"]:
        raise ServiceError(400, "Saving a delivery address needs a customer and a delivery address")
    db.execute("UPDATE customers SET delivery_address = :a, delivery_state_code = :s WHERE id = :id",
               {"a": gst["delivery_address"], "s": gst["delivery_state_code"], "id": customer_id})
    support.audit(db, user_id=body["cashier_id"], action="customer_delivery_address_saved", reference=invoice_no,
                  details={"customer_id": customer_id, "delivery_state_code": gst["delivery_state_code"]})


def create_bill(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    # "supply" is left out when absent, so requests saved before this field existed still replay.
    digest_body = {k: v for k, v in body.items() if k != "approver_pin" and not (k == "supply" and v is None)}
    digest = support.request_hash(digest_body)
    refusal = None
    document = None
    with atomic(db, immediate=True):
        require_active_user(db, body["cashier_id"], "Cashier")
        role = db.one("SELECT role FROM users WHERE id = :id", {"id": body["cashier_id"]})["role"]
        if role == "viewer":
            raise ServiceError(400, "A viewer cannot create bills")
        prior = support.replay(db, key, CREATE_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        document, refusal = _create_bill_locked(db, body)
        if refusal is None:
            support.finish(db, key=key, endpoint=CREATE_ENDPOINT, digest=digest, user_id=body["cashier_id"],
                           action="sale", reference=document["invoice_no"], document=document,
                           amount=document["net_total"])
    if refusal is not None:
        raise ServiceError(*refusal)
    return document, False


def _create_bill_locked(db, body: dict) -> tuple[dict | None, tuple[int, str] | None]:
    require_active_user(db, body["cashier_id"], "Cashier")
    role = db.one("SELECT role FROM users WHERE id = :id", {"id": body["cashier_id"]})["role"]
    if role == "viewer":
        raise ServiceError(400, "A viewer cannot create bills")
    override_by = body.get("override_by")
    if override_by is not None:
        require_active_user(db, override_by, "Override user")
        if db.one("SELECT role FROM users WHERE id = :id", {"id": override_by})["role"] not in ("manager", "owner"):
            raise ServiceError(400, "Only a manager or owner can override")

    moved_at = now_ist()
    today = moved_at[:10]
    priced = _price(db, body, moved_at)
    gst = priced["gst"]
    approval_required, _limit, actor_role = _approval_required(db, body, priced)
    approved_by, refusal = _discount_approval(db, body, priced, approval_required, actor_role)
    if refusal is not None:
        return None, refusal
    customer, pos_check = _customer_check(db, body)
    if gst is not None:
        pos_check = {"status": "ok"}          # tax follows place of supply; there is nothing to approve
    pos_approved_by, refusal = _place_of_supply_approval(db, body, pos_check, actor_role, approved_by)
    if refusal is not None:
        return None, refusal
    payments = _check_payments(body, priced)
    _check_batches(db, priced["lines"], today)
    override_shortfalls = _stock_shortfalls(db, priced["lines"]) if override_by is not None else []
    customer_id = body.get("customer_id")
    credit_due = sum(p["amount"] for p in payments if p["mode"] == "credit")

    invoice_no = _next_invoice_no(db) if gst is None else gst_supply.next_number(db, "sale_invoice", today)
    bill_id = db.execute(
        "INSERT INTO bills(invoice_no, bill_at, customer_id, cashier_id, tax_mode, taxable, cgst, sgst, igst, "
        "round_off, net_total, credit_due) VALUES (:inv, :at, :cust, :cashier, :mode, :taxable, :cgst, :sgst, "
        ":igst, :ro, :net, :credit)",
        {"inv": invoice_no, "at": moved_at, "cust": body.get("customer_id"), "cashier": body["cashier_id"],
         "mode": priced["tax_mode"], "taxable": priced["taxable"], "cgst": priced["cgst"], "sgst": priced["sgst"],
         "igst": priced["igst"], "ro": priced["round_off"], "net": priced["net_total"], "credit": credit_due},
    ).lastrowid
    units = {}
    if gst is not None:
        db.execute(f"INSERT INTO bill_gst(bill_id, {', '.join(gst)}) VALUES (:bill_id, {', '.join(':' + k for k in gst)})",
                   {**gst, "bill_id": bill_id})
        units = uqc_map.load_rows(db)[0]
    total_cogs = 0
    for number, line in enumerate(priced["lines"], start=1):
        cogs = _take_stock(db, line, bill_id, moved_at, body["cashier_id"], override_by)
        total_cogs += cogs
        unit_label = line["item"]["unit"] if gst is not None else None
        uqc = uqc_map.resolve(units.get(uqc_map.normalize_unit_key(unit_label), []), today) if gst is not None else None
        db.execute(
            "INSERT INTO bill_lines(bill_id, line_no, item_id, product, hsn, batch_id, qty_milli, unit_price, "
            "discount, taxable, gst_rate_bp, cgst, sgst, igst, line_total, unit_cost, cogs, tax_class, uqc_code, unit_label) "
            "VALUES (:bill, :no, :item, :product, :hsn, :batch, :qty, :price, :discount, :taxable, :rate, :cgst, :sgst, "
            ":igst, :total, :unit_cost, :cogs, :tax_class, :uqc, :unit_label)",
            {"bill": bill_id, "no": number, "item": line["item_id"], "product": line["product"], "hsn": line["hsn"],
             "batch": line["batch_id"], "qty": line["qty_milli"], "price": line["unit_price"],
             "discount": line["discount"], "taxable": line["taxable"], "rate": line["gst_rate_bp"],
             "cgst": line["cgst"], "sgst": line["sgst"], "igst": line["igst"], "total": line["line_total"],
             "unit_cost": div_half_up(cogs * 1000, line["qty_milli"]), "cogs": cogs,
             "tax_class": _line_class(line) if gst is not None else None, "uqc": uqc, "unit_label": unit_label})
    for p in payments:
        db.execute("INSERT INTO payments(bill_id, mode, amount, ref, tendered) VALUES (:b, :m, :a, :r, :t)",
                   {"b": bill_id, "m": p["mode"], "a": p["amount"], "r": p.get("ref"), "t": p.get("tendered")})
    # The database checks that the header equals its lines and that payments equal the net total.
    db.execute("UPDATE bills SET status = 'posted' WHERE id = :id", {"id": bill_id})
    if customer_id is not None and credit_due:
        # Money already received is applied first (unchanged); unused return credit covers only what is left.
        receipt_allocated = customer_receipts.apply_on_account_to_bill(db, bill_id, customer_id, credit_due,
                                                                      body["cashier_id"], moved_at)
        customer_receipts.apply_return_credit_to_bill(db, bill_id, customer_id, credit_due - receipt_allocated,
                                                      body["cashier_id"], moved_at, invoice_no)

    journal = []
    for p in payments:
        if p["mode"] == "credit":
            journal.append(("1200", p["amount"], 0, "customer", customer_id))
        else:
            journal.append((PAY_ACCOUNT[p["mode"]], p["amount"], 0, None, None))
    ro = priced["round_off"]
    journal += [("4000", 0, priced["taxable"], None, None), ("2100", 0, priced["cgst"], None, None),
                ("2101", 0, priced["sgst"], None, None), ("2102", 0, priced["igst"], None, None),
                ("4900", max(-ro, 0), max(ro, 0), None, None),
                ("5000", total_cogs, 0, None, None), ("1100", 0, total_cogs, None, None)]
    post_journal(db, journal_no=f"JE-SALE-{bill_id}", entry_date=today, source_type="sale", source_ref=str(bill_id),
                 memo=f"Sale invoice {invoice_no}", posted_by=body["cashier_id"], lines=journal)
    if gst is not None and (body.get("supply") or {}).get("save_delivery_to_customer"):
        _save_delivery(db, body, gst, invoice_no)
    document = get_bill(db, bill_id)
    if approved_by is not None:
        support.audit(db, user_id=approved_by, action="bill_discount_approved", reference=invoice_no,
                      details={"approved_by": approved_by, "cashier_id": body["cashier_id"],
                               "discount_paise": priced["discount_total"]},
                      amount=priced["discount_total"])
    if override_shortfalls:
        support.audit(db, user_id=override_by, action="bill_stock_override_approved", reference=invoice_no,
                      details={"approved_by": override_by, "cashier_id": body["cashier_id"],
                               "lines": [{k: v for k, v in s.items() if k != "name"} for s in override_shortfalls]})
    if pos_approved_by is not None:
        support.audit(db, user_id=pos_approved_by, action="bill_gstin_other_state_approved", reference=invoice_no,
                      details={"customer_id": customer["id"], "customer_code": customer["code"],
                               "gstin": "".join(str(customer["gstin"] or "").split()).upper(),
                               "buyer_state": pos_check["buyer_state"], "shop_state": pos_check["shop_state"],
                               "reason": pos_check["reason"], "cashier_id": body["cashier_id"],
                               "approved_by": pos_approved_by},
                      amount=priced["net_total"])
    return document, None
