"""GST UQC mapping storage (P1G2 slice S1; design v2 sections 5.2 to 5.4).

Mappings live in the existing settings table as append-only, effective-dated rows:

    key   = "uqc_map:" + <normalised unit> + ":" + <effective_from>      (effective_from = YYYY-MM-DD or 0000-01-01)
    value = <UQC code from the pinned list>

The internal unit labels on items are never read for writing and never changed. This module does not group HSN summaries, count
quantities, raise readiness flags or touch billing, tax maths or posted documents (those are later slices).

What the rules guarantee: for a unit and a document date the resolved UQC is a pure function of the rows, and through this
API a row cannot start on or before period_locked_through. What they do NOT guarantee: that a regenerated report equals what was
filed (period_locked_through is an accounting control, not proof of GST filing), or protection from direct database edits.
"""
import re

from app.services import c6_support as support
from app.services import gst_uqc
from app.services.errors import ServiceError
from app.services.ledger import atomic

PREFIX = "uqc_map:"
LIST_VERSION_KEY = "uqc_map_list_version"
SENTINEL = "0000-01-01"          # "from the beginning": allowed only as a unit's first mapping on the normal path
MIN_DATE = "2000-01-01"          # sanity floor for real dates, not a legal date
MAX_DATE = "2099-12-31"
ROW_CAP = 200
KEY_COLUMN_SQL = "substr(key, 1, :n) = :prefix"

LOCK_NOTE = ("period_locked_through is an accounting control that stops backdated postings. It is not proof that a GST period was "
             "filed, it can sit behind or ahead of filing, and anyone with access to the database file can edit it. Advancing it "
             "after each filing is an operational procedure for the owner or a manager; the software does not enforce it.")
CORRECTION_WARNING = ("Any HSN summary already prepared or filed for these months will no longer match. "
                      "Discuss amending with your practitioner.")


def _today() -> str:
    return support.today_ist()


def month_start(today: str) -> str:
    return today[:8] + "01"


def normalize_unit_key(unit: str) -> str:
    """Trim, collapse inner whitespace, case-fold: 'Kg', ' KG ' and 'kg' share the key 'kg'."""
    return re.sub(r"\s+", " ", unit.strip()).casefold()


def confirmation_phrase(unit_key: str, effective_from: str) -> str:
    return f"CORRECT {unit_key} FROM {effective_from}"


def _valid_date(value: str) -> bool:
    if value == SENTINEL:
        return True
    try:
        support.real_date(value, "date")
    except ServiceError:
        return False
    return MIN_DATE <= value <= MAX_DATE


def resolve(rows, on_date: str):
    """The UQC of the row with the greatest effective_from not after on_date; None when no row applies (unmapped, never guessed)."""
    best = None
    for effective_from, uqc in rows:
        if effective_from <= on_date and (best is None or effective_from > best[0]):
            best = (effective_from, uqc)
    return best[1] if best else None


def load_rows(db):
    """({unit_key: [(effective_from, uqc), ...]}, ignored_count, total_row_count). Malformed rows are ignored, never fatal."""
    found = db.all("SELECT key, value FROM settings WHERE " + KEY_COLUMN_SQL + " ORDER BY key",
                   {"n": len(PREFIX), "prefix": PREFIX})
    by_unit, ignored = {}, 0
    for row in found:
        rest = row["key"][len(PREFIX):]
        if ":" not in rest:
            ignored += 1
            continue
        unit_key, effective_from = rest.rsplit(":", 1)
        if (not unit_key or unit_key != normalize_unit_key(unit_key) or not _valid_date(effective_from)
                or row["value"] not in gst_uqc.UQC_CODE_SET):
            ignored += 1
            continue
        by_unit.setdefault(unit_key, []).append((effective_from, row["value"]))
    for rows in by_unit.values():
        rows.sort()
    return by_unit, ignored, len(found)


def _item_units(db):
    return db.all("SELECT unit, COUNT(*) AS n FROM items GROUP BY unit")


