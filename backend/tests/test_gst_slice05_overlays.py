"""Slice 05: saved snapshots, effective reclassification and draft-only overlays.

Focused regression tests for the GSTR-1 draft and GST workings data layers:
- workings use saved HSN and snapshot GSTIN (current customer master only for legacy),
  the effective classification overlay, and current UQC resolution;
- draft corrections and reclassification change only their intended reports;
- filed periods reject prohibited corrections;
- unresolved, mixed and unobserved 0% return cases keep clear blockers.
"""
import json
import sqlite3
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from test_gst_workings import PERIOD, PERIOD_KEY, REPORT, TODAY, db_rows, gst_env  # noqa: F401
from test_gst_supply import AS, MH, SHOP, gstin
from app.services import billing, sales_returns
from app.services.gst_export import B2CL_THRESHOLD_PAISE

ATTESTATIONS = {
    "no_reverse_charge_supplies": True,
    "no_sez_or_deemed_export_supplies": True,
    "no_ecommerce_supplies": True,
    "no_differential_percent_supplies": True,
    "no_export_supplies": True,
    "no_cess_supplies": True,
    "aato_band": "up_to_5cr",
}

M_START = TODAY.replace(day=1)
M_END = (M_START + timedelta(days=32)).replace(day=1) - timedelta(days=1)
PREV_LAST = M_START - timedelta(days=1)
AS2 = gstin("18", "BBBBB2222B")


def day(n):
    return f"{M_START:%Y-%m}-{n:02d}"


def prev_day(n):
    return f"{PREV_LAST:%Y-%m}-{n:02d}"


