"""Stock adjustments and wastage (C5).

One request is one document: every stock movement and the single journal entry are written in one transaction, so a
failure anywhere leaves nothing behind. Stock stays derived from immutable stock_movements; there is no header table,
so the document is the set of movements that share ref_table 'stock_adjustment' and the same ref_id.

Accounting (owner-accepted): a decrease or wastage is Dr 5600 Stock Adjustment / Shrinkage, Cr 1100 Inventory at the item's
weighted-average cost; an increase is Dr 1100, Cr 5600 at the current weighted-average cost (the item's master cost price
when there is no stock to average). Stock that is on hand but carries zero value is added at that zero average, not at the
master price, and stock with a negative carrying value is refused. A value of zero posts the stock movement and no journal.
A reduction that takes an item to zero removes the exact remaining value, so no rounding residue stays in Inventory.

An adjustment may create a batch (`new_batch`) for stock it adds. The kind `batch_assign` moves stock that is in no batch into a
batch: one movement out of the unbatched stock and one into the batch, same quantity and same value, so the item's quantity
and value do not change and there is no journal. It is the way to make opening stock sellable once its item tracks expiry.

Duplicate protection uses the existing idempotency_keys table inside the same transaction as the posting.
"""
import hashlib
import json
from datetime import date

from app.services.errors import ServiceError
from app.services.ledger import atomic, next_document_no, now_ist, post_journal, require_active_user
from app.services.money import div_half_up

ENDPOINT = "POST /api/stock-adjustments"
REF_TABLE = "stock_adjustment"
DOC_PREFIX = "SA-"
APPROVERS = ("owner", "manager")
KINDS = ("adjustment", "wastage", "batch_assign")