def overview(db) -> dict:
    today = _today()
    by_unit, ignored, total = load_rows(db)
    groups = {}
    for row in _item_units(db):
        group = groups.setdefault(normalize_unit_key(row["unit"]), {"labels": set(), "item_count": 0, "sale": 0, "ret": 0})
        group["labels"].add(row["unit"])
        group["item_count"] += row["n"]
    for row in db.all("SELECT i.unit AS unit, COUNT(*) AS n FROM bill_lines bl JOIN bills b ON b.id = bl.bill_id "
                      "JOIN items i ON i.id = bl.item_id WHERE b.status = 'posted' GROUP BY i.unit"):
        groups[normalize_unit_key(row["unit"])]["sale"] += row["n"]
    for row in db.all("SELECT i.unit AS unit, COUNT(*) AS n FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id "
                      "JOIN items i ON i.id = rl.item_id WHERE r.status = 'posted' GROUP BY i.unit"):
        groups[normalize_unit_key(row["unit"])]["ret"] += row["n"]
    units = []
    for key in sorted(groups):
        in_force = resolve(by_unit.get(key, []), today)
        units.append({
            "unit_key": key, "labels": sorted(groups[key]["labels"]), "item_count": groups[key]["item_count"],
            "posted_sale_line_count": groups[key]["sale"], "posted_return_line_count": groups[key]["ret"],
            "mapping_in_force_today": in_force,
            "mapping_state": "unmapped" if in_force is None else "mapped_oth" if in_force == "OTH" else "mapped"})
    locked = support.locked_through(db) or None
    return {
        "status": "operational_not_ready_to_file", "notice": gst_uqc.NOTICE, "lock_note": LOCK_NOTE,
        "period_locked_through": locked, "today": today, "current_month_start": month_start(today),
        "list": {"version": gst_uqc.LIST_VERSION, "source_url": gst_uqc.LIST_SOURCE_URL,
                 "gstr1_dropdown_verified": gst_uqc.GSTR1_DROPDOWN_VERIFIED,
                 "quantity_precision_verified": gst_uqc.QUANTITY_PRECISION_VERIFIED,
                 "kind_tags_are_proposal_only": gst_uqc.KIND_TAGS_ARE_PROPOSAL_ONLY,
                 "codes": [dict(entry) for entry in gst_uqc.UQC_CODES]},
        "map": [{"unit_key": key, "effective_from": effective_from, "uqc": uqc}
                for key in sorted(by_unit) for effective_from, uqc in by_unit[key]],
        "units_in_use": units, "ignored_rows": ignored, "row_count": total, "row_cap": ROW_CAP,
        "rules": [
            "Rows are append-only: an existing row is never edited or deleted through the API.",
            "A normal change must start on or after the first day of the current month and after period_locked_through.",
            "A change that starts earlier is a retroactive correction and needs the typed confirmation.",
            "Only a unit's first mapping may use 0000-01-01 (from the beginning)."],
    }


def _matching_item_ids(db, unit_key: str) -> list[int]:
    return [row["id"] for row in db.all("SELECT id, unit FROM items") if normalize_unit_key(row["unit"]) == unit_key]


def _affected_months(db, item_ids: list[int], start: str, end: str | None) -> list[dict]:
    months: dict[str, dict] = {}
    for offset in range(0, len(item_ids), 500):
        chunk = item_ids[offset:offset + 500]
        marks = ", ".join(f":i{n}" for n in range(len(chunk)))
        params = {f"i{n}": value for n, value in enumerate(chunk)}
        params.update({"s": start, "e": end})
        for table_sql, label in (
                ("SELECT substr(b.bill_at, 1, 7) AS month, COUNT(*) AS n FROM bill_lines bl JOIN bills b ON b.id = bl.bill_id "
                 "WHERE b.status = 'posted' AND bl.item_id IN (" + marks + ") AND substr(b.bill_at, 1, 10) >= :s "
                 "AND (:e IS NULL OR substr(b.bill_at, 1, 10) < :e) GROUP BY month", "sale_lines"),
                ("SELECT substr(r.return_at, 1, 7) AS month, COUNT(*) AS n FROM sales_return_lines rl "
                 "JOIN sales_returns r ON r.id = rl.return_id WHERE r.status = 'posted' AND rl.item_id IN (" + marks + ") "
                 "AND substr(r.return_at, 1, 10) >= :s AND (:e IS NULL OR substr(r.return_at, 1, 10) < :e) GROUP BY month",
                 "return_lines")):
            for row in db.all(table_sql, params):
                entry = months.setdefault(row["month"], {"month": row["month"], "sale_lines": 0, "return_lines": 0})
                entry[label] += row["n"]
    return [months[key] for key in sorted(months)]


