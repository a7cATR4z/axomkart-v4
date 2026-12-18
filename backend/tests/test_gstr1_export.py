"""GSTR-1 draft exporter (slice 1): serialization shape against the supplied offline-tool
V3.2.4 synthetic samples, fail-closed gates, and disabled filing readiness.

The samples (backend/tests/data/gstr1-offline-tool-v3.2.4-synthetic*.json) are shape
evidence only. Nothing here calls the output upload-ready or portal-accepted.
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

from app.services import gst_export, gst_reclass  # noqa: E402
from app.services.db import Db  # noqa: E402
from app.services.errors import ServiceError  # noqa: E402
from test_gst_supply import AS, MH, SHOP, gstin  # noqa: E402
from test_module6 import env, q  # noqa: E402,F401

TEA, DAL, BISC = 3, 1, 4            # seed items: 5%, 0%, 18%
ATT = {
    "no_reverse_charge_supplies": True,
    "no_sez_or_deemed_export_supplies": True,
    "no_ecommerce_supplies": True,
    "no_differential_percent_supplies": True,
    "no_export_supplies": True,
    "no_cess_supplies": True,
    "aato_band": "up_to_5cr",
}
SAMPLE2 = json.loads((BACKEND / "tests" / "data" / "gstr1-offline-tool-v3.2.4-synthetic-sections2.json").read_text(encoding="utf-8"))


def run(db, script, params=()):
    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute(script, params)
        con.commit()
    finally:
        con.close()


@pytest.fixture()
def shopdb(env):
    client, db = env
    for key, value in (("shop_gstin", SHOP), ("shop_gst_state_code", "18"), ("gst_cutover_at", "2000-01-01 00:00:00")):
        run(db, "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value))
    return client, db


def _insert(db, script, params=()):
    """Committed insert returning lastrowid (the shared q() helper never commits)."""
    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        cur = con.execute(script, params)
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def line(item_id=TEA, qty=1000, taxable=10000, rate_bp=500, cgst=0, sgst=0, igst=0,
         tax_class="taxable", hsn="1702", uqc="NOS", product="Sugar"):
    return {"item_id": item_id, "qty_milli": qty, "taxable": taxable, "gst_rate_bp": rate_bp,
            "cgst": cgst, "sgst": sgst, "igst": igst, "tax_class": tax_class, "hsn": hsn,
            "uqc_code": uqc, "product": product}


def _totals(lines):
    return {k: sum(int(l[k]) for l in lines) for k in ("taxable", "cgst", "sgst", "igst")}


def add_bill(db, number, *, day="2026-12-05", gstin_value=None, pos="18", supply_type="intra",
             route="pickup", lines, round_off=0, shop_name="Test Shop", shop_address="AT Road, Jorhat",
             supply_category="regular_domestic"):
    """Insert one open bill + snapshot + lines, then post it (real DB triggers apply)."""
    totals = _totals(lines)
    net = totals["taxable"] + totals["cgst"] + totals["sgst"] + totals["igst"] + round_off
    bill_id = _insert(db, "INSERT INTO bills(invoice_no, bill_at, cashier_id, tax_mode, taxable, cgst, sgst, igst, round_off, net_total) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (number, f"{day} 10:00:00", 2, "exclusive", totals["taxable"], totals["cgst"], totals["sgst"],
                 totals["igst"], round_off, net))
    registered = gstin_value is not None
    run(db, "INSERT INTO bill_gst(bill_id, rules_version, supply_route, supply_type, pos_state_code, shop_state_code, "
            "shop_gstin, shop_name, shop_trade_name, shop_address, supply_category, recipient_type, recipient_name, "
            "recipient_address, recipient_gstin, recipient_state_code, delivery_address, delivery_state_code) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (bill_id, 1, route, supply_type, pos, "18", SHOP, shop_name, None, shop_address, supply_category,
         "registered" if registered else "unregistered",
         "Buyer" if registered else None, "1 Road" if registered else None, gstin_value,
         gstin_value[:2] if registered else None,
         "2 Road" if route == "delivery" else None, pos if route == "delivery" else None))
    line_ids = []
    for no, item in enumerate(lines, start=1):
        total = item["taxable"] + item["cgst"] + item["sgst"] + item["igst"]
        line_ids.append(_insert(db, "INSERT INTO bill_lines(bill_id, line_no, item_id, product, hsn, qty_milli, unit_price, "
                              "discount, taxable, gst_rate_bp, cgst, sgst, igst, line_total, unit_cost, cogs, "
                              "tax_class, uqc_code, unit_label) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (bill_id, no, item["item_id"], item["product"], item["hsn"], item["qty_milli"],
                           item["taxable"], 0, item["taxable"], item["gst_rate_bp"], item["cgst"], item["sgst"],
                           item["igst"], total, 0, 0, item["tax_class"], item["uqc_code"], "NOS")))
    if net > 0:
        run(db, "INSERT INTO payments(bill_id, mode, amount) VALUES (?, 'cash', ?)", (bill_id, net))
    run(db, "UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
    return bill_id, line_ids


def add_return(db, bill_id, line_ids, *, number, day="2026-12-06", amounts):
    """amounts: [(bill_line_id, qty_milli, taxable, cgst, sgst, igst), ...]"""
    totals = {"taxable": sum(a[2] for a in amounts), "cgst": sum(a[3] for a in amounts),
              "sgst": sum(a[4] for a in amounts), "igst": sum(a[5] for a in amounts)}
    refund = totals["taxable"] + totals["cgst"] + totals["sgst"] + totals["igst"]
    return_id = _insert(db, "INSERT INTO sales_returns(return_no, return_at, bill_id, refund_mode, refund_amount, taxable, "
                      "cgst, sgst, igst, cogs, cashier_id) VALUES (?,?,?,?,?,?,?,?,?,?,2)",
                  (number, f"{day} 10:00:00", bill_id, "cash", refund, totals["taxable"], totals["cgst"],
                   totals["sgst"], totals["igst"], 0))
    for bill_line_id, qty, taxable, cgst, sgst, igst in amounts:
        item_id = q(db, "SELECT item_id FROM bill_lines WHERE id=?", (bill_line_id,))[0][0]
        run(db, "INSERT INTO sales_return_lines(return_id, bill_line_id, item_id, qty_milli, taxable, cgst, sgst, igst, cogs) "
                "VALUES (?,?,?,?,?,?,?,?,0)", (return_id, bill_line_id, item_id, qty, taxable, cgst, sgst, igst))
    run(db, "UPDATE sales_returns SET status='posted' WHERE id=?", (return_id,))
    return return_id, refund


def export(db, attestations=ATT, period_key="2026-12"):
    from app.db.engine import build_engine
    engine = build_engine(f"sqlite:///{Path(db).as_posix()}")
    try:
        with engine.connect() as conn:
            return gst_export.build_gstr1(Db(conn), "month", period_key, attestations=attestations)
    finally:
        engine.dispose()


def blocked(db, attestations=ATT):
    with pytest.raises(ServiceError) as exc:
        export(db, attestations)
    return exc.value.detail


# ---------- literal header fields (observed; hash never calculated) ----------

def test_hash_and_version_are_the_literal_observed_values(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, pos="18",
             lines=[line(cgst=250, sgst=250)])
    result = export(db)
    payload = result["payload"]
    assert payload["hash"] == "hash"                      # literal from both supplied samples
    assert payload["hash"] == SAMPLE2["hash"]
    assert payload["version"] == "GST3.2.4" == SAMPLE2["version"]
    assert result["meta"]["hash_field"]["value"] == "hash"
    assert result["meta"]["filing_readiness"] == "not_ready_to_file"
    assert result["meta"]["status"] == "draft_not_upload_ready"


# ---------- full-period shape against the sections2 sample ----------

def test_full_period_matches_sample_section_shapes(shopdb):
    _client, db = shopdb
    # B2B inter (MH, 18% IGST) and intra (AS, 5% CGST/SGST)
    add_bill(db, "V4/26-27/000001", gstin_value=MH, pos="27", supply_type="inter", route="delivery",
             lines=[line(item_id=BISC, taxable=10000, rate_bp=1800, igst=1800)])
    add_bill(db, "V4/26-27/000002", day="2026-12-07", gstin_value=AS, pos="18",
             lines=[line(cgst=250, sgst=250)])
    # B2CL: inter unregistered, value Rs 1,18,000 > Rs 1,00,000
    add_bill(db, "V4/26-27/000003", day="2026-12-08", pos="27", supply_type="inter", route="delivery",
             lines=[line(item_id=BISC, taxable=10000000, rate_bp=1800, igst=1800000)])
    # B2CS: intra unregistered tea, partially returned in the same period
    bcs_bill, bcs_lines = add_bill(db, "V4/26-27/000004", day="2026-12-09", pos="18",
                                   lines=[line(qty=10000, taxable=100000, cgst=2500, sgst=2500)])
    add_return(db, bcs_bill, bcs_lines, number="V4C/26-27/000001", day="2026-12-10",
               amounts=[(bcs_lines[0], 1000, 10000, 250, 250, 0)])
    # Nil quadrants: exempt intra unregistered; nil-rated inter registered; reclassified non-GST intra unregistered
    add_bill(db, "V4/26-27/000005", day="2026-12-11", pos="18",
             lines=[line(item_id=DAL, qty=5000, taxable=5000, rate_bp=0, tax_class="exempt")])
    add_bill(db, "V4/26-27/000006", day="2026-12-12", gstin_value=MH, pos="27", supply_type="inter",
             route="delivery", lines=[line(item_id=DAL, qty=7000, taxable=7000, rate_bp=0, tax_class="nil_rated")])
    _b7, l7 = add_bill(db, "V4/26-27/000007", day="2026-12-13", pos="18",
                       lines=[line(item_id=DAL, qty=3000, taxable=3000, rate_bp=0, tax_class=None)])
    run(db, "INSERT INTO gst_line_reclass(bill_line_id, old_class, new_class, reason, user_id, at, batch_ref) "
            "VALUES (?,?,?,?,1,'2026-12-14 10:00:00','batch-test')", (l7[0], None, "non_gst", "Schedule check"))
    # Registered credit note on the MH bill
    mh_bill = q(db, "SELECT id FROM bills WHERE invoice_no='V4/26-27/000001'")[0][0]
    mh_line = q(db, "SELECT id FROM bill_lines WHERE bill_id=?", (mh_bill,))[0][0]
    add_return(db, mh_bill, [mh_line], number="V4C/26-27/000002", day="2026-12-14",
               amounts=[(mh_line, 100, 1000, 0, 0, 180)])
    # One voided walk-in bill (full return): the issued invoice stays counted and the
    # void is a credit note, not a cancelled invoice.
    _bv, lv = add_bill(db, "V4/26-27/000008", day="2026-12-15", pos="18",
                       lines=[line(qty=1000, taxable=10000, cgst=250, sgst=250)])
    void_return, void_refund = add_return(db, _bv, lv, number="V4C/26-27/000003", day="2026-12-15",
                                          amounts=[(lv[0], 1000, 10000, 250, 250, 0)])
    run(db, "INSERT INTO bill_voids(bill_id, return_id, voided_at, voided_by, reason, amount_reversed) "
            "VALUES (?,?,?,1,'entered wrong bill',?)", (_bv, void_return, "2026-12-15 11:00:00", void_refund))

    result = export(db)
    payload = result["payload"]

    # Top-level and per-section nesting mirrors the supplied sample exactly.
    assert set(payload) <= set(SAMPLE2)
    assert payload["gstin"] == SHOP and payload["fp"] == "122026"
    assert set(payload["b2b"][0]) == set(SAMPLE2["b2b"][0])
    assert set(payload["b2b"][0]["inv"][0]) == set(SAMPLE2["b2b"][0]["inv"][0])
    assert set(payload["b2b"][0]["inv"][0]["itms"][0]) == set(SAMPLE2["b2b"][0]["inv"][0]["itms"][0])
    assert set(payload["b2cl"][0]) == set(SAMPLE2["b2cl"][0])
    assert set(payload["b2cl"][0]["inv"][0]) == set(SAMPLE2["b2cl"][0]["inv"][0])
    assert set(payload["b2cs"][0]) == set(SAMPLE2["b2cs"][0])
    assert set(payload["nil"]["inv"][0]) == set(SAMPLE2["nil"]["inv"][0])
    assert set(payload["cdnr"][0]) == set(SAMPLE2["cdnr"][0])
    assert set(payload["cdnr"][0]["nt"][0]) == set(SAMPLE2["cdnr"][0]["nt"][0])
    assert set(payload["cdnr"][0]["nt"][0]["itms"][0]) == set(SAMPLE2["cdnr"][0]["nt"][0]["itms"][0])
    assert set(payload["hsn"]) == set(SAMPLE2["hsn"])
    assert set(payload["hsn"]["hsn_b2b"][0]) == set(SAMPLE2["hsn"]["hsn_b2b"][0])
    assert set(payload["hsn"]["hsn_b2c"][0]) == set(SAMPLE2["hsn"]["hsn_b2c"][0])
    assert set(payload["doc_issue"]["doc_det"][0]) == set(SAMPLE2["doc_issue"]["doc_det"][0])
    assert set(payload["doc_issue"]["doc_det"][0]["docs"][0]) == set(SAMPLE2["doc_issue"]["doc_det"][0]["docs"][0])

    # Values: B2B inter/intra heads, B2CL routing, B2CS netting, nil quadrants, CDNR.
    by_ctin = {entry["ctin"]: entry["inv"][0] for entry in payload["b2b"]}
    assert by_ctin[MH]["pos"] == "27" and by_ctin[MH]["val"] == 118
    assert by_ctin[MH]["itms"][0]["itm_det"] == {"txval": 100, "rt": 18, "iamt": 18, "csamt": 0}
    assert by_ctin[AS]["itms"][0]["itm_det"] == {"txval": 100, "rt": 5, "camt": 2.5, "samt": 2.5, "csamt": 0}
    assert payload["b2cl"][0]["pos"] == "27" and payload["b2cl"][0]["inv"][0]["val"] == 118000
    b2cs_row = next(r for r in payload["b2cs"] if r["sply_ty"] == "INTRA" and r["rt"] == 5)
    assert b2cs_row["typ"] == "OE" and b2cs_row["pos"] == "18"
    assert b2cs_row["txval"] == 900 and b2cs_row["camt"] == 22.5 and b2cs_row["csamt"] == 0
    nil = {row["sply_ty"]: row for row in payload["nil"]["inv"]}
    assert nil["INTRAB2C"] == {"sply_ty": "INTRAB2C", "expt_amt": 50, "nil_amt": 0, "ngsup_amt": 30}
    assert nil["INTRB2B"]["nil_amt"] == 70
    nt = payload["cdnr"][0]["nt"][0]
    assert (payload["cdnr"][0]["ctin"], nt["nt_num"], nt["ntty"], nt["val"], nt["pos"]) == \
        (MH, "V4C/26-27/000002", "C", 11.8, "27")
    assert nt["itms"][0]["itm_det"] == {"txval": 10, "rt": 18, "iamt": 1.8, "csamt": 0}
    # HSN split by recipient registration, saved UQC, net of the B2CS return.
    assert payload["hsn"]["hsn_b2b"][0]["hsn_sc"] == "1702"
    hsn_b2b_18 = next(e for e in payload["hsn"]["hsn_b2b"] if e["rt"] == 18)
    assert hsn_b2b_18["uqc"] == "NOS" and hsn_b2b_18["txval"] == 90 and hsn_b2b_18["iamt"] == 16.2
    hsn_b2c_18 = next(e for e in payload["hsn"]["hsn_b2c"] if e["rt"] == 18)
    assert hsn_b2c_18["txval"] == 100000 and hsn_b2c_18["iamt"] == 18000
    assert payload["hsn"]["hsn_b2c"][0]["txval"] == 80       # rate-0 group: exempt 50 + non-GST 30
    # Documents Issued: invoice entry (doc_num 1) + credit-note entry (doc_num 5, sections3 sample).
    doc_det = payload["doc_issue"]["doc_det"]
    assert [d["doc_num"] for d in doc_det] == [1, 5]
    assert doc_det[0]["doc_typ"] == "Invoices for outward supply"
    docs = doc_det[0]["docs"][0]
    assert docs["from"] == "V4/26-27/000001" and docs["to"] == "V4/26-27/000008"
    assert docs["totnum"] == 8 and docs["cancel"] == 0 and docs["net_issue"] == 8
    credit_docs = doc_det[1]["docs"]
    assert doc_det[1]["doc_typ"] == "Credit Note"
    assert credit_docs == [{"num": 1, "from": "V4C/26-27/000001", "to": "V4C/26-27/000003",
                            "totnum": 3, "cancel": 0, "net_issue": 3}]
    assert result["meta"]["doc_issue_credit_notes"].startswith("sections3-sample")


def test_b2cl_threshold_boundary(shopdb):
    _client, db = shopdb
    # val exactly Rs 1,00,000.00 -> B2CS; one paisa over -> B2CL (18% inter-state).
    add_bill(db, "V4/26-27/000001", pos="27", supply_type="inter", route="delivery",
             lines=[line(item_id=BISC, taxable=8474576, rate_bp=1800, igst=1525424)])
    add_bill(db, "V4/26-27/000002", day="2026-12-06", pos="27", supply_type="inter", route="delivery",
             lines=[line(item_id=BISC, taxable=8474577, rate_bp=1800, igst=1525424)])
    payload = export(db)["payload"]
    assert payload["b2cl"][0]["inv"][0]["val"] == 100000.01
    assert payload["b2cs"][0]["txval"] == 84745.76 and payload["b2cs"][0]["sply_ty"] == "INTER"


def test_unresolved_zero_line_blocks(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", lines=[line(item_id=DAL, taxable=5000, rate_bp=0, tax_class=None)])
    assert "unresolved 0% line" in blocked(db)


def test_mixed_taxable_and_zero_invoice_blocks(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", lines=[line(cgst=250, sgst=250),
                                           line(item_id=DAL, taxable=5000, rate_bp=0, tax_class="exempt")])
    assert "mixed taxable + 0% lines" in blocked(db)


def test_b2cl_origin_credit_note_uses_observed_cdnur_shape(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", pos="27", supply_type="inter", route="delivery",
                                 lines=[line(item_id=BISC, taxable=10000000, rate_bp=1800, igst=1800000)])
    add_return(db, bill_id, line_ids, number="V4C/26-27/000001",
               amounts=[(line_ids[0], 100, 1000, 0, 0, 180)])
    payload = export(db)["payload"]
    note = payload["cdnur"][0]
    assert set(note) == {"nt_num", "nt_dt", "ntty", "val", "typ", "itms", "pos"}
    assert (note["nt_num"], note["ntty"], note["val"], note["typ"], note["pos"]) == (
        "V4C/26-27/000001", "C", 11.8, "B2CL", "27")
    assert note["itms"][0]["itm_det"] == {"txval": 10, "rt": 18, "iamt": 1.8, "csamt": 0}


def test_missing_attestation_blocks(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)])
    detail = blocked(db, attestations={"no_reverse_charge_supplies": True})
    assert "attestations" in detail and "aato_band" not in detail or "no_cess_supplies" in detail


def test_legacy_bill_without_snapshot_blocks(shopdb):
    _client, db = shopdb
    run(db, "INSERT INTO bills(invoice_no, bill_at, cashier_id, tax_mode, taxable, net_total, status) "
            "VALUES ('INV-1','2026-12-05 09:00:00',2,'inclusive',0,0,'posted')")
    assert "without a GST snapshot" in blocked(db)


def test_incomplete_seller_snapshot_blocks_export(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)], shop_name=None)
    assert "incomplete seller snapshot" in blocked(db)


def test_incomplete_seller_snapshot_on_return_blocks_export(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)],
                                 shop_address=None)
    add_return(db, bill_id, line_ids, number="V4C/26-27/000001",
               amounts=[(line_ids[0], 100, 1000, 0, 0, 0)])
    assert "incomplete seller snapshot" in blocked(db)


def test_missing_supply_category_blocks_export(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)], supply_category=None)
    assert "supply_category" in blocked(db)


def test_missing_supply_category_on_return_blocks_export(shopdb):
    _client, db = shopdb
    # The original bill is in an earlier period, so only the return blocker can fire.
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", day="2026-11-20", gstin_value=AS,
                                 lines=[line(cgst=250, sgst=250)], supply_category=None)
    add_return(db, bill_id, line_ids, number="V4C/26-27/000001", day="2026-12-06",
               amounts=[(line_ids[0], 100, 1000, 0, 0, 0)])
    from app.db.engine import build_engine
    from app.services.db import Db
    engine = build_engine(f"sqlite:///{Path(db).as_posix()}")
    try:
        with engine.connect() as conn:
            with pytest.raises(ServiceError) as exc:
                gst_export.build_gstr1(Db(conn), "month", "2026-12", attestations=ATT)
    finally:
        engine.dispose()
    codes = {b["code"] for b in exc.value.blockers}
    assert "missing_supply_category_return" in codes and "missing_supply_category" not in codes


def test_filed_period_blocks(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)])
    run(db, "INSERT INTO settings(key, value) VALUES ('period_locked_through','2026-12-31') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
    run(db, "INSERT INTO gst_filed_periods(return_type, period_start, period_end, filed_on, totals_json, "
            "unresolved_at_filing, recorded_by, recorded_at) VALUES "
            "('GSTR-1','2026-12-01','2026-12-31','2026-12-31','{}',0,1,'2026-12-31 10:00:00')")
    assert "already-filed" in blocked(db)


def test_missing_saved_uqc_blocks_hsn(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250, uqc="")])
    assert "saved UQC code is missing" in blocked(db)


def test_sections3_sample_credit_note_doc_issue_entry():
    """sections3 demonstrates exactly one credit-note Documents-Issued entry for its
    single cdnr note: doc_num 5, "Credit Note", from==to==nt_num, totnum 1, cancel 0,
    net_issue 1. Cancellation/multi-series semantics are NOT inferred from demo rows."""
    sample = json.loads((BACKEND / "tests" / "data" /
                         "gstr1-offline-tool-v3.2.4-synthetic-sections3.json").read_text(encoding="utf-8"))
    entries = {entry["doc_num"]: entry for entry in sample["doc_issue"]["doc_det"]}
    assert entries[gst_export.DOC_NUM_CREDIT_NOTE]["doc_typ"] == gst_export.DOC_TYP_CREDIT_NOTE == "Credit Note"
    assert entries[5]["docs"] == [{"num": 1, "to": "CN-DEMO-001", "from": "CN-DEMO-001",
                                    "totnum": 1, "cancel": 0, "net_issue": 1}]
    assert sample["cdnr"][0]["nt"][0]["nt_num"] == "CN-DEMO-001"
    assert gst_export.DOC_NUM_INVOICES == 1 and gst_export.DOC_NUM_DEBIT_NOTE_OBSERVED == 4


def test_credit_note_emitted_in_doc_issue_single_note(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=MH, pos="27", supply_type="inter",
                                 route="delivery",
                                 lines=[line(item_id=BISC, taxable=10000, rate_bp=1800, igst=1800)])
    add_return(db, bill_id, line_ids, number="V4C/26-27/000001", day="2026-12-06",
               amounts=[(line_ids[0], 100, 1000, 0, 0, 180)])
    result = export(db)
    payload = result["payload"]
    assert payload["cdnr"][0]["nt"][0]["ntty"] == "C"
    doc_det = payload["doc_issue"]["doc_det"]
    assert [entry["doc_num"] for entry in doc_det] == [1, gst_export.DOC_NUM_CREDIT_NOTE]
    assert doc_det[1]["doc_typ"] == "Credit Note"
    assert doc_det[1]["docs"] == [{"num": 1, "from": "V4C/26-27/000001", "to": "V4C/26-27/000001",
                                   "totnum": 1, "cancel": 0, "net_issue": 1}]
    assert result["meta"]["doc_issue_credit_notes"].startswith("sections3-sample")
    assert result["meta"]["filing_readiness"] == "not_ready_to_file"
    assert result["meta"]["status"] == "draft_not_upload_ready"


def test_void_in_later_period_does_not_change_earlier_invoice_count(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", day="2026-11-20", gstin_value=AS, pos="18",
                                 lines=[line(qty=1000, taxable=10000, cgst=250, sgst=250)])
    # Void the November invoice in December: full return + bill_voids dated in December.
    void_return, void_refund = add_return(db, bill_id, line_ids, number="V4C/26-27/000001",
                                          day="2026-12-06", amounts=[(line_ids[0], 1000, 10000, 250, 250, 0)])
    run(db, "INSERT INTO bill_voids(bill_id, return_id, voided_at, voided_by, reason, amount_reversed) "
            "VALUES (?,?,?,1,'entered wrong bill',?)", (bill_id, void_return, "2026-12-06 11:00:00", void_refund))
    # A December invoice keeps the HSN period group non-negative (existing HSN netting gate).
    add_bill(db, "V4/26-27/000002", day="2026-12-07", gstin_value=AS, pos="18",
             lines=[line(qty=2000, taxable=20000, cgst=500, sgst=500)])

    november = export(db, period_key="2026-11")["payload"]
    assert [d["doc_num"] for d in november["doc_issue"]["doc_det"]] == [gst_export.DOC_NUM_INVOICES]
    assert november["doc_issue"]["doc_det"][0]["docs"] == [
        {"num": 1, "from": "V4/26-27/000001", "to": "V4/26-27/000001",
         "totnum": 1, "cancel": 0, "net_issue": 1}]

    december = export(db, period_key="2026-12")["payload"]
    assert [d["doc_num"] for d in december["doc_issue"]["doc_det"]] == [
        gst_export.DOC_NUM_INVOICES, gst_export.DOC_NUM_CREDIT_NOTE]
    assert december["doc_issue"]["doc_det"][0]["docs"] == [
        {"num": 1, "from": "V4/26-27/000002", "to": "V4/26-27/000002",
         "totnum": 1, "cancel": 0, "net_issue": 1}]
    assert december["doc_issue"]["doc_det"][1]["docs"] == [
        {"num": 1, "from": "V4C/26-27/000001", "to": "V4C/26-27/000001",
         "totnum": 1, "cancel": 0, "net_issue": 1}]
    assert december["cdnr"][0]["nt"][0]["nt_num"] == "V4C/26-27/000001"


def test_void_in_same_month_keeps_invoice_issued_and_counts_credit_note(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", day="2026-12-05", gstin_value=AS, pos="18",
                                 lines=[line(qty=1000, taxable=10000, cgst=250, sgst=250)])
    void_return, void_refund = add_return(db, bill_id, line_ids, number="V4C/26-27/000001",
                                          day="2026-12-15", amounts=[(line_ids[0], 1000, 10000, 250, 250, 0)])
    run(db, "INSERT INTO bill_voids(bill_id, return_id, voided_at, voided_by, reason, amount_reversed) "
            "VALUES (?,?,?,1,'entered wrong bill',?)", (bill_id, void_return, "2026-12-15 11:00:00", void_refund))

    payload = export(db)["payload"]
    doc_det = payload["doc_issue"]["doc_det"]
    assert [d["doc_num"] for d in doc_det] == [gst_export.DOC_NUM_INVOICES, gst_export.DOC_NUM_CREDIT_NOTE]
    assert doc_det[0]["docs"] == [
        {"num": 1, "from": "V4/26-27/000001", "to": "V4/26-27/000001",
         "totnum": 1, "cancel": 0, "net_issue": 1}]
    assert doc_det[1]["docs"] == [
        {"num": 1, "from": "V4C/26-27/000001", "to": "V4C/26-27/000001",
         "totnum": 1, "cancel": 0, "net_issue": 1}]
    assert payload["cdnr"][0]["nt"][0]["nt_num"] == "V4C/26-27/000001"


def test_multiple_invoice_series_and_single_credit_note_series(shopdb):
    _client, db = shopdb
    first_id, first_lines = add_bill(db, "V4/26-27/000001", day="2026-12-05", gstin_value=AS, pos="18",
                                     lines=[line(qty=1000, taxable=10000, cgst=250, sgst=250)])
    second_id, second_lines = add_bill(db, "V4B/26-27/000001", day="2026-12-06", gstin_value=AS, pos="18",
                                       lines=[line(qty=1000, taxable=10000, cgst=250, sgst=250)])
    # Partial return on series V4 and a void on series V4B, both in the single V4C series.
    add_return(db, first_id, first_lines, number="V4C/26-27/000001", day="2026-12-07",
               amounts=[(first_lines[0], 100, 1000, 25, 25, 0)])
    void_return, void_refund = add_return(db, second_id, second_lines, number="V4C/26-27/000002",
                                          day="2026-12-08", amounts=[(second_lines[0], 1000, 10000, 250, 250, 0)])
    run(db, "INSERT INTO bill_voids(bill_id, return_id, voided_at, voided_by, reason, amount_reversed) "
            "VALUES (?,?,?,1,'entered wrong bill',?)", (second_id, void_return, "2026-12-08 11:00:00", void_refund))

    payload = export(db)["payload"]
    doc_det = payload["doc_issue"]["doc_det"]
    assert [d["doc_num"] for d in doc_det] == [gst_export.DOC_NUM_INVOICES, gst_export.DOC_NUM_CREDIT_NOTE]
    assert doc_det[0]["docs"] == [
        {"num": 1, "from": "V4/26-27/000001", "to": "V4/26-27/000001",
         "totnum": 1, "cancel": 0, "net_issue": 1},
        {"num": 2, "from": "V4B/26-27/000001", "to": "V4B/26-27/000001",
         "totnum": 1, "cancel": 0, "net_issue": 1}]
    assert doc_det[1]["docs"] == [
        {"num": 1, "from": "V4C/26-27/000001", "to": "V4C/26-27/000002",
         "totnum": 2, "cancel": 0, "net_issue": 2}]


def test_non_voided_invoices_stay_issued_and_not_cancelled(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", day="2026-12-05", gstin_value=AS, pos="18",
                                 lines=[line(qty=2000, taxable=20000, cgst=500, sgst=500)])
    add_bill(db, "V4/26-27/000002", day="2026-12-06", gstin_value=AS, pos="18",
             lines=[line(qty=1000, taxable=10000, cgst=250, sgst=250)])
    add_return(db, bill_id, line_ids, number="V4C/26-27/000001", day="2026-12-07",
               amounts=[(line_ids[0], 100, 1000, 25, 25, 0)])

    payload = export(db)["payload"]
    doc_det = payload["doc_issue"]["doc_det"]
    assert [d["doc_num"] for d in doc_det] == [gst_export.DOC_NUM_INVOICES, gst_export.DOC_NUM_CREDIT_NOTE]
    assert doc_det[0]["docs"] == [
        {"num": 1, "from": "V4/26-27/000001", "to": "V4/26-27/000002",
         "totnum": 2, "cancel": 0, "net_issue": 2}]
    assert doc_det[1]["docs"] == [
        {"num": 1, "from": "V4C/26-27/000001", "to": "V4C/26-27/000001",
         "totnum": 1, "cancel": 0, "net_issue": 1}]


def test_credit_notes_in_multiple_series_block(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=MH, pos="27", supply_type="inter",
                                 route="delivery",
                                 lines=[line(item_id=BISC, qty=10000, taxable=10000, rate_bp=1800, igst=1800)])
    add_return(db, bill_id, line_ids, number="V4C/26-27/000001", day="2026-12-06",
               amounts=[(line_ids[0], 100, 1000, 0, 0, 180)])
    add_return(db, bill_id, line_ids, number="V4X/26-27/000002", day="2026-12-07",
               amounts=[(line_ids[0], 100, 1000, 0, 0, 180)])
    assert "multiple number series" in blocked(db)


# ---------- guarded API download (owner/manager only; blockers refuse) ----------

def draft_body(**over):
    body = {"period_type": "month", "period_key": "2026-12", "attestations": dict(ATT)}
    body.update(over)
    return body


def test_api_draft_download_success_owner_and_manager(shopdb):
    client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)])
    expected_name = f'gstr1-DRAFT-122026-{SHOP}-NOT-UPLOAD-READY.json'
    for actor in (None, 4):                       # default owner, then manager
        if actor is None:
            response = client.post("/api/gst/gstr1-draft", json=draft_body())
        else:
            with client.acting_as(actor):
                response = client.post("/api/gst/gstr1-draft", json=draft_body())
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/json")
        assert response.headers["content-disposition"] == f'attachment; filename="{expected_name}"'
        assert response.headers["x-draft-status"] == "draft_not_upload_ready"
        assert response.headers["x-filing-readiness"] == "not_ready_to_file"
        payload = response.json()
        assert payload["gstin"] == SHOP and payload["fp"] == "122026" and payload["hash"] == "hash"
        assert payload["doc_issue"]["doc_det"][0]["doc_num"] == 1


def test_api_draft_blocker_response_refuses_download(shopdb):
    client, db = shopdb
    add_bill(db, "V4/26-27/000001", lines=[line(item_id=DAL, taxable=5000, rate_bp=0, tax_class=None)])
    response = client.post("/api/gst/gstr1-draft", json=draft_body())
    assert response.status_code == 409
    assert "unresolved 0% line" in response.json()["detail"]
    assert "content-disposition" not in response.headers


def test_api_draft_permissions_cashier_and_viewer_denied(shopdb):
    client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)])
    for actor in (2, 3):                          # cashier, viewer (seed ids)
        with client.acting_as(actor):
            response = client.post("/api/gst/gstr1-draft", json=draft_body())
        assert response.status_code == 403, response.text
        assert "Only owners and managers" in response.json()["detail"]
        assert "content-disposition" not in response.headers


def test_api_draft_missing_or_false_attestation_refused(shopdb):
    client, db = shopdb
    add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)])
    incomplete = draft_body(attestations={"aato_band": "up_to_5cr"})
    assert client.post("/api/gst/gstr1-draft", json=incomplete).status_code == 422
    false_flag = dict(ATT, no_cess_supplies=False)
    response = client.post("/api/gst/gstr1-draft", json=draft_body(attestations=false_flag))
    assert response.status_code == 409 and "no_cess_supplies" in response.json()["detail"]


# ---------- preview-and-correct workflow ----------

def _preview(db, attestations=ATT):
    from app.db.engine import build_engine
    engine = build_engine(f"sqlite:///{Path(db).as_posix()}")
    try:
        with engine.connect() as conn:
            return gst_export.preview_gstr1(Db(conn), "month", "2026-12", attestations=attestations)
    finally:
        engine.dispose()


def test_preview_unresolved_then_reclassify_changes_json(shopdb):
    _client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001",
                                  lines=[line(item_id=DAL, taxable=5000, rate_bp=0, tax_class=None)])
    first = _preview(db)
    assert first["ready_to_download"] is False and first["payload"] is None
    assert first["meta"]["filing_readiness"] == "not_ready_to_file"
    assert first["meta"]["ready_to_file"] is False and first["meta"]["offline_tool_open_verified"] is False
    blocker = next(b for b in first["blockers"] if b["code"] == "unresolved_zero_line")
    assert blocker["category"] == "correctable_in_app"
    assert blocker["invoice_no"] == "V4/26-27/000001" and blocker["line_id"] == line_ids[0]
    assert blocker["current_value"]["taxable_paise"] == 5000
    assert blocker["correction"]["type"] == "reclassify" and blocker["correction"]["bill_line_id"] == line_ids[0]

    from app.db.engine import build_engine
    engine = build_engine(f"sqlite:///{Path(db).as_posix()}")
    try:
        with engine.connect() as conn:
            saved = gst_reclass.classify(Db(conn), user_id=1, role="owner", bill_line_ids=line_ids,
                                         new_class="exempt", reason="Unbranded pulses - schedule verified", confirm=True)
    finally:
        engine.dispose()
    assert saved["saved"] is True
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='gst_lines_classified'") == [(1,)]

    second = _preview(db)
    assert second["ready_to_download"] is True and second["blockers"] == []
    assert second["payload"]["nil"]["inv"] == [
        {"sply_ty": "INTRAB2C", "expt_amt": 50, "nil_amt": 0, "ngsup_amt": 0}]


def test_preview_api_blockers_then_download_after_correction(shopdb):
    client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001",
                                  lines=[line(item_id=DAL, taxable=5000, rate_bp=0, tax_class=None)])
    preview = client.post("/api/gst/gstr1-preview", json=draft_body())
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["ready_to_download"] is False and body["payload"] is None
    assert body["blockers"][0]["code"] == "unresolved_zero_line"
    assert body["blockers"][0]["category"] == "correctable_in_app"
    assert client.post("/api/gst/gstr1-draft", json=draft_body()).status_code == 409

    corrected = client.post("/api/gst/reclassifications", json={
        "bill_line_ids": line_ids, "new_class": "non_gst", "reason": "Petrol-schedule check", "confirm": True})
    assert corrected.status_code == 200 and corrected.json()["saved"] is True

    preview2 = client.post("/api/gst/gstr1-preview", json=draft_body()).json()
    assert preview2["ready_to_download"] is True and preview2["blockers"] == []
    assert preview2["payload"]["nil"]["inv"][0]["ngsup_amt"] == 50
    assert preview2["meta"]["schema_check"]["passed"] is True
    assert preview2["meta"]["ready_to_file"] is False and preview2["meta"]["offline_tool_open_verified"] is False

    download = client.post("/api/gst/gstr1-draft", json=draft_body())
    assert download.status_code == 200
    assert q(db, "SELECT user_id FROM audit_log WHERE action='gstr1_draft_downloaded'") == [(1,)]


def test_schema_issues_detector(shopdb):
    bad = {"gstin": "bad", "fp": "2026-12", "bogus": 1,
           "b2b": [{"ctin": "x", "inv": [{"inum": "1", "idt": "2026-12-01"}]}]}
    issues = gst_export._schema_issues(bad)
    assert any("gstin" in i for i in issues) and any("fp" in i for i in issues)
    assert any("unobserved key bogus" in i for i in issues) and any("val" in i for i in issues)


def _correct(db, **kwargs):
    from app.db.engine import build_engine
    engine = build_engine(f"sqlite:///{Path(db).as_posix()}")
    try:
        with engine.connect() as conn:
            return gst_export.correct_draft_field(Db(conn), **kwargs)
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def _hsn_master_fixture(tmp_path, monkeypatch):
    """Every exporter test runs with a tmp GSTN-master fixture (1701/1702) unless it opts out."""
    path = tmp_path / "autouse_gst_hsn_master.json"
    path.write_text(json.dumps([{"code": c, "description": f"Chapter {c} goods"} for c in ("1701", "1702")]),
                    encoding="utf-8")
    monkeypatch.setenv("GST_HSN_MASTER_PATH", str(path))


def _write_hsn_master(tmp_path, monkeypatch, codes=("1701", "1702")):
    path = tmp_path / "gst_hsn_master.json"
    path.write_text(json.dumps([{"code": c, "description": f"Chapter {c} goods"} for c in codes]), encoding="utf-8")
    monkeypatch.setenv("GST_HSN_MASTER_PATH", str(path))
    return path


def test_draft_correction_hsn_uqc_unblocks_and_preserves_posted_line(shopdb, tmp_path, monkeypatch):
    _write_hsn_master(tmp_path, monkeypatch)
    _client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS,
                                  lines=[line(cgst=250, sgst=250, hsn="", uqc="")])
    first = _preview(db)
    codes = {b["code"] for b in first["blockers"]}
    assert "hsn_missing_or_short" in codes          # HSN is checked before UQC on the same line
    for blocker in first["blockers"]:
        assert blocker["category"] == "correctable_in_app"
        assert blocker["correction"]["type"] == "draft_field"
        assert blocker["correction"]["bill_line_id"] == line_ids[0]

    fixed_hsn = _correct(db, user_id=1, role="owner", bill_line_id=line_ids[0], field="hsn",
                         new_value="1702", reason="HSN verified from purchase invoice")
    assert fixed_hsn["before"] == "" and fixed_hsn["after"] == "1702" and fixed_hsn["at"]
    midway = _preview(db)                            # next blocker on the same line surfaces
    assert {b["code"] for b in midway["blockers"]} == {"uqc_missing"} and midway["payload"] is None
    fixed_uqc = _correct(db, user_id=1, role="owner", bill_line_id=line_ids[0], field="uqc_code",
                         new_value="NOS", reason="Pieces sold per unit")
    assert fixed_uqc["before"] == "" and fixed_uqc["after"] == "NOS"
    assert q(db, "SELECT hsn, uqc_code FROM bill_lines WHERE id=?", (line_ids[0],)) == [("", "")]  # posted line untouched

    second = _preview(db)
    assert second["ready_to_download"] is True and second["blockers"] == []
    entry = second["payload"]["hsn"]["hsn_b2b"][0]
    assert entry["hsn_sc"] == "1702" and entry["uqc"] == "NOS"
    history = second["draft_corrections"]
    assert [(h["field_name"], h["old_value"], h["new_value"], h["actor_name"]) for h in history] == \
        [("hsn", "", "1702", "Owner"), ("uqc_code", "", "NOS", "Owner")]
    assert all(h["reason"] and h["at"] for h in history)


def test_draft_correction_validation(shopdb, tmp_path, monkeypatch):
    _write_hsn_master(tmp_path, monkeypatch)
    _client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)])
    base = {"user_id": 1, "role": "owner", "bill_line_id": line_ids[0], "field": "hsn",
            "new_value": "1701", "reason": "check"}
    for override, fragment in (({"field": "taxable"}, "field must be one of"),
                               ({"new_value": "ABC"}, "2-8 digits"),
                               ({"new_value": "9999"}, "not in the GSTN HSN master"),
                               ({"field": "uqc_code", "new_value": "XXX"}, "specific code"),
                               ({"field": "uqc_code", "new_value": "OTH"}, "specific code"),
                               ({"reason": "  "}, "reason"),
                               ({"role": "cashier"}, "owner or manager")):
        with pytest.raises(ServiceError) as exc:
            _correct(db, **{**base, **override})
        assert fragment in exc.value.detail, override
    _correct(db, **base)
    with pytest.raises(ServiceError) as exc:      # same effective value again: no silent no-op
        _correct(db, **base)
    assert "already has that" in exc.value.detail


def test_api_draft_correction_flow_and_download_uses_corrected_preview(shopdb, tmp_path, monkeypatch):
    _write_hsn_master(tmp_path, monkeypatch)
    client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS,
                                  lines=[line(cgst=250, sgst=250, hsn="", uqc="")])
    preview = client.post("/api/gst/gstr1-preview", json=draft_body()).json()
    assert preview["ready_to_download"] is False
    assert preview["blockers"][0]["correction"]["type"] == "draft_field"

    with client.acting_as(2):                     # cashier cannot store corrections
        denied = client.post("/api/gst/draft-corrections", json={
            "bill_line_id": line_ids[0], "field": "hsn", "new_value": "1702", "reason": "check"})
    assert denied.status_code == 403

    for field, value in (("hsn", "1702"), ("uqc_code", "NOS")):
        saved = client.post("/api/gst/draft-corrections", json={
            "bill_line_id": line_ids[0], "field": field, "new_value": value, "reason": "verified"})
        assert saved.status_code == 200, saved.text
        assert saved.json()["after"] == value and saved.json()["before"] == ""

    preview2 = client.post("/api/gst/gstr1-preview", json=draft_body()).json()
    assert preview2["ready_to_download"] is True and len(preview2["draft_corrections"]) == 2
    download = client.post("/api/gst/gstr1-draft", json=draft_body())
    assert download.status_code == 200
    assert download.json()["hsn"]["hsn_b2b"][0]["hsn_sc"] == "1702"
    assert q(db, "SELECT hsn, uqc_code FROM bill_lines WHERE id=?", (line_ids[0],)) == [("", "")]


def test_schema_issues_money_arithmetic(shopdb):
    payload = {"gstin": SHOP, "fp": "122026",
               "cdnr": [{"ctin": MH, "nt": [{"nt_num": "CN-1", "nt_dt": "15-12-2026", "ntty": "C", "val": 999,
                                             "itms": [{"num": 1, "itm_det": {"txval": 10, "rt": 18, "iamt": 1.8, "csamt": 0}}]}]}],
               "b2b": [{"ctin": AS, "inv": [{"inum": "V4/1", "idt": "15-12-2026", "val": 105.5, "pos": "18",
                                             "rchrg": "N", "inv_typ": "R",
                                             "itms": [{"num": 1, "itm_det": {"txval": 100, "rt": 5, "camt": 2.5, "samt": 2.5, "csamt": 0}}]}]}]}
    issues = gst_export._schema_issues(payload)
    assert any("cdnr.nt" in i and "arithmetic" in i for i in issues)          # strict for notes
    assert not any("b2b.inv" in i and "arithmetic" in i for i in issues)      # 50p round-off tolerated
    payload["b2b"][0]["inv"][0]["val"] = 500
    assert any("b2b.inv" in i and "arithmetic" in i for i in gst_export._schema_issues(payload))


def test_hsn_correction_blocked_without_master(shopdb, monkeypatch):
    monkeypatch.delenv("GST_HSN_MASTER_PATH", raising=False)
    monkeypatch.setattr(gst_export, "HSN_MASTER_PATH", str(Path(shopdb[1]).parent / "no-such-master.json"))
    _client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS,
                                  lines=[line(cgst=250, sgst=250, hsn="")])
    preview = _preview(db)
    blocker = next(b for b in preview["blockers"] if b["code"] == "hsn_missing_or_short")
    assert blocker["category"] == "not_yet_mapped" and blocker["correction"]["type"] == "none"
    assert "gst_hsn_master.json" in blocker["correction"]["route"]
    master_blocker = next(b for b in preview["blockers"] if b["code"] == "hsn_master_unavailable")
    assert master_blocker["category"] == "not_yet_mapped"
    assert "gst_hsn_master.json" in master_blocker["correction"]["route"]
    assert preview["meta"]["hsn_master_available"] is False
    assert preview["meta"]["hsn_master_available"] is False
    with pytest.raises(ServiceError) as exc:
        _correct(db, user_id=1, role="owner", bill_line_id=line_ids[0], field="hsn",
                 new_value="1702", reason="check")
    assert "HSN master is not available" in exc.value.detail


def test_saved_hsn_not_in_master_blocks_and_is_draft_correctable(shopdb):
    _client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS,
                                  lines=[line(cgst=250, sgst=250, hsn="9999")])
    first = _preview(db)
    blocker = next(b for b in first["blockers"] if b["code"] == "hsn_not_in_master")
    assert blocker["category"] == "correctable_in_app" and blocker["correction"]["type"] == "draft_field"
    assert blocker["current_value"] == {"hsn": "9999"}
    assert first["meta"]["hsn_master_available"] is True
    _correct(db, user_id=1, role="owner", bill_line_id=line_ids[0], field="hsn",
             new_value="1702", reason="HSN picked from Table-12 master list")
    second = _preview(db)
    assert second["ready_to_download"] is True
    assert second["payload"]["hsn"]["hsn_b2b"][0]["hsn_sc"] == "1702"
    assert second["payload"]["hsn"]["hsn_b2b"][0]["desc"] == "Chapter 1702 goods"   # master description wins
    assert q(db, "SELECT hsn FROM bill_lines WHERE id=?", (line_ids[0],)) == [("9999",)]


def test_invalid_recipient_gstin_blocker_and_bill_correction(shopdb):
    _client, db = shopdb
    bad = AS[:-1] + ("0" if AS[-1] != "0" else "1")
    assert not gst_export.gst_supply.valid_gstin(bad)
    bill_id, _lines = add_bill(db, "V4/26-27/000001", gstin_value=bad, pos="18",
                               lines=[line(cgst=250, sgst=250)])
    first = _preview(db)
    blocker = next(b for b in first["blockers"] if b["code"] == "invalid_recipient_gstin")
    assert blocker["category"] == "correctable_in_app" and blocker["invoice_no"] == "V4/26-27/000001"
    assert blocker["correction"] == {"type": "draft_bill_field", "bill_id": bill_id, "field": "recipient_gstin",
                                     "route": blocker["correction"]["route"]}
    from app.db.engine import build_engine
    engine = build_engine(f"sqlite:///{Path(db).as_posix()}")
    try:
        with engine.connect() as conn:
            saved = gst_export.correct_bill_draft_field(
                Db(conn), user_id=1, role="owner", bill_id=bill_id, field="recipient_gstin",
                new_value=AS, reason="GSTIN corrected from buyer invoice copy")
    finally:
        engine.dispose()
    assert saved["before"] == bad and saved["after"] == AS
    assert q(db, "SELECT recipient_gstin FROM bill_gst WHERE bill_id=?", (bill_id,)) == [(bad,)]  # snapshot untouched
    second = _preview(db)
    assert second["ready_to_download"] is True
    assert second["payload"]["b2b"][0]["ctin"] == AS
    assert [(h["field_name"], h["new_value"]) for h in second["draft_corrections"]] == [("recipient_gstin", AS)]


def test_draft_corrections_history_api_required_params(shopdb):
    client, _db = shopdb
    assert client.get("/api/gst/draft-corrections").status_code == 422
    assert client.get("/api/gst/draft-corrections", params={"period_type": "month"}).status_code == 422
    ok = client.get("/api/gst/draft-corrections", params={"period_type": "month", "period_key": "2026-12"})
    assert ok.status_code == 200 and ok.json() == {"corrections": []}


def test_hsn_master_malformed_fails_closed(shopdb, tmp_path, monkeypatch):
    bad = tmp_path / "bad_master.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("GST_HSN_MASTER_PATH", str(bad))
    _client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS, lines=[line(cgst=250, sgst=250)])
    preview = _preview(db)
    assert any(b["code"] == "hsn_master_unavailable" for b in preview["blockers"])
    assert preview["meta"]["hsn_master_available"] is False
    with pytest.raises(ServiceError) as exc:
        _correct(db, user_id=1, role="owner", bill_line_id=line_ids[0], field="hsn",
                 new_value="1702", reason="check")
    assert "HSN master is not available" in exc.value.detail


# ---------- Table 12 minimum-digit rule against the installed production master ----------

def _use_production_master(monkeypatch):
    monkeypatch.setenv("GST_HSN_MASTER_PATH", str(BACKEND / "app" / "data" / "gst_hsn_master.json"))


def _hsn_bill(db, number, code):
    return add_bill(db, number, gstin_value=AS, lines=[line(cgst=250, sgst=250, hsn=code)])


def test_hsn_min_digits_up_to_5cr_blocks_short_master_code(shopdb, monkeypatch):
    _use_production_master(monkeypatch)
    codes, _descs = gst_export._hsn_master()
    assert "01" in codes                                    # membership passes...
    _client, db = shopdb
    _hsn_bill(db, "V4/26-27/000001", "01")
    preview = _preview(db)                                  # ATT band = up_to_5cr (min 4)
    assert preview["ready_to_download"] is False and preview["payload"] is None
    blocker = next(b for b in preview["blockers"] if b["code"] == "hsn_missing_or_short")
    assert blocker["current_value"] == {"hsn": "01"}        # ...but length blocks it
    assert not any(b["code"] == "hsn_not_in_master" for b in preview["blockers"])


def test_hsn_min_digits_up_to_5cr_allows_four_digits(shopdb, monkeypatch):
    _use_production_master(monkeypatch)
    _client, db = shopdb
    _hsn_bill(db, "V4/26-27/000001", "1702")
    preview = _preview(db)
    assert preview["ready_to_download"] is True and preview["blockers"] == []
    assert preview["payload"]["hsn"]["hsn_b2b"][0]["hsn_sc"] == "1702"


def test_hsn_min_digits_above_5cr_blocks_four_digits(shopdb, monkeypatch):
    _use_production_master(monkeypatch)
    _client, db = shopdb
    _hsn_bill(db, "V4/26-27/000001", "1702")
    preview = _preview(db, attestations={**ATT, "aato_band": "above_5cr"})
    assert preview["ready_to_download"] is False and preview["payload"] is None
    blocker = next(b for b in preview["blockers"] if b["code"] == "hsn_missing_or_short")
    assert blocker["current_value"] == {"hsn": "1702"}      # 4 digits < 6 required above Rs 5 Cr


def test_hsn_min_digits_above_5cr_allows_six_digits(shopdb, monkeypatch):
    _use_production_master(monkeypatch)
    codes, _descs = gst_export._hsn_master()
    assert "010121" in codes
    _client, db = shopdb
    _hsn_bill(db, "V4/26-27/000001", "010121")
    preview = _preview(db, attestations={**ATT, "aato_band": "above_5cr"})
    assert preview["ready_to_download"] is True and preview["blockers"] == []
    assert preview["payload"]["hsn"]["hsn_b2b"][0]["hsn_sc"] == "010121"


def test_hsn_min_digits_missing_or_invalid_aato_never_permits(shopdb, monkeypatch):
    _use_production_master(monkeypatch)
    _client, db = shopdb
    _hsn_bill(db, "V4/26-27/000001", "01")                  # short code, missing band
    missing_band = {k: v for k, v in ATT.items() if k != "aato_band"}
    preview = _preview(db, attestations=missing_band)
    assert preview["ready_to_download"] is False and preview["payload"] is None
    codes = {b["code"] for b in preview["blockers"]}
    assert "aato_band_missing" in codes and "hsn_missing_or_short" in codes
    _hsn_bill(db, "V4/26-27/000002", "1702")                # 4-digit code, invalid band value
    preview2 = _preview(db, attestations={**ATT, "aato_band": "huge"})
    assert preview2["ready_to_download"] is False and preview2["payload"] is None
    assert any(b["code"] == "aato_band_missing" for b in preview2["blockers"])


# ---------- Slice 06: HSN/UQC and Table 12/13 edge blockers ----------

def test_oth_uqc_blocks_and_draft_correction_unblocks_table12(shopdb):
    _client, db = shopdb
    _bill_id, line_ids = add_bill(db, "V4/26-27/000001", gstin_value=AS,
                                  lines=[line(cgst=250, sgst=250, uqc="OTH")])
    first = _preview(db)
    assert first["ready_to_download"] is False and first["payload"] is None
    blocker = next(b for b in first["blockers"] if b["code"] == "uqc_oth_unverified")
    assert blocker["category"] == "correctable_in_app"
    assert blocker["line_id"] == line_ids[0]
    assert blocker["correction"]["type"] == "draft_field"
    _correct(db, user_id=1, role="owner", bill_line_id=line_ids[0], field="uqc_code",
             new_value="NOS", reason="Pieces per unit verified")
    assert q(db, "SELECT uqc_code FROM bill_lines WHERE id=?", (line_ids[0],)) == [("OTH",)]
    second = _preview(db)
    assert second["ready_to_download"] is True and second["blockers"] == []
    assert second["payload"]["hsn"]["hsn_b2b"][0]["uqc"] == "NOS"


def test_negative_b2cs_and_hsn_nets_keep_unmapped_blockers(shopdb):
    _client, db = shopdb
    bill_id, line_ids = add_bill(db, "V4/26-27/000001", day="2026-11-20", pos="18",
                                 lines=[line(qty=1000, taxable=10000, cgst=250, sgst=250)])
    add_return(db, bill_id, line_ids, number="V4C/26-27/000001", day="2026-12-06",
               amounts=[(line_ids[0], 1000, 10000, 250, 250, 0)])
    preview = _preview(db)
    assert preview["ready_to_download"] is False and preview["payload"] is None
    codes = {b["code"] for b in preview["blockers"]}
    assert {"b2cs_negative_net", "hsn_negative_net"} <= codes
    for blocker in preview["blockers"]:
        if blocker["code"] in ("b2cs_negative_net", "hsn_negative_net"):
            assert blocker["category"] == "not_yet_mapped"
            assert blocker["correction"]["type"] == "none"
            assert "verified sample" in blocker["correction"]["route"]


def test_mixed_non_gst_and_unresolved_classification_blockers(shopdb):
    _client, db = shopdb
    add_bill(db, "V4/26-27/000001", day="2026-12-05", pos="18",
             lines=[line(cgst=250, sgst=250),
                    line(item_id=DAL, qty=1000, taxable=5000, rate_bp=0, tax_class="non_gst")])
    add_bill(db, "V4/26-27/000002", day="2026-12-06", pos="18",
             lines=[line(item_id=DAL, qty=1000, taxable=5000, rate_bp=0, tax_class=None)])
    preview = _preview(db)
    assert preview["ready_to_download"] is False and preview["payload"] is None
    by_code = {b["code"]: b for b in preview["blockers"]}
    assert "mixed_zero_lines" in by_code and "unresolved_zero_line" in by_code
    mixed = by_code["mixed_zero_lines"]
    assert mixed["invoice_no"] == "V4/26-27/000001" and mixed["category"] == "not_yet_mapped"
    unresolved = by_code["unresolved_zero_line"]
    assert unresolved["invoice_no"] == "V4/26-27/000002"
    assert unresolved["category"] == "correctable_in_app" and unresolved["correction"]["type"] == "reclassify"