def run(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def set_settings(db_path, values):
    for key, value in values.items():
        run(db_path, "INSERT INTO settings(key,value) VALUES (?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def setup_shop(db_path, *, cutover=True):
    set_settings(db_path, {"shop_gstin": SHOP, "shop_gst_state_code": "18",
                           "shop_name": "Test Shop", "shop_address": "AT Road, Jorhat"})
    if cutover:
        run(db_path, "INSERT INTO settings(key,value) VALUES ('gst_cutover_at','2000-01-01 00:00:00')")


def set_uqc_map(db_path, unit_key, effective_from, uqc):
    set_settings(db_path, {f"uqc_map:{unit_key}:{effective_from}": uqc})


def create_item(client, *, sku, name="Synthetic item", unit="Kg", sell_price=10500,
                gst_rate_bp=500, hsn="1702", allow_fraction=1, tax_class=None):
    body = {"sku": sku, "name": name, "unit": unit, "sell_price": sell_price, "cost_price": 0,
            "gst_rate_bp": gst_rate_bp, "hsn": hsn, "allow_fraction": allow_fraction}
    if tax_class is not None:
        body["tax_class"] = tax_class
    response = client.post("/api/items", json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def create_customer(client, *, name="Buyer", gstin_value=AS, address="1 Road"):
    response = client.post("/api/customers", json={"name": name, "gstin": gstin_value, "address": address})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def post_opening(client, *, as_of, lines, cash=1):
    zeros = {"status": "verified", "input_cgst": 0, "input_sgst": 0, "input_igst": 0,
             "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0}
    response = client.post("/api/opening", json={"as_of": as_of, "cash": cash,
                                                 "equity_account": "3000", "lines": lines,
                                                 "gst_opening": zeros})
    assert response.status_code == 201, response.text


def post_sale(client, monkeypatch, *, lines, customer_id=None, business_day):
    monkeypatch.setattr(billing, "now_ist", lambda: f"{business_day} 12:00:00")
    body = {"customer_id": customer_id, "lines": lines}
    preview = client.post("/api/bills/preview", json=body)
    assert preview.status_code == 200, preview.text
    amount = preview.json()["net_total"]
    body["payments"] = [{"mode": "cash", "amount": amount, "tendered": amount}]
    response = client.post("/api/bills", json=body,
                           headers={"Idempotency-Key": f"slice05-sale-{uuid4()}"})
    assert response.status_code == 201, response.text
    return response.json()


def post_return(client, monkeypatch, *, bill_id, bill_line_id, qty_milli, business_day):
    monkeypatch.setattr(sales_returns, "now_ist", lambda: f"{business_day} 12:00:00")
    body = {"bill_id": bill_id, "refund_mode": "cash", "approved_by": 1,
            "lines": [{"bill_line_id": bill_line_id, "qty_milli": qty_milli}]}
    response = client.post("/api/returns", json=body,
                           headers={"Idempotency-Key": f"slice05-return-{uuid4()}"})
    assert response.status_code == 201, response.text
    return response.json()


def get_workings(client):
    response = client.get(REPORT, params=PERIOD)
    assert response.status_code == 200, response.text
    return response.json()


def preview_draft(client, *, attestations=None):
    response = client.post("/api/gst/gstr1-preview", json={
        "period_type": "month", "period_key": PERIOD_KEY,
        "attestations": dict(attestations or ATTESTATIONS),
    })
    assert response.status_code == 200, response.text
    return response.json()


def invoice_html(client, bill_id):
    response = client.get(f"/api/bills/{bill_id}/print", params={"format": "invoice_a5"})
    assert response.status_code == 200, response.text
    return response.text


def credit_note_html(client, return_id):
    response = client.get(f"/api/returns/{return_id}/credit-note")
    assert response.status_code == 200, response.text
    return response.text


def without_generated_at(report):
    return {key: value for key, value in report.items() if key != "generated_at_ist"}


def to_paise(value):
    return int(Decimal(str(value)) * 100)


@pytest.fixture(autouse=True)
def hsn_master(tmp_path, monkeypatch):
    path = tmp_path / "slice05_hsn_master.json"
    path.write_text(json.dumps([{"code": c, "description": f"Chapter {c} goods"}
                                for c in ("1701", "1702")]), encoding="utf-8")
    monkeypatch.setenv("GST_HSN_MASTER_PATH", str(path))
    return path


def test_master_edits_after_sale_keep_saved_invoice_and_credit_note_snapshots(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-SNAP", name="Snapshot item", unit="Kg",
                              sell_price=10500, gst_rate_bp=500, hsn="1702")
        customer_id = create_customer(client, name="Snapshot Buyer", gstin_value=AS,
                                      address="1 Buyer Road")
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                         customer_id=customer_id, business_day=day(3))
        line_id = sale["lines"][0]["id"]
        saved_bill = db_rows(
            db_path,
            "SELECT shop_name, shop_address, shop_gstin, recipient_name, recipient_address, "
            "recipient_gstin, supply_category FROM bill_gst WHERE bill_id=?", (sale["id"],))
        saved_line = db_rows(
            db_path,
            "SELECT product, hsn, gst_rate_bp, tax_class, uqc_code, unit_label "
            "FROM bill_lines WHERE id=?", (line_id,))
        assert saved_bill == [("Test Shop", "AT Road, Jorhat", SHOP, "Snapshot Buyer",
                               "1 Buyer Road", AS, "regular_domestic")]
        assert saved_line == [("Snapshot item", "1702", 500, "taxable", "KGS", "Kg")]

        invoice_before = invoice_html(client, sale["id"])
        returned = post_return(client, monkeypatch, bill_id=sale["id"], bill_line_id=line_id,
                               qty_milli=400, business_day=day(4))
        credit_before = credit_note_html(client, returned["id"])
        assert "Snapshot item" in invoice_before and "Snapshot Buyer" in invoice_before
        assert "1702" in invoice_before and "Snapshot Buyer" in credit_before
        assert "1702" in credit_before

        # Later master edits: item, company profile and the customer record.
        updated_item = client.put(f"/api/items/{item_id}", json={
            "name": "Renamed item", "hsn": "1701", "gst_rate_bp": 1800, "sell_price": 23600})
        assert updated_item.status_code == 200, updated_item.text
        updated_profile = client.put("/api/company-profile", json={
            "shop_name": "Renamed Shop", "shop_address": "New Shop Road",
            "shop_gstin": SHOP, "shop_gst_state_code": "18"})
        assert updated_profile.status_code == 200, updated_profile.text
        run(db_path, "UPDATE customers SET name=?, address=?, gstin=? WHERE id=?",
            ("Renamed Buyer", "New Buyer Road", MH, customer_id))

        assert db_rows(
            db_path,
            "SELECT shop_name, shop_address, shop_gstin, recipient_name, recipient_address, "
            "recipient_gstin, supply_category FROM bill_gst WHERE bill_id=?", (sale["id"],)) == saved_bill
        assert db_rows(
            db_path,
            "SELECT product, hsn, gst_rate_bp, tax_class, uqc_code, unit_label "
            "FROM bill_lines WHERE id=?", (line_id,)) == saved_line

        invoice_after = invoice_html(client, sale["id"])
        credit_after = credit_note_html(client, returned["id"])
        for html in (invoice_after, credit_after):
            assert "Test Shop" in html and "AT Road, Jorhat" in html
            assert "Snapshot Buyer" in html and "1 Buyer Road" in html and AS in html
            assert "Renamed Shop" not in html and "New Shop Road" not in html
            assert "Renamed Buyer" not in html and "New Buyer Road" not in html
            assert "Renamed item" not in html and "1701" not in html
        assert MH not in invoice_after and MH not in credit_after

        report = get_workings(client)
        assert report["outward"]["b2c"] == [] and report["outward"]["gstin_exception"] == []
        assert report["outward"]["b2b"] == [{
            "gst_rate_bp": 500, "taxable_paise": 6000, "cgst_paise": 150,
            "sgst_paise": 150, "igst_paise": 0, "document_count": 2}]
        assert report["hsn_summary"] == []
        assert report["hsn_summary_b2b"][0]["hsn"] == "1702"
        assert report["hsn_summary_b2b"][0]["uqc"] == "KGS"

        result = preview_draft(client)
        assert result["ready_to_download"] is True and result["blockers"] == []
        payload = result["payload"]
        assert payload["b2b"][0]["ctin"] == AS
        assert payload["b2b"][0]["inv"][0]["itms"][0]["itm_det"] == {
            "txval": 100, "rt": 5, "camt": 2.5, "samt": 2.5, "csamt": 0}
        assert payload["hsn"]["hsn_b2b"][0]["hsn_sc"] == "1702"
        assert payload["hsn"]["hsn_b2b"][0]["uqc"] == "KGS"
        assert payload["cdnr"][0]["ctin"] == AS


def test_item_unit_and_mapping_change_after_sale_change_workings_uqc_only(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-UQC", unit="Kg", sell_price=10500,
                              gst_rate_bp=500, hsn="1702")
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                         business_day=day(3))
        line_id = sale["lines"][0]["id"]
        assert db_rows(db_path, "SELECT uqc_code, unit_label FROM bill_lines WHERE id=?",
                       (line_id,)) == [("KGS", "Kg")]

        before = get_workings(client)
        assert before["hsn_summary"][0]["uqc"] == "KGS"
        first_draft = preview_draft(client)
        assert first_draft["payload"]["hsn"]["hsn_b2c"][0]["uqc"] == "KGS"

        # Mapping change after the sale: workings re-resolve with the document date;
        # saved and draft-corrected values stay on the sale-time UQC.
        set_uqc_map(db_path, "kg", day(1), "GMS")
        after_mapping = get_workings(client)
        assert after_mapping["hsn_summary"][0]["uqc"] == "GMS"
        assert db_rows(db_path, "SELECT uqc_code, unit_label FROM bill_lines WHERE id=?",
                       (line_id,)) == [("KGS", "Kg")]
        assert preview_draft(client)["payload"]["hsn"]["hsn_b2c"][0]["uqc"] == "KGS"

        # Item unit change after the sale (a master edit the item API refuses once history
        # exists; direct SQL simulates a master record edited outside that guard).
        run(db_path, "UPDATE items SET unit='Pack' WHERE id=?", (item_id,))
        set_uqc_map(db_path, "pack", "0000-01-01", "PAC")
        after_unit = get_workings(client)
        assert after_unit["hsn_summary"][0]["uqc"] == "PAC"
        assert after_unit["hsn_summary"][0]["unit_labels"] == ["Pack"]
        assert db_rows(db_path, "SELECT uqc_code, unit_label FROM bill_lines WHERE id=?",
                       (line_id,)) == [("KGS", "Kg")]
        second_draft = preview_draft(client)
        assert second_draft["payload"]["hsn"]["hsn_b2c"][0]["uqc"] == "KGS"
        assert "Pack" not in invoice_html(client, sale["id"])


def test_draft_hsn_and_uqc_corrections_change_draft_only(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-DRAFT", unit="Kg", sell_price=10500,
                              gst_rate_bp=500, hsn="1702")
        customer_id = create_customer(client, name="Buyer", gstin_value=AS)
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                         customer_id=customer_id, business_day=day(3))
        line_id = sale["lines"][0]["id"]
        report_before = get_workings(client)
        draft_before = preview_draft(client)
        assert draft_before["ready_to_download"] is True
        assert draft_before["payload"]["hsn"]["hsn_b2b"][0]["hsn_sc"] == "1702"
        assert draft_before["payload"]["hsn"]["hsn_b2b"][0]["uqc"] == "KGS"
        invoice_before = invoice_html(client, sale["id"])
        assert "1702" in invoice_before

        for field, value in (("hsn", "1701"), ("uqc_code", "NOS")):
            response = client.post("/api/gst/draft-corrections", json={
                "bill_line_id": line_id, "field": field, "new_value": value,
                "reason": "verified from purchase invoice"})
            assert response.status_code == 200, response.text

        assert db_rows(db_path, "SELECT hsn, uqc_code FROM bill_lines WHERE id=?",
                       (line_id,)) == [("1702", "KGS")]
        draft_after = preview_draft(client)
        assert draft_after["ready_to_download"] is True and draft_after["blockers"] == []
        entry = draft_after["payload"]["hsn"]["hsn_b2b"][0]
        assert entry["hsn_sc"] == "1701" and entry["uqc"] == "NOS"
        assert entry["desc"] == "Chapter 1701 goods"
        assert [(c["field_name"], c["new_value"]) for c in draft_after["draft_corrections"]] == [
            ("hsn", "1701"), ("uqc_code", "NOS")]

        report_after = get_workings(client)
        assert without_generated_at(report_after) == without_generated_at(report_before)
        assert report_after["hsn_summary_b2b"][0]["hsn"] == "1702"
        assert report_after["hsn_summary_b2b"][0]["uqc"] == "KGS"
        invoice_after = invoice_html(client, sale["id"])
        assert invoice_after == invoice_before
        assert "1702" in invoice_after and "1701" not in invoice_after


def test_reclassification_changes_workings_and_draft_class_only(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-CLASS", unit="Kg", sell_price=3000,
                              gst_rate_bp=0, hsn="1702")
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                         business_day=day(3))
        line_id = sale["lines"][0]["id"]
        assert db_rows(db_path, "SELECT tax_class FROM bill_lines WHERE id=?",
                       (line_id,)) == [(None,)]

        report_before = get_workings(client)
        assert report_before["data_gaps"]["unresolved_zero_rate_lines"] == 1
        assert report_before["classification_pending"][0]["bill_line_id"] == line_id
        assert report_before["readiness_reasons"] == ["unresolved_zero_rate_lines"]
        assert report_before["tax_class_summary"] == [{
            "tax_class": "unresolved", "supply_type": "intra",
            "recipient_type": "unregistered", "taxable_paise": 3000}]

        blocked = preview_draft(client)
        assert blocked["ready_to_download"] is False and blocked["payload"] is None
        blocker = next(b for b in blocked["blockers"] if b["code"] == "unresolved_zero_line")
        assert blocker["line_id"] == line_id
        assert blocker["category"] == "correctable_in_app"
        assert blocker["correction"]["type"] == "reclassify"

        invoice_before = invoice_html(client, sale["id"])
        assert "BILL OF SUPPLY" in invoice_before.upper()
        assert "(Exempt)" not in invoice_before

        response = client.post("/api/gst/reclassifications", json={
            "bill_line_ids": [line_id], "new_class": "exempt",
            "reason": "Schedule verified", "confirm": True})
        assert response.status_code == 200, response.text
        assert response.json()["saved"] is True
        assert db_rows(db_path, "SELECT tax_class FROM bill_lines WHERE id=?",
                       (line_id,)) == [(None,)]

        report_after = get_workings(client)
        assert "classification_pending" not in report_after
        assert report_after["data_gaps"]["unresolved_zero_rate_lines"] == 0
        assert "unresolved_zero_rate_lines" not in report_after["readiness_reasons"]
        assert report_after["tax_class_summary"] == [{
            "tax_class": "exempt", "supply_type": "intra",
            "recipient_type": "unregistered", "taxable_paise": 3000}]
        assert report_before["outward"]["unclassified_zero_rate"]
        for key in ("b2c", "gstin_exception", "all_documents"):
            assert report_after["outward"][key] == report_before["outward"][key]
        assert report_after["outward"]["unclassified_zero_rate"] == []
        assert report_after["hsn_summary"] == report_before["hsn_summary"]

        allowed = preview_draft(client)
        assert allowed["ready_to_download"] is True and allowed["blockers"] == []
        assert allowed["payload"]["nil"]["inv"] == [{
            "sply_ty": "INTRAB2C", "expt_amt": 30, "nil_amt": 0, "ngsup_amt": 0}]
        assert allowed["payload"]["hsn"]["hsn_b2c"][0]["rt"] == 0

        invoice_after = invoice_html(client, sale["id"])
        assert invoice_after == invoice_before
        assert "(Exempt)" not in invoice_after