def add_mapping(db, user_id: int, *, unit: str, uqc: str, effective_from: str, retroactive: bool,
                confirm: str | None = None) -> dict:
    """Validate and append one mapping row. retroactive=False is the normal path; True is the confirmed correction path."""
    if uqc not in gst_uqc.UQC_CODE_SET:
        raise ServiceError(422, "uqc must be one of the pinned UQC codes, written exactly in capitals (see GET /api/gst-uqc).")
    unit_key = normalize_unit_key(unit)
    if not unit_key or unit_key not in {normalize_unit_key(row["unit"]) for row in _item_units(db)}:
        raise ServiceError(422, "No product uses this unit. Map a unit that appears on at least one product.")
    if not _valid_date(effective_from):
        raise ServiceError(422, f"effective_from must be a real date written YYYY-MM-DD between {MIN_DATE} and {MAX_DATE}, "
                                f"or {SENTINEL} for a unit's first mapping.")
    if retroactive:
        if effective_from == SENTINEL:
            raise ServiceError(422, f"{SENTINEL} (from the beginning) is not available on the correction path.")
        phrase = confirmation_phrase(unit_key, effective_from)
        if (confirm or "") != phrase:
            raise ServiceError(422, f"To confirm this retroactive correction, type exactly: {phrase}")
    with atomic(db, immediate=True):
        by_unit, _ignored, total = load_rows(db)
        rows = by_unit.get(unit_key, [])
        today = _today()
        floor = month_start(today)
        locked = support.locked_through(db)
        if locked and effective_from <= locked:
            raise ServiceError(409, f"The accounting period is locked through {locked}. A mapping cannot start on or before that date "
                                    f"(this includes 'from the beginning').")
        if any(existing == effective_from for existing, _ in rows):
            raise ServiceError(409, "A mapping for this unit already starts on that date. Rows are never edited; choose another "
                                    "start date.")
        first_mapping = not rows
        if retroactive:
            if effective_from >= floor:
                raise ServiceError(409, f"A start date on or after {floor} is not a retroactive correction. Use the normal mapping "
                                        f"endpoint.")
        else:
            if effective_from == SENTINEL and not first_mapping:
                raise ServiceError(409, f"{SENTINEL} (from the beginning) is only for a unit's first mapping.")
            if effective_from != SENTINEL and effective_from < floor:
                raise ServiceError(409, f"A normal change must start on or after {floor}. To change how earlier dates resolve, use "
                                        f"the retroactive correction path.")
        if total >= ROW_CAP:
            raise ServiceError(409, f"The mapping store holds {ROW_CAP} rows, which is the limit.")
        previous = resolve(rows, effective_from)
        document = {"status": "operational_not_ready_to_file", "notice": gst_uqc.NOTICE, "unit_key": unit_key, "unit": unit,
                    "uqc": uqc, "effective_from": effective_from, "previous_uqc": previous, "first_mapping": first_mapping,
                    "path": "correction" if retroactive else "normal"}
        audit = {"unit_key": unit_key, "unit": unit, "uqc": uqc, "effective_from": effective_from, "previous_uqc": previous,
                 "first_mapping": first_mapping, "list_version": gst_uqc.LIST_VERSION}
        if retroactive:
            later = sorted(existing for existing, _ in rows if existing > effective_from)
            affected = _affected_months(db, _matching_item_ids(db, unit_key), effective_from, later[0] if later else None)
            document.update({"affected_months": affected, "confirmation": phrase, "warning": CORRECTION_WARNING})
            audit.update({"affected_months": affected, "confirmation": phrase})
        db.execute("INSERT INTO settings(key, value) VALUES (:k, :v)", {"k": f"{PREFIX}{unit_key}:{effective_from}", "v": uqc})
        db.execute("INSERT INTO settings(key, value) VALUES (:k, :v) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   {"k": LIST_VERSION_KEY, "v": gst_uqc.LIST_VERSION})
        support.audit(db, user_id=user_id, action="uqc_map_retroactive" if retroactive else "uqc_map_set",
                      reference=f"uqc-map:{unit_key}", details=audit)
    return document
