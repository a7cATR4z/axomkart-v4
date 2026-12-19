"""P1G2 Slice S1: GST UQC mapping storage (design v2 sections 5.2 to 5.4, 5.7 to 5.9).

Scope pinned by these tests: a pinned UQC code list, settings-backed effective-dated append-only mappings keyed by a
normalised unit, owner-only write APIs (a normal path and a separately confirmed retroactive-correction path), an
accounting-lock floor, audit rows and a read API. NOT in S1: HSN summary grouping, quantities, readiness flags, receipt or
logo work, offers, UI, any schema or migration change, any change to billing or tax maths.

Everything here is operational. Nothing may be described as ready to file, and the live GSTR-1 UQC dropdown and its quantity
precision are NOT verified. The tests import the S1 modules inside each test so every test fails on its own before the
implementation exists.
"""
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

TODAY = "2026-12-07"          # frozen "today" in IST for the date rules; the current month starts 2026-12-01
MONTH_START = "2026-12-01"
SENTINEL = "0000-01-01"
OWNER, CASHIER, MANAGER, VIEWER = 1, 2, 3, 4

# Appendix A of the design (45 codes, e-way-bill master list snapshot). MLS is deliberately absent: not verified.
APPENDIX_A = (
    "BAG BAL BDL BKL BOU BOX BTL BUN CAN CBM CCM CMS CTN DOZ DRM GGK GMS GRS GYD KGS KLR KME LTR MTR MLT MTS NOS OTH PAC PCS "
    "PRS QTL ROL SET SQF SQM SQY TBS TGM THD TON TUB UGS UNT YDS"
).split()
PROPOSED_MEASURE = set("CBM CCM CMS GMS GYD KGS KLR KME LTR MLT MTR MTS QTL SQF SQM SQY TON UGS YDS".split())
PROPOSED_COUNT = set("BAG BAL BDL BKL BOU BOX BTL BUN CAN CTN DOZ DRM GGK GRS NOS PAC PCS PRS ROL SET TBS TGM THD TUB UNT".split())


def freeze_today(monkeypatch, iso=TODAY):
    monkeypatch.setattr("app.services.uqc_map._today", lambda: iso)