def test_buyer_gstin_draft_correction_changes_draft_grouping_only(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-GSTIN", unit="Kg", sell_price=10500,
                              gst_rate_bp=500, hsn="1702")
        customer_id = create_customer(client, name="Buyer", gstin_value=AS)
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                         customer_id=customer_id, business_day=day(3))
        line_id = sale["lines"][0]["id"]
        returned = post_return(client, monkeypatch, bill_id=sale["id"], bill_line_id=line_id,
                               qty_milli=400, business_day=day(4))

        report_before = get_workings(client)
        invoice_before = invoice_html(client, sale["id"])
        credit_before = credit_note_html(client, returned["id"])
        draft_before = preview_draft(client)
        assert draft_before["ready_to_download"] is True
        assert [group["ctin"] for group in draft_before["payload"]["b2b"]] == [AS]
        assert [group["ctin"] for group in draft_before["payload"]["cdnr"]] == [AS]
        assert AS in invoice_before and AS2 not in invoice_before
        assert AS in credit_before and AS2 not in credit_before
        assert AS2 != AS and AS2 != SHOP

        response = client.post("/api/gst/draft-bill-corrections", json={
            "bill_id": sale["id"], "field": "recipient_gstin", "new_value": AS2,
            "reason": "buyer invoice copy"})
        assert response.status_code == 200, response.text
        assert response.json()["before"] == AS and response.json()["after"] == AS2
        assert db_rows(db_path, "SELECT recipient_gstin FROM bill_gst WHERE bill_id=?",
                       (sale["id"],)) == [(AS,)]

        draft_after = preview_draft(client)
        assert draft_after["ready_to_download"] is True
        assert [group["ctin"] for group in draft_after["payload"]["b2b"]] == [AS2]
        assert [group["ctin"] for group in draft_after["payload"]["cdnr"]] == [AS2]
        assert draft_after["payload"]["b2b"][0]["inv"][0]["inum"] == sale["invoice_no"]

        report_after = get_workings(client)
        assert without_generated_at(report_after) == without_generated_at(report_before)
        invoice_after = invoice_html(client, sale["id"])
        credit_after = credit_note_html(client, returned["id"])
        assert AS in invoice_after and AS2 not in invoice_after
        assert AS in credit_after and AS2 not in credit_after