def request_hash(body: dict) -> str:
    """The same request always hashes the same; any changed field, line or order hashes differently."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _movement_sums(db, where: str, params: dict) -> tuple[int, int]:
    row = db.one(f"SELECT COALESCE(SUM(qty_change_milli),0) AS q, COALESCE(SUM(value_change),0) AS v "
                 f"FROM stock_movements WHERE {where}", params)
    return row["q"], row["v"]


def _require_approver(db, user_id: int) -> None:
    require_active_user(db, user_id, "Posting user")
    role = db.one("SELECT role FROM users WHERE id = :id", {"id": user_id})["role"]
    if role not in APPROVERS:
        raise ServiceError(403, "Only an active owner or manager can post a stock adjustment")


def _require_open_period(db, entry_date: str) -> None:
    """Checked here as well as by the journal trigger, because a zero-value adjustment has no journal to be refused."""
    row = db.one("SELECT value FROM settings WHERE key = 'period_locked_through'")
    locked = (row["value"] if row else "") or ""
    if locked and locked >= entry_date:
        raise ServiceError(400, f"The accounting period is locked through {locked}")


def _new_batch(db, number: int, item_id: int, spec) -> int:
    """Create the batch a line names. It lives in the same transaction as the movements, so a failure removes it too."""
    if not isinstance(spec, dict) or set(spec) - {"batch_no", "expiry_date"}:
        raise ServiceError(422, f"Line {number}: new_batch takes only batch_no and expiry_date")
    batch_no = spec.get("batch_no")
    batch_no = batch_no.strip() if isinstance(batch_no, str) else ""
    if not batch_no or len(batch_no) > 60:
        raise ServiceError(400, f"Line {number}: a new batch needs a batch number of 1 to 60 characters")
    expiry = spec.get("expiry_date")
    if expiry is not None:
        try:
            if not isinstance(expiry, str) or len(expiry) != 10 or date.fromisoformat(expiry).isoformat() != expiry:
                raise ValueError
        except ValueError:
            raise ServiceError(400, f"Line {number}: the expiry date must be a real date written YYYY-MM-DD") from None
    if db.one("SELECT id FROM item_batches WHERE item_id = :i AND batch_no = :b", {"i": item_id, "b": batch_no}):
        raise ServiceError(400, f"Line {number}: batch {batch_no} already exists for this item; use that batch")
    return db.execute("INSERT INTO item_batches(item_id, batch_no, expiry_date) VALUES (:i, :b, :e)",
                      {"i": item_id, "b": batch_no, "e": expiry}).lastrowid


def _move_into_batch(db, number: int, item: dict, line: dict, batch_id: int | None, *, moved_at: str, user_id: int,
                     ref_id: int, why: str) -> None:
    """Move stock that is in no batch into a batch. Quantity and value of the item are unchanged, so no journal."""
    qty = line["qty_change_milli"]
    if qty < 0:
        raise ServiceError(400, f"Line {number}: a move into a batch is a positive quantity")
    unbatched, _ = _movement_sums(db, "item_id = :i AND batch_id IS NULL", {"i": item["id"]})
    if unbatched < qty:
        raise ServiceError(400, f"Line {number}: only {unbatched} of {item['sku']} is not in a batch, {qty} cannot be moved")
    on_hand, value = _movement_sums(db, "item_id = :i", {"i": item["id"]})
    if value < 0:
        raise ServiceError(409, f"Line {number}: stock value of {item['sku']} is negative; fix it before adjusting")
    share = value if qty == on_hand else div_half_up(value * qty, on_hand)
    for batch, sign in ((None, -1), (batch_id, 1)):
        db.execute(
            "INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason, ref_table, ref_id, "
            "adjustment_reason, user_id) VALUES (:item, :batch, :at, :qty, :value, 'adjustment', :ref_table, :ref, :why, :user)",
            {"item": item["id"], "batch": batch, "at": moved_at, "qty": sign * qty, "value": sign * share,
             "ref_table": REF_TABLE, "ref": ref_id, "why": why, "user": user_id})


def _apply_line(db, kind: str, number: int, line: dict, *, moved_at: str, user_id: int, ref_id: int, why: str) -> tuple[int, int]:
    """Validate one line and write its movement. Returns (value_in, value_out), both non-negative paise."""
    qty = line["qty_change_milli"]
    if not isinstance(qty, int) or isinstance(qty, bool) or qty == 0:
        raise ServiceError(422, f"Line {number}: quantity change must be a whole number of milli-units and not zero")
    item = db.one("SELECT id, sku, active, allow_fraction, cost_price, track_expiry, base_item_id FROM items WHERE id = :id",
                  {"id": line["item_id"]})
    if item is None:
        raise ServiceError(400, f"Line {number}: item not found")
    if item["base_item_id"] is not None:
        raise ServiceError(400, f"Line {number}: {item['sku']} is a pack; adjust its base item, where the stock is kept")
    if kind == "batch_assign" and qty <= 0:
        raise ServiceError(400, f"Line {number}: a move into a batch is a positive quantity")
    if kind == "wastage" and qty > 0:
        raise ServiceError(400, f"Line {number}: wastage can only reduce stock")
    if qty > 0 and not item["active"]:
        raise ServiceError(400, f"Line {number}: {item['sku']} is inactive and cannot receive stock")
    if not item["allow_fraction"] and qty % 1000 != 0:
        raise ServiceError(400, f"Line {number}: {item['sku']} is sold in whole units only")

    batch_id, spec = line.get("batch_id"), line.get("new_batch")
    if batch_id is not None and spec is not None:
        raise ServiceError(400, f"Line {number}: name an existing batch or a new batch, not both")
    if spec is not None and qty < 0:
        raise ServiceError(400, f"Line {number}: a new batch can only receive stock")
    if kind == "batch_assign" and batch_id is None and spec is None:
        raise ServiceError(400, f"Line {number}: name the batch the stock moves into")
    if batch_id is not None:
        batch = db.one("SELECT item_id FROM item_batches WHERE id = :id", {"id": batch_id})
        if batch is None:
            raise ServiceError(400, f"Line {number}: batch not found")
        if batch["item_id"] != item["id"]:
            raise ServiceError(400, f"Line {number}: the batch belongs to a different item")
    elif spec is None and item["track_expiry"] and qty > 0:
        raise ServiceError(400, f"Line {number}: {item['sku']} tracks expiry; name the batch that receives the stock")
    if spec is not None:
        batch_id = _new_batch(db, number, item["id"], spec)
    if kind == "batch_assign":
        _move_into_batch(db, number, item, line, batch_id, moved_at=moved_at, user_id=user_id, ref_id=ref_id, why=why)
        return 0, 0

    on_hand, value = _movement_sums(db, "item_id = :i", {"i": item["id"]})
    if qty < 0:
        need = -qty
        if on_hand < need:
            raise ServiceError(400, f"Line {number}: insufficient stock for {item['sku']}: {on_hand} on hand, {need} needed")
        if batch_id is not None:
            held, _ = _movement_sums(db, "batch_id = :b", {"b": batch_id})
            if held < need:
                raise ServiceError(400, f"Line {number}: insufficient stock in the batch: it holds {held}, {need} needed")
        elif item["track_expiry"]:
            unbatched, _ = _movement_sums(db, "item_id = :i AND batch_id IS NULL", {"i": item["id"]})
            if unbatched < need:
                raise ServiceError(400, f"Line {number}: only {unbatched} of {item['sku']} is not in a batch; name the batch")
        if value < 0:
            raise ServiceError(409, f"Line {number}: stock value of {item['sku']} is negative; fix it before adjusting")
        value_out = value if need == on_hand else div_half_up(value * need, on_hand)
        value_in, change = 0, -value_out
    else:
        if on_hand > 0:
            if value < 0:
                raise ServiceError(409, f"Line {number}: stock value of {item['sku']} is negative; fix it before adjusting")
            value_in = div_half_up(value * qty, on_hand)           # zero value on hand stays zero: that is the average
        else:                                                      # nothing to average: the master cost price
            value_in = div_half_up(item["cost_price"] * qty, 1000)
        value_out, change = 0, value_in

    # override_by is never set: C5 has no negative-stock override, and the database triggers refuse a negative balance.
    db.execute(
        "INSERT INTO stock_movements(item_id, batch_id, moved_at, qty_change_milli, value_change, reason, ref_table, ref_id, "
        "adjustment_reason, user_id) VALUES (:item, :batch, :at, :qty, :value, :reason, :ref_table, :ref, :why, :user)",
        {"item": item["id"], "batch": batch_id, "at": moved_at, "qty": qty, "value": change, "reason": kind,
         "ref_table": REF_TABLE, "ref": ref_id, "why": why, "user": user_id})
    return value_in, value_out


def create_adjustment(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    """Post one adjustment document. Returns (document, replayed); replayed is True when the key was already used
    for the identical request, in which case nothing is posted again."""
    key = (idempotency_key or "").strip()
    if not key or len(key) > 200:
        raise ServiceError(422, "An Idempotency-Key header of 1 to 200 characters is required")
    why = (body.get("adjustment_reason") or "").strip()
    if not why:
        raise ServiceError(422, "A reason is required")
    kind = body["kind"]
    if kind not in KINDS:
        raise ServiceError(422, "kind must be adjustment, wastage or batch_assign")
    if not body.get("lines"):
        raise ServiceError(422, "At least one line is required")
    digest = request_hash(body)

    with atomic(db, immediate=True):
        # Inside the write lock, so two identical requests cannot both pass this check.
        prior = db.one("SELECT endpoint, request_hash, ref_id FROM idempotency_keys WHERE idempotency_key = :k", {"k": key})
        if prior is not None:
            if prior["endpoint"] != ENDPOINT or prior["request_hash"] != digest:
                raise ServiceError(409, "This Idempotency-Key was already used for a different request")
            return get_adjustment(db, prior["ref_id"]), True

        _require_approver(db, body["user_id"])
        moved_at = now_ist()
        _require_open_period(db, moved_at[:10])

        prefix_len = len(DOC_PREFIX)
        number = int(next_document_no(db, "stock_adjustment", DOC_PREFIX)[prefix_len:])
        total_in = total_out = 0
        for line_no, line in enumerate(body["lines"], start=1):
            value_in, value_out = _apply_line(db, kind, line_no, line, moved_at=moved_at, user_id=body["user_id"],
                                              ref_id=number, why=why)
            total_in += value_in
            total_out += value_out
        if total_in or total_out:
            post_journal(db, journal_no=f"JE-ADJ-{number}", entry_date=moved_at[:10], source_type="stock_adjustment",
                         source_ref=str(number), memo=f"Stock {kind} {DOC_PREFIX}{number}: {why}", posted_by=body["user_id"],
                         lines=[("5600", total_out, 0, None, None), ("1100", 0, total_out, None, None),
                                ("1100", total_in, 0, None, None), ("5600", 0, total_in, None, None)])
        db.execute(
            "INSERT INTO idempotency_keys(idempotency_key, endpoint, request_hash, ref_table, ref_id, created_at) "
            "VALUES (:k, :e, :h, :t, :r, :at)",
            {"k": key, "e": ENDPOINT, "h": digest, "t": REF_TABLE, "r": number, "at": moved_at})
        return get_adjustment(db, number), False


def get_adjustment(db, adjustment_id: int) -> dict:
    rows = db.all(
        "SELECT id, item_id, batch_id, moved_at, qty_change_milli, value_change, reason, adjustment_reason, user_id "
        "FROM stock_movements WHERE ref_table = :t AND ref_id = :n ORDER BY id", {"t": REF_TABLE, "n": adjustment_id})
    if not rows:
        raise ServiceError(404, "Stock adjustment not found")
    entry = db.one("SELECT id, journal_no FROM journal_entries WHERE source_type = 'stock_adjustment' AND source_ref = :r",
                   {"r": str(adjustment_id)})
    first = rows[0]
    return {
        "id": adjustment_id, "document_no": f"{DOC_PREFIX}{adjustment_id}", "kind": first["reason"],
        "adjustment_reason": first["adjustment_reason"], "moved_at": first["moved_at"], "user_id": first["user_id"],
        "value_change": sum(r["value_change"] for r in rows),
        "journal_entry_id": entry["id"] if entry else None, "journal_no": entry["journal_no"] if entry else None,
        "lines": [{k: r[k] for k in ("item_id", "batch_id", "qty_change_milli", "value_change")} for r in rows],
    }


def list_adjustments(db, limit: int) -> list[dict]:
    return db.all(
        "SELECT ref_id AS id, 'SA-' || ref_id AS document_no, MIN(reason) AS kind, MIN(adjustment_reason) AS adjustment_reason, "
        "MIN(moved_at) AS moved_at, MIN(user_id) AS user_id, COUNT(*) AS line_count, SUM(value_change) AS value_change "
        "FROM stock_movements WHERE ref_table = :t GROUP BY ref_id ORDER BY ref_id DESC LIMIT :limit",
        {"t": REF_TABLE, "limit": limit})