@pytest.fixture()
def uqc_env(tmp_path):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "uqc.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(
        "INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Manager','manager'),(4,'Viewer','viewer');"
        "INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp,hsn) VALUES "
        "(1,'S1','Rice loose','Kg',5000,500,'1006'),(2,'S2','Sugar loose','kg',4000,500,'1701'),"
        "(3,'S3','Soap','Pc',3000,1800,'3401'),(4,'S4','Biscuit pack','Pack',1000,1800,'1905'),"
        "(5,'S5','Egg tray','Tray',20000,0,'0407'),(6,'S6','Oil','L',16000,500,'1514');"
    )
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    try:
        stamp_revision(db_path)
        with authed_client(app, db_path, tmp_path) as client:
            yield client, db_path
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def run(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def map_rows(db_path):
    return dict(q(db_path, "SELECT key, value FROM settings WHERE key LIKE 'uqc_map:%' ORDER BY key"))


def put(client, unit="Kg", uqc="KGS", effective_from=SENTINEL, **extra):
    return client.put("/api/gst-uqc/map", json={"unit": unit, "uqc": uqc, "effective_from": effective_from, **extra})


def correct(client, unit="Kg", uqc="GMS", effective_from="2026-11-10", confirm=None):
    key = re.sub(r"\s+", " ", unit.strip()).casefold()
    if confirm is None:
        confirm = f"CORRECT {key} FROM {effective_from}"
    return client.post("/api/gst-uqc/map/correction",
                       json={"unit": unit, "uqc": uqc, "effective_from": effective_from, "confirm": confirm})


def seed_posted_bill(db_path, *, item_id, invoice_no, day):
    con = sqlite3.connect(db_path)
    try:
        bill_id = con.execute(
            "INSERT INTO bills(invoice_no,bill_at,customer_id,cashier_id,tax_mode,taxable,cgst,sgst,igst,round_off,net_total,credit_due,status) "
            "VALUES (?,?,NULL,1,'inclusive',1000,0,0,0,0,1000,0,'open')", (invoice_no, f"{day} 12:00:00")).lastrowid
        con.execute(
            "INSERT INTO bill_lines(bill_id,line_no,item_id,product,hsn,qty_milli,unit_price,discount,taxable,gst_rate_bp,cgst,sgst,igst,"
            "line_total,unit_cost,cogs) VALUES (?,1,?,'Synthetic',?,1000,1000,0,1000,0,0,0,0,1000,0,0)", (bill_id, item_id, "0000"))
        con.execute("INSERT INTO payments(bill_id,mode,amount,tendered) VALUES (?,'cash',1000,1000)", (bill_id,))
        con.execute("UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
        con.commit()
        return bill_id
    finally:
        con.close()


def seed_posted_return_line(db_path, *, bill_id, item_id, return_no, day):
    con = sqlite3.connect(db_path)
    try:
        bill_line_id = con.execute("SELECT id FROM bill_lines WHERE bill_id=?", (bill_id,)).fetchone()[0]
        return_id = con.execute(
            "INSERT INTO sales_returns(return_no,return_at,bill_id,refund_mode,refund_amount,taxable,cashier_id,status) "
            "VALUES (?,?,?,'cash',1000,1000,1,'open')", (return_no, f"{day} 15:00:00", bill_id)).lastrowid
        con.execute("INSERT INTO sales_return_lines(return_id,bill_line_id,item_id,qty_milli,taxable) VALUES (?,?,?,500,1000)",
                    (return_id, bill_line_id, item_id))
        con.execute("UPDATE sales_returns SET status='posted' WHERE id=?", (return_id,))
        con.commit()
    finally:
        con.close()


# =====================================================================
# A. The pinned code list
# =====================================================================
def test_pinned_list_is_exactly_appendix_a_and_never_contains_mls():
    from app.services import gst_uqc

    codes = [entry["code"] for entry in gst_uqc.UQC_CODES]
    assert sorted(codes) == sorted(APPENDIX_A)
    assert len(codes) == len(set(codes)) == 45
    assert "MLS" not in codes                       # seen only in an unverified snippet; excluded until a primary source confirms it
    assert "LTR" in codes and "OTH" in codes and "MLT" in codes
    assert gst_uqc.UQC_CODE_SET == frozenset(codes)


def test_pinned_list_entries_are_well_formed_and_dropdown_availability_stays_unknown():
    from app.services import gst_uqc

    for entry in gst_uqc.UQC_CODES:
        assert re.fullmatch(r"[A-Z]{3}", entry["code"])
        assert entry["description"].strip()
        assert entry["in_ewaybill_master"] is True
        assert entry["in_gstr1_dropdown"] == "unknown"          # not verified: login-only portal page (design section 4, S8)
    assert gst_uqc.LIST_VERSION.strip()
    assert gst_uqc.LIST_SOURCE_URL == "https://docs.ewaybillgst.gov.in/apidocs/master-codes-list.html"
    assert gst_uqc.GSTR1_DROPDOWN_VERIFIED is False
    assert gst_uqc.QUANTITY_PRECISION_VERIFIED is False


def test_proposed_measure_and_count_tags_follow_the_design_and_are_labelled_unverified():
    from app.services import gst_uqc

    kinds = {entry["code"]: entry["proposed_kind"] for entry in gst_uqc.UQC_CODES}
    assert {c for c, k in kinds.items() if k == "measure"} == PROPOSED_MEASURE
    assert {c for c, k in kinds.items() if k == "count"} == PROPOSED_COUNT
    assert kinds["OTH"] is None
    assert gst_uqc.KIND_TAGS_ARE_PROPOSAL_ONLY is True


@pytest.mark.parametrize("raw,key", [("Kg", "kg"), (" KG ", "kg"), ("kg", "kg"), ("Fl   Oz", "fl oz"), ("\tPack\n", "pack"), ("Pc", "pc")])
def test_unit_key_normalisation_trims_collapses_whitespace_and_casefolds(raw, key):
    from app.services import uqc_map

    assert uqc_map.normalize_unit_key(raw) == key


def test_resolver_uses_the_latest_effective_row_not_after_the_document_date():
    from app.services import uqc_map

    rows = [(SENTINEL, "KGS"), ("2026-12-01", "GMS"), ("2027-04-01", "QTL")]
    assert uqc_map.resolve(rows, "2026-11-30") == "KGS"
    assert uqc_map.resolve(rows, "2026-12-01") == "GMS"
    assert uqc_map.resolve(rows, "2027-03-31") == "GMS"
    assert uqc_map.resolve(rows, "2027-04-01") == "QTL"
    assert uqc_map.resolve([], "2026-12-01") is None
    assert uqc_map.resolve([("2026-12-01", "GMS")], "2026-11-30") is None      # before the first row: unmapped, never guessed
    assert uqc_map.resolve(list(reversed(rows)), "2026-12-15") == "GMS"       # order of the input does not matter


# =====================================================================
# B. Read API
# =====================================================================
@pytest.mark.parametrize("who", [OWNER, MANAGER, CASHIER, VIEWER])
def test_every_logged_in_role_can_read_and_the_answer_is_operational_not_ready(uqc_env, who, monkeypatch):
    client, _ = uqc_env
    freeze_today(monkeypatch)
    with client.acting_as(who):
        response = client.get("/api/gst-uqc")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "operational_not_ready_to_file"
    assert "not ready to file" in body["notice"].lower()
    assert "not verified" in body["notice"].lower()
    assert body["list"]["gstr1_dropdown_verified"] is False
    assert body["list"]["quantity_precision_verified"] is False
    assert len(body["list"]["codes"]) == 45
    assert all(c["in_gstr1_dropdown"] == "unknown" for c in body["list"]["codes"])
    assert body["current_month_start"] == MONTH_START
    assert body["period_locked_through"] is None
    assert not any("ready_to_file" == key and value is True for key, value in body.items())
    assert body["map"] == []


def test_read_requires_a_session(uqc_env):
    client, _ = uqc_env
    with client.anonymous():
        assert client.get("/api/gst-uqc").status_code == 401
        assert put(client).status_code == 401
        assert correct(client).status_code == 401


def test_units_in_use_groups_spellings_and_reports_unmapped_state(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    bill_id = seed_posted_bill(db_path, item_id=1, invoice_no="T-1", day="2026-11-05")
    seed_posted_return_line(db_path, bill_id=bill_id, item_id=1, return_no="R-1", day="2026-11-06")
    body = client.get("/api/gst-uqc").json()
    units = {u["unit_key"]: u for u in body["units_in_use"]}
    assert set(units) == {"kg", "pc", "pack", "tray", "l"}
    kg = units["kg"]
    assert kg["labels"] == ["Kg", "kg"] and kg["item_count"] == 2
    assert kg["posted_sale_line_count"] == 1 and kg["posted_return_line_count"] == 1
    assert kg["mapping_in_force_today"] is None and kg["mapping_state"] == "unmapped"
    assert units["pc"]["posted_sale_line_count"] == 0


def test_in_force_today_follows_the_effective_dates_and_oth_is_labelled(uqc_env, monkeypatch):
    client, _ = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    assert put(client, "Kg", "GMS", "2026-12-01").status_code == 201        # this month: allowed on the normal path
    assert put(client, "Kg", "QTL", "2027-04-01").status_code == 201        # scheduled for later
    assert put(client, "Tray", "OTH", SENTINEL).status_code == 201
    body = client.get("/api/gst-uqc").json()
    units = {u["unit_key"]: u for u in body["units_in_use"]}
    assert units["kg"]["mapping_in_force_today"] == "GMS" and units["kg"]["mapping_state"] == "mapped"
    assert units["tray"]["mapping_in_force_today"] == "OTH" and units["tray"]["mapping_state"] == "mapped_oth"
    assert units["pc"]["mapping_state"] == "unmapped"
    assert [(r["unit_key"], r["effective_from"], r["uqc"]) for r in body["map"] if r["unit_key"] == "kg"] == [
        ("kg", SENTINEL, "KGS"), ("kg", "2026-12-01", "GMS"), ("kg", "2027-04-01", "QTL")]


# =====================================================================
# C. Normal (prospective) write path
# =====================================================================
@pytest.mark.parametrize("who", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_write_on_either_path(uqc_env, who, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    with client.acting_as(who):
        assert put(client).status_code == 403
        assert correct(client).status_code == 403
    assert map_rows(db_path) == {}
    assert q(db_path, "SELECT COUNT(*) FROM audit_log WHERE action LIKE 'uqc_map%'")[0][0] == 0


def test_first_mapping_from_the_beginning_is_a_settings_row_with_an_audit_row(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    saved = put(client, " KG ", "KGS", SENTINEL)
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["status"] == "operational_not_ready_to_file"
    assert body["unit_key"] == "kg" and body["uqc"] == "KGS" and body["effective_from"] == SENTINEL
    assert map_rows(db_path) == {"uqc_map:kg:0000-01-01": "KGS"}
    assert q(db_path, "SELECT value FROM settings WHERE key='uqc_map_list_version'")
    audit = q(db_path, "SELECT user_id, action, reference, details FROM audit_log WHERE action='uqc_map_set'")
    assert len(audit) == 1
    user_id, action, reference, details = audit[0]
    assert (user_id, action, reference) == (OWNER, "uqc_map_set", "uqc-map:kg")
    details = json.loads(details)
    assert details["unit_key"] == "kg" and details["uqc"] == "KGS" and details["effective_from"] == SENTINEL
    assert details["previous_uqc"] is None and details["first_mapping"] is True
    assert details["list_version"]


def test_a_mapping_changes_nothing_else_in_the_database(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    items_before = q(db_path, "SELECT id, unit FROM items ORDER BY id")
    settings_before = dict(q(db_path, "SELECT key, value FROM settings"))
    counts_before = [q(db_path, f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("bills", "bill_lines", "journal_entries", "stock_movements")]
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    assert put(client, "Pc", "PCS", SENTINEL).status_code == 201
    assert q(db_path, "SELECT id, unit FROM items ORDER BY id") == items_before          # internal unit labels never change
    settings_after = dict(q(db_path, "SELECT key, value FROM settings"))
    new_keys = set(settings_after) - set(settings_before)
    assert new_keys == {"uqc_map:kg:0000-01-01", "uqc_map:pc:0000-01-01", "uqc_map_list_version"}
    assert {k: v for k, v in settings_after.items() if k in settings_before} == settings_before
    assert [q(db_path, f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("bills", "bill_lines", "journal_entries", "stock_movements")] == counts_before


def test_spelling_variants_share_one_key_and_one_first_mapping(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    again = put(client, "kg", "KGS", SENTINEL)                     # same normalised key and date
    assert again.status_code == 409
    assert list(map_rows(db_path)) == ["uqc_map:kg:0000-01-01"]


@pytest.mark.parametrize("payload,status", [
    ({"uqc": "KG"}, 422), ({"uqc": "kgs"}, 422), ({"uqc": "MLS"}, 422), ({"uqc": "XYZ"}, 422), ({"uqc": ""}, 422),
    ({"unit": "Furlong"}, 422), ({"unit": ""}, 422), ({"unit": "   "}, 422),
    ({"effective_from": "2026-13-01"}, 422), ({"effective_from": "2026-12-1"}, 422), ({"effective_from": "not a date"}, 422),
    ({"effective_from": "2100-01-01"}, 422), ({"effective_from": ""}, 422),
    ({"surprise": 1}, 422),
])
def test_validation_rejects_unknown_codes_units_dates_and_extra_fields(uqc_env, payload, status, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    body = {"unit": "Kg", "uqc": "KGS", "effective_from": SENTINEL, **payload}
    assert client.put("/api/gst-uqc/map", json=body).status_code == status
    assert map_rows(db_path) == {}


def test_sentinel_date_is_only_for_a_units_first_mapping(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    refused = put(client, "Kg", "GMS", SENTINEL)
    assert refused.status_code == 409
    assert list(map_rows(db_path)) == ["uqc_map:kg:0000-01-01"]
    assert put(client, "Pc", "PCS", SENTINEL).status_code == 201           # a different unit has its own first mapping


def test_a_prospective_change_must_start_this_month_or_later(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    assert put(client, "Kg", "GMS", "2026-11-30").status_code == 409          # last month: previous return may still be unfiled
    assert put(client, "Kg", "GMS", MONTH_START).status_code == 201            # first day of the current month
    assert put(client, "Kg", "QTL", "2027-02-01").status_code == 201          # future date
    assert set(map_rows(db_path)) == {"uqc_map:kg:0000-01-01", "uqc_map:kg:2026-12-01", "uqc_map:kg:2027-02-01"}


def test_an_earlier_date_on_the_normal_path_points_to_the_correction_path(uqc_env, monkeypatch):
    client, _ = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    refused = put(client, "Kg", "GMS", "2026-10-01")
    assert refused.status_code == 409
    assert "correction" in refused.json()["detail"].lower()


def test_a_first_mapping_with_an_ordinary_past_date_also_needs_the_correction_path(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Pc", "PCS", "2026-10-01").status_code == 409
    assert map_rows(db_path) == {}


def test_rows_are_append_only_a_duplicate_date_is_refused_and_the_row_is_untouched(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    assert put(client, "Kg", "GMS", MONTH_START).status_code == 201
    before = map_rows(db_path)
    assert put(client, "Kg", "QTL", MONTH_START).status_code == 409
    assert put(client, "Kg", "KGS", MONTH_START).status_code == 409
    assert map_rows(db_path) == before


def test_the_row_cap_refuses_a_new_row_once_200_exist(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    con = sqlite3.connect(db_path)
    con.executemany("INSERT INTO settings(key,value) VALUES (?, 'PCS')", [(f"uqc_map:cap{i:03d}:0000-01-01",) for i in range(200)])
    con.commit()
    con.close()
    refused = put(client, "Kg", "KGS", SENTINEL)
    assert refused.status_code == 409
    assert "uqc_map:kg:0000-01-01" not in map_rows(db_path)


# =====================================================================
# D. Accounting-lock floor
# =====================================================================
def test_the_lock_floor_refuses_dates_on_or_before_the_lock_on_both_paths(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    run(db_path, "UPDATE settings SET value='2026-11-30' WHERE key='period_locked_through'")
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 409                # "from the beginning" would reach locked dates
    assert put(client, "Kg", "KGS", "2026-12-01").status_code == 201            # the day after the lock is allowed
    assert correct(client, "Kg", "GMS", "2026-11-30").status_code == 409        # equal to the lock: refused
    assert correct(client, "Kg", "GMS", "2026-11-15").status_code == 409        # before the lock: refused
    run(db_path, "UPDATE settings SET value='2026-10-31' WHERE key='period_locked_through'")
    assert correct(client, "Kg", "GMS", "2026-11-01").status_code == 201        # after the lock and before this month: allowed
    assert set(map_rows(db_path)) == {"uqc_map:kg:2026-12-01", "uqc_map:kg:2026-11-01"}


def test_the_read_api_reports_the_lock_and_does_not_present_it_as_a_filing_marker(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    run(db_path, "UPDATE settings SET value='2026-10-31' WHERE key='period_locked_through'")
    body = client.get("/api/gst-uqc").json()
    assert body["period_locked_through"] == "2026-10-31"
    text = body["lock_note"].lower()
    assert "accounting" in text and "not proof" in text and "filed" in text and "database" in text


# =====================================================================
# E. Retroactive-correction path
# =====================================================================
def test_correction_needs_the_exact_typed_confirmation_and_writes_nothing_without_it(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    before = map_rows(db_path)
    audits = q(db_path, "SELECT COUNT(*) FROM audit_log")[0][0]
    for confirm in ("", "yes", "CORRECT kg FROM 2026-11-11", "correct kg from 2026-11-10", "CORRECT Kg FROM 2026-11-10"):
        refused = client.post("/api/gst-uqc/map/correction", json={"unit": "Kg", "uqc": "GMS", "effective_from": "2026-11-10", "confirm": confirm})
        assert refused.status_code == 422, (confirm, refused.text)
    assert "CORRECT kg FROM 2026-11-10" in refused.json()["detail"]        # the message tells the owner the exact phrase
    missing = client.post("/api/gst-uqc/map/correction", json={"unit": "Kg", "uqc": "GMS", "effective_from": "2026-11-10"})
    assert missing.status_code == 422
    assert map_rows(db_path) == before and q(db_path, "SELECT COUNT(*) FROM audit_log")[0][0] == audits


def test_correction_adds_a_row_and_audits_unit_old_new_and_posted_lines_per_affected_month(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    assert put(client, "Kg", "QTL", "2026-12-01").status_code == 201           # bounds the corrected range: it ends 2026-11-30
    b_oct = seed_posted_bill(db_path, item_id=1, invoice_no="T-OCT", day="2026-10-20")      # before the correction date
    b_nov1 = seed_posted_bill(db_path, item_id=1, invoice_no="T-N1", day="2026-11-12")
    seed_posted_bill(db_path, item_id=2, invoice_no="T-N2", day="2026-11-25")                # item 2 unit "kg": same key
    seed_posted_bill(db_path, item_id=3, invoice_no="T-PC", day="2026-11-13")               # a different unit: not counted
    seed_posted_bill(db_path, item_id=1, invoice_no="T-DEC", day="2026-12-02")              # after the next row: not counted
    seed_posted_return_line(db_path, bill_id=b_nov1, item_id=1, return_no="R-N1", day="2026-11-14")
    seed_posted_return_line(db_path, bill_id=b_oct, item_id=1, return_no="R-OCT", day="2026-10-21")   # before the date: not counted
    done = correct(client, "Kg", "GMS", "2026-11-10")
    assert done.status_code == 201, done.text
    body = done.json()
    assert body["status"] == "operational_not_ready_to_file"
    assert "no longer match" in body["warning"].lower() and "practitioner" in body["warning"].lower()
    assert body["previous_uqc"] == "KGS" and body["uqc"] == "GMS"
    assert body["affected_months"] == [{"month": "2026-11", "sale_lines": 2, "return_lines": 1}]
    assert map_rows(db_path)["uqc_map:kg:2026-11-10"] == "GMS"
    audit = q(db_path, "SELECT user_id, reference, details FROM audit_log WHERE action='uqc_map_retroactive'")
    assert len(audit) == 1 and audit[0][0] == OWNER and audit[0][1] == "uqc-map:kg"
    details = json.loads(audit[0][2])
    assert details["unit_key"] == "kg" and details["previous_uqc"] == "KGS" and details["uqc"] == "GMS"
    assert details["effective_from"] == "2026-11-10"
    assert details["affected_months"] == [{"month": "2026-11", "sale_lines": 2, "return_lines": 1}]
    assert details["confirmation"] == "CORRECT kg FROM 2026-11-10"
    # the earlier days still resolve through the older row and the new row governs only until the next one
    freeze_today(monkeypatch)
    from app.services import uqc_map
    rows = [(k.rsplit(":", 1)[1], v) for k, v in map_rows(db_path).items() if k.startswith("uqc_map:kg:")]
    assert uqc_map.resolve(rows, "2026-11-09") == "KGS" and uqc_map.resolve(rows, "2026-11-10") == "GMS"
    assert uqc_map.resolve(rows, "2026-12-01") == "QTL"
    assert [q(db_path, f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("bills", "bill_lines", "sales_returns")] == [5, 5, 2]   # sales data untouched


def test_correction_for_an_open_ended_range_counts_every_later_month(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    seed_posted_bill(db_path, item_id=3, invoice_no="T-A", day="2026-10-05")
    seed_posted_bill(db_path, item_id=3, invoice_no="T-B", day="2026-11-05")
    seed_posted_bill(db_path, item_id=3, invoice_no="T-C", day="2026-12-03")
    done = correct(client, "Pc", "PCS", "2026-10-01")
    assert done.status_code == 201, done.text
    assert done.json()["previous_uqc"] is None
    assert done.json()["affected_months"] == [
        {"month": "2026-10", "sale_lines": 1, "return_lines": 0}, {"month": "2026-11", "sale_lines": 1, "return_lines": 0},
        {"month": "2026-12", "sale_lines": 1, "return_lines": 0}]


def test_correction_is_refused_for_this_month_the_sentinel_and_dates_below_the_sanity_floor(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    assert correct(client, "Kg", "GMS", MONTH_START).status_code == 409         # not retroactive: use the normal endpoint
    assert correct(client, "Kg", "GMS", "2026-12-20").status_code == 409
    assert correct(client, "Kg", "GMS", SENTINEL).status_code in (409, 422)
    assert correct(client, "Kg", "GMS", "1999-12-31").status_code == 422        # sanity floor 2000-01-01, not a legal date
    assert correct(client, "Kg", "GMS", "2000-01-01").status_code == 201
    assert "uqc_map:kg:2000-01-01" in map_rows(db_path)


def test_correction_cannot_overwrite_an_existing_row_so_the_log_stays_append_only(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert correct(client, "Kg", "KGS", "2026-11-10").status_code == 201
    before = map_rows(db_path)
    assert correct(client, "Kg", "GMS", "2026-11-10").status_code == 409
    assert map_rows(db_path) == before


# =====================================================================
# F. Defensive reads, routes, schema and backup
# =====================================================================
def test_rows_edited_directly_in_the_database_never_break_the_read_api(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    assert put(client, "Kg", "KGS", SENTINEL).status_code == 201
    con = sqlite3.connect(db_path)
    con.executemany("INSERT INTO settings(key,value) VALUES (?,?)", [
        ("uqc_map:kg:not-a-date", "KGS"), ("uqc_map:kg:2026-12-01", "NOPE"), ("uqc_map:nocolon", "KGS"), ("uqc_map:", "KGS")])
    con.commit()
    con.close()
    response = client.get("/api/gst-uqc")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ignored_rows"] == 4
    assert [(r["unit_key"], r["effective_from"], r["uqc"]) for r in body["map"]] == [("kg", SENTINEL, "KGS")]


def test_a_unit_containing_a_colon_round_trips_because_keys_are_parsed_from_the_right(uqc_env, monkeypatch):
    client, db_path = uqc_env
    freeze_today(monkeypatch)
    run(db_path, "INSERT INTO items(id,sku,name,unit,sell_price) VALUES (9,'S9','Odd','1:2 Box',100)")
    assert put(client, "1:2 BOX", "BOX", SENTINEL).status_code == 201
    assert "uqc_map:1:2 box:0000-01-01" in map_rows(db_path)
    units = {u["unit_key"]: u for u in client.get("/api/gst-uqc").json()["units_in_use"]}
    assert units["1:2 box"]["mapping_in_force_today"] == "BOX"


def test_the_new_routes_are_exactly_three_with_no_delete_patch_or_id_routes():
    seen = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/api/gst-uqc"):
            for method in (getattr(route, "methods", None) or set()) - {"HEAD", "OPTIONS"}:
                seen.add((method, path))
    assert seen == {("GET", "/api/gst-uqc"), ("PUT", "/api/gst-uqc/map"), ("POST", "/api/gst-uqc/map/correction")}, sorted(seen)


def test_s1_changes_no_schema_and_adds_no_migration():
    frozen = (ROOT / "FROZEN_SCHEMA_SHA256.txt").read_text(encoding="utf-8")
    actual = hashlib.sha256((ROOT / "schema.sql").read_bytes()).hexdigest()
    assert actual in frozen.lower()
    versions = sorted(p.name for p in (BACKEND / "alembic" / "versions").glob("*.py") if p.name != "__init__.py")
    assert versions == ["0001_schema_baseline.py", "0002_gst_supply.py", "0003_gst_filing_controls.py", "0004_gst_draft_corrections.py", "0005_gst_draft_bill_corrections.py", "0006_sales_return_credit.py", "0007_gst_seller_snapshot_category.py"], versions
    assert "unit_uqc_map" not in (ROOT / "schema.sql").read_text(encoding="utf-8")


def test_mapping_rows_survive_a_backup_and_restore_round_trip(tmp_path, monkeypatch):
    from app.services import auth, backup_restore as br
    from test_c8_backup_restore import make_live

    monkeypatch.setattr(auth, "_test_iterations", 1000)
    live = make_live(tmp_path / "live")
    con = sqlite3.connect(live.db)
    con.executemany("INSERT INTO settings(key,value) VALUES (?,?)", [
        ("uqc_map:kg:0000-01-01", "KGS"), ("uqc_map:kg:2026-12-01", "GMS"), ("uqc_map_list_version", "test-version")])
    con.commit()
    con.close()
    dest = tmp_path / "backups"
    dest.mkdir()
    archive = br.create_backup(live.db, live.key, dest).path
    restored = br.restore_to_folder(archive, tmp_path / "restored")
    rows = q(Path(restored.folder) / "axomkart.db", "SELECT key, value FROM settings WHERE key LIKE 'uqc_map%' ORDER BY key")
    assert rows == [("uqc_map:kg:0000-01-01", "KGS"), ("uqc_map:kg:2026-12-01", "GMS"), ("uqc_map_list_version", "test-version")]
    sessions = q(Path(restored.folder) / "axomkart.db", "SELECT COUNT(*) FROM settings WHERE key LIKE 'auth:session:%'")[0][0]
    assert sessions == 0                                  # restore clears only the sessions, never other settings rows