def test_filed_period_rejects_draft_and_reclassification_corrections(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-FILED", unit="Kg", sell_price=3000,
                              gst_rate_bp=0, hsn="1702")
        customer_id = create_customer(client, name="Buyer", gstin_value=AS)
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                         customer_id=customer_id, business_day=day(3))
        line_id = sale["lines"][0]["id"]

        period_start, period_end = M_START.isoformat(), M_END.isoformat()
        set_settings(db_path, {"period_locked_through": period_end})
        run(db_path,
            "INSERT INTO gst_filed_periods(return_type, period_start, period_end, filed_on, "
            "totals_json, unresolved_at_filing, recorded_by, recorded_at) "
            "VALUES ('GSTR-1', ?, ?, ?, '{}', 1, 1, ?)",
            (period_start, period_end, period_end, f"{period_end} 10:00:00"))

        hsn_response = client.post("/api/gst/draft-corrections", json={
            "bill_line_id": line_id, "field": "hsn", "new_value": "1701", "reason": "check"})
        assert hsn_response.status_code == 409, hsn_response.text
        assert "already recorded as filed" in hsn_response.json()["detail"]

        uqc_response = client.post("/api/gst/draft-corrections", json={
            "bill_line_id": line_id, "field": "uqc_code", "new_value": "NOS", "reason": "check"})
        assert uqc_response.status_code == 409, uqc_response.text
        assert "already recorded as filed" in uqc_response.json()["detail"]

        bill_response = client.post("/api/gst/draft-bill-corrections", json={
            "bill_id": sale["id"], "field": "recipient_gstin", "new_value": AS2,
            "reason": "check"})
        assert bill_response.status_code == 409, bill_response.text
        assert "already recorded as filed" in bill_response.json()["detail"]

        reclass_response = client.post("/api/gst/reclassifications", json={
            "bill_line_ids": [line_id], "new_class": "exempt",
            "reason": "check", "confirm": True})
        assert reclass_response.status_code == 409, reclass_response.text
        assert "already filed" in reclass_response.json()["detail"]

        # The frozen schema triggers reject the same writes even if called directly.
        with pytest.raises(sqlite3.IntegrityError):
            run(db_path, "INSERT INTO gst_draft_corrections(bill_line_id, field_name, old_value, "
                         "new_value, reason, user_id, at) VALUES (?,?,?,?,?,?,?)",
                (line_id, "hsn", "1702", "1701", "check", 1, f"{day(5)} 10:00:00"))
        with pytest.raises(sqlite3.IntegrityError):
            run(db_path, "INSERT INTO gst_draft_bill_corrections(bill_id, field_name, old_value, "
                         "new_value, reason, user_id, at) VALUES (?,?,?,?,?,?,?)",
                (sale["id"], "recipient_gstin", AS, AS2, "check", 1, f"{day(5)} 10:00:00"))
        with pytest.raises(sqlite3.IntegrityError):
            run(db_path, "INSERT INTO gst_line_reclass(bill_line_id, old_class, new_class, reason, "
                         "user_id, at, batch_ref) VALUES (?,?,?,?,?,?,?)",
                (line_id, None, "exempt", "check", 1, f"{day(5)} 10:00:00", "slice05"))

        assert db_rows(db_path, "SELECT COUNT(*) FROM gst_draft_corrections") == [(0,)]
        assert db_rows(db_path, "SELECT COUNT(*) FROM gst_draft_bill_corrections") == [(0,)]
        assert db_rows(db_path, "SELECT COUNT(*) FROM gst_line_reclass") == [(0,)]

        blocked = preview_draft(client)
        assert blocked["ready_to_download"] is False and blocked["payload"] is None
        assert "filed_period" in {b["code"] for b in blocked["blockers"]}


def test_legacy_bill_workings_uses_current_customer_master_and_draft_blocks_legacy(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        # No cutover yet: this sale is a legacy bill with no bill_gst row.
        setup_shop(db_path, cutover=False)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-LEGACY", unit="Kg", sell_price=10500,
                              gst_rate_bp=500, hsn="1702")
        customer_id = create_customer(client, name="Legacy Buyer", gstin_value=AS,
                                      address="1 Legacy Road")
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                         customer_id=customer_id, business_day=day(3))
        line_id = sale["lines"][0]["id"]
        assert db_rows(db_path, "SELECT COUNT(*) FROM bill_gst WHERE bill_id=?",
                       (sale["id"],)) == [(0,)]
        post_return(client, monkeypatch, bill_id=sale["id"], bill_line_id=line_id,
                    qty_milli=400, business_day=day(4))

        report_before = get_workings(client)
        assert report_before["outward"]["gstin_exception"] == [{
            "gst_rate_bp": 500, "taxable_paise": 6000, "cgst_paise": 150,
            "sgst_paise": 150, "igst_paise": 0, "document_count": 2}]
        assert report_before["outward"]["b2c"] == []
        assert report_before["data_gaps"]["gstin_exception_documents"] == 2

        # Legacy fallback reads the current customer master, not a sale-time snapshot.
        run(db_path, "UPDATE customers SET gstin='', name='Changed Buyer' WHERE id=?",
            (customer_id,))
        report_after = get_workings(client)
        assert report_after["outward"]["gstin_exception"] == []
        assert report_after["outward"]["b2c"] == [{
            "gst_rate_bp": 500, "taxable_paise": 6000, "cgst_paise": 150,
            "sgst_paise": 150, "igst_paise": 0, "document_count": 2}]
        assert report_after["data_gaps"]["gstin_exception_documents"] == 0

        legacy_invoice = invoice_html(client, sale["id"])
        assert "Changed Buyer" in legacy_invoice and "Legacy Buyer" not in legacy_invoice

        blocked = preview_draft(client)
        assert blocked["ready_to_download"] is False and blocked["payload"] is None
        codes = {b["code"] for b in blocked["blockers"]}
        assert {"legacy_bills", "legacy_returns"} <= codes
        legacy_bill = next(b for b in blocked["blockers"] if b["code"] == "legacy_bills")
        assert "without a GST snapshot" in legacy_bill["message"]
        assert legacy_bill["category"] == "requires_source_correction"


def test_workings_reconciles_to_draft_without_overlays_except_uqc(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        taxable_item = create_item(client, sku="S05-REC-TAX", unit="Kg", sell_price=10500,
                                   gst_rate_bp=500, hsn="1702")
        exempt_item = create_item(client, sku="S05-REC-EXEMPT", unit="Kg", sell_price=3000,
                                  gst_rate_bp=0, hsn="1701", tax_class="exempt")
        customer_id = create_customer(client, name="Buyer", gstin_value=AS)
        post_opening(client, as_of=prev_day(20), lines=[
            {"item_id": taxable_item, "qty_milli": 100000, "unit_cost": 0},
            {"item_id": exempt_item, "qty_milli": 10000, "unit_cost": 0}])
        post_sale(client, monkeypatch, lines=[{"item_id": taxable_item, "qty_milli": 1000}],
                  customer_id=customer_id, business_day=day(3))
        b2c_sale = post_sale(client, monkeypatch,
                             lines=[{"item_id": taxable_item, "qty_milli": 2000}],
                             business_day=day(4))
        post_sale(client, monkeypatch, lines=[{"item_id": exempt_item, "qty_milli": 1000}],
                  business_day=day(5))
        post_return(client, monkeypatch, bill_id=b2c_sale["id"],
                    bill_line_id=b2c_sale["lines"][0]["id"], qty_milli=500,
                    business_day=day(6))

        # No draft corrections or reclassification: only current UQC resolution differs.
        set_uqc_map(db_path, "kg", day(1), "GMS")
        report = get_workings(client)
        result = preview_draft(client)
        assert result["ready_to_download"] is True and result["blockers"] == []
        payload = result["payload"]

        workings_total = {head: sum(int(row[head + "_paise"])
                                    for row in report["outward"]["all_documents"])
                          for head in ("taxable", "cgst", "sgst", "igst")}
        assert workings_total == {"taxable": 28000, "cgst": 625, "sgst": 625, "igst": 0}
        draft_total = {"taxable": 0, "cgst": 0, "sgst": 0, "igst": 0}

        def add_item(det):
            draft_total["taxable"] += to_paise(det.get("txval", 0))
            draft_total["cgst"] += to_paise(det.get("camt", 0))
            draft_total["sgst"] += to_paise(det.get("samt", 0))
            draft_total["igst"] += to_paise(det.get("iamt", 0))

        for group in payload.get("b2b", []):
            for inv in group["inv"]:
                for item in inv["itms"]:
                    add_item(item["itm_det"])
        for row in payload.get("b2cs", []):
            add_item(row)
        for row in payload.get("nil", {}).get("inv", []):
            draft_total["taxable"] += (to_paise(row.get("expt_amt", 0))
                                       + to_paise(row.get("nil_amt", 0))
                                       + to_paise(row.get("ngsup_amt", 0)))
        assert draft_total == workings_total

        workings_b2b, draft_b2b = report["hsn_summary_b2b"], payload["hsn"]["hsn_b2b"]
        assert sum(row["taxable_paise"] for row in workings_b2b) == 10000
        assert sum(to_paise(entry["txval"]) for entry in draft_b2b) == 10000
        assert sum(row["cgst_paise"] for row in workings_b2b) == 250
        assert sum(to_paise(entry["camt"]) for entry in draft_b2b) == 250
        assert all(row["uqc"] == "GMS" for row in workings_b2b)
        assert all(entry["uqc"] == "KGS" for entry in draft_b2b)

        workings_b2c, draft_b2c = report["hsn_summary"], payload["hsn"]["hsn_b2c"]
        assert sum(row["taxable_paise"] for row in workings_b2c) == 18000
        assert sum(to_paise(entry["txval"]) for entry in draft_b2c) == 18000
        assert sum(row["cgst_paise"] for row in workings_b2c) == 375
        assert sum(to_paise(entry["camt"]) for entry in draft_b2c) == 375
        assert all(row["uqc"] == "GMS" for row in workings_b2c)
        assert all(entry["uqc"] == "KGS" for entry in draft_b2c)


def test_unresolved_mixed_and_zero_return_cases_keep_clear_blockers(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        unresolved_item = create_item(client, sku="S05-BLK-UNRES", unit="Kg", sell_price=3000,
                                      gst_rate_bp=0, hsn="1702")
        exempt_item = create_item(client, sku="S05-BLK-EXEMPT", unit="Kg", sell_price=3000,
                                  gst_rate_bp=0, hsn="1702", tax_class="exempt")
        taxable_item = create_item(client, sku="S05-BLK-TAX", unit="Kg", sell_price=10500,
                                   gst_rate_bp=500, hsn="1702")
        post_opening(client, as_of=prev_day(20), lines=[
            {"item_id": unresolved_item, "qty_milli": 10000, "unit_cost": 0},
            {"item_id": exempt_item, "qty_milli": 10000, "unit_cost": 0},
            {"item_id": taxable_item, "qty_milli": 10000, "unit_cost": 0}])
        unresolved_sale = post_sale(client, monkeypatch,
                                    lines=[{"item_id": unresolved_item, "qty_milli": 1000}],
                                    business_day=day(3))
        mixed_sale = post_sale(client, monkeypatch, lines=[
            {"item_id": taxable_item, "qty_milli": 1000},
            {"item_id": exempt_item, "qty_milli": 1000}], business_day=day(4))
        zero_sale = post_sale(client, monkeypatch,
                              lines=[{"item_id": exempt_item, "qty_milli": 2000}],
                              business_day=day(5))
        post_return(client, monkeypatch, bill_id=zero_sale["id"],
                    bill_line_id=zero_sale["lines"][0]["id"], qty_milli=1000,
                    business_day=day(6))

        blocked = preview_draft(client)
        assert blocked["ready_to_download"] is False and blocked["payload"] is None
        by_code = {}
        for blocker in blocked["blockers"]:
            by_code.setdefault(blocker["code"], []).append(blocker)
        assert {"unresolved_zero_line", "mixed_zero_lines", "zero_line_return"} <= set(by_code)

        unresolved = by_code["unresolved_zero_line"][0]
        assert unresolved["line_id"] == unresolved_sale["lines"][0]["id"]
        assert unresolved["category"] == "correctable_in_app"
        assert unresolved["correction"]["type"] == "reclassify"
        assert "unresolved 0% line" in unresolved["message"]

        mixed = by_code["mixed_zero_lines"][0]
        assert mixed["invoice_no"] == mixed_sale["invoice_no"]
        assert mixed["category"] == "not_yet_mapped"
        assert "mixed taxable + 0% lines" in mixed["message"]

        zero_return = by_code["zero_line_return"][0]
        assert zero_return["invoice_no"] == zero_sale["invoice_no"]
        assert zero_return["category"] == "not_yet_mapped"
        assert "return of a 0% line" in zero_return["message"]


def test_snapshot_gstin_takes_precedence_when_customer_master_is_cleared(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        item_id = create_item(client, sku="S05-SNAPSHOT-GSTIN", unit="Kg",
                              sell_price=10500, gst_rate_bp=500, hsn="1702")
        customer_id = create_customer(client, name="Snapshot GSTIN Buyer",
                                      gstin_value=AS, address="1 Snapshot Road")
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 5000, "unit_cost": 0}])
        post_sale(client, monkeypatch, lines=[{"item_id": item_id, "qty_milli": 1000}],
                  customer_id=customer_id, business_day=day(3))

        report_before = get_workings(client)
        assert report_before["outward"]["b2b"] == [{
            "gst_rate_bp": 500, "taxable_paise": 10000, "cgst_paise": 250,
            "sgst_paise": 250, "igst_paise": 0, "document_count": 1}]
        assert report_before["outward"]["b2c"] == []
        assert report_before["outward"]["gstin_exception"] == []

        run(db_path, "UPDATE customers SET gstin='' WHERE id=?", (customer_id,))

        report_after = get_workings(client)
        assert without_generated_at(report_after) == without_generated_at(report_before)
        assert report_after["outward"]["b2b"] == report_before["outward"]["b2b"]
        assert report_after["outward"]["b2c"] == []
        assert report_after["outward"]["gstin_exception"] == []


def test_pure_zero_interstate_unregistered_above_b2cl_threshold_is_blocked(gst_env, monkeypatch):
    client, db_path = gst_env
    with client.acting_as(1):
        setup_shop(db_path)
        set_uqc_map(db_path, "kg", "0000-01-01", "KGS")
        expected_net_total_paise = B2CL_THRESHOLD_PAISE + 100
        item_id = create_item(client, sku="S05-PURE-ZERO-B2CL", unit="Kg",
                              sell_price=expected_net_total_paise // 10,
                              gst_rate_bp=0, hsn="1702",
                              tax_class="exempt")
        post_opening(client, as_of=prev_day(20),
                     lines=[{"item_id": item_id, "qty_milli": 50000, "unit_cost": 0}])
        sale = post_sale(client, monkeypatch,
                         lines=[{"item_id": item_id, "qty_milli": 10000}],
                         business_day=day(3))
        assert sale["net_total"] == expected_net_total_paise

        # Throw-away test database: snapshot immutability is bypassed to construct
        # an interstate place of supply that the bill API has no exposed test input for.
        run(db_path, "DROP TRIGGER IF EXISTS bill_gst_no_update")
        run(db_path,
            "UPDATE bill_gst SET supply_type='inter', pos_state_code='27', "
            "recipient_state_code=NULL WHERE bill_id=?",
            (sale["id"],))

        result = preview_draft(client)
        assert result["ready_to_download"] is False
        assert result["payload"] is None
        blocker = next(b for b in result["blockers"]
                       if b["code"] == "pure_zero_above_b2cl_threshold")
        assert blocker["category"] == "not_yet_mapped"
        assert blocker["correction"]["type"] == "none"
        assert blocker["invoice_no"] == sale["invoice_no"]
        assert blocker["current_value"]["net_total_paise"] == expected_net_total_paise
