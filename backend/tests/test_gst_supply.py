"""Domestic IGST, sale-time GST snapshot, 0% classification, numbering and revision 0002 (GST Design Rev 3)."""
import sqlite3
import subprocess
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

from app.services import backup_restore as br, gst_supply, schema_upgrade  # noqa: E402
from app.services.ledger import now_ist  # noqa: E402
from test_c8_backup_restore import make_live, rows  # noqa: E402
from test_module6 import SEED, buy, env, q, sale  # noqa: E402,F401


def gstin(state, pan="AAPFU0939F"):
    first = f"{state}{pan}1Z"
    return first + gst_supply.gstin_check_digit(first)


SHOP = gstin("18", "AAAAA1111A")
MH, AS = gstin("27"), gstin("18")
TEA, DAL, TEA_PRICE = 3, 1, 22000          # tea: 5% inclusive; dal: 0%


def run(db, script, params=()):
    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute(script, params)
        con.commit()
    finally:
        con.close()


@pytest.fixture()
def shop(env):
    client, db = env
    for key, value in (("shop_gstin", SHOP), ("shop_gst_state_code", "18"), ("shop_name", "Test Shop"), ("shop_address", "AT Road, Jorhat")):
        run(db, "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    for cid, code, name, address, number in ((10, "B-MH", "Mumbai Traders", "Fort, Mumbai", MH),
                                             (11, "B-AS", "Jorhat Stores", "AT Road, Jorhat", AS),
                                             (12, "U-1", "Meera", "Old address", None)):
        run(db, "INSERT INTO customers(id, code, name, address, gstin) VALUES (?,?,?,?,?)", (cid, code, name, address, number))
    buy(client, TEA, 100000, 18900, "T1")
    return client, db


def cut_over(db):
    run(db, "INSERT INTO settings(key, value) VALUES ('gst_cutover_at', '2000-01-01 00:00:00')")


def bill(client, *, customer=None, supply=None, lines=None, key=None, expect=201):
    lines = lines or [{"item_id": TEA, "qty_milli": 1000}]
    body = {"cashier_id": 2, "customer_id": customer, "lines": lines}
    if supply is not None:
        body["supply"] = supply
    preview = client.post("/api/bills/preview", json={k: v for k, v in body.items() if k != "cashier_id"})
    body["payments"] = [{"mode": "cash", "amount": preview.json().get("net_total", 1)}]
    response = client.post("/api/bills", json=body, headers={"Idempotency-Key": key or f"gst-{uuid4()}"})
    assert response.status_code == expect, response.text
    return response.json()


def delivery(state="27", address="Fort, Mumbai", **extra):
    return {"route": "delivery", "delivery_address": address, "delivery_state_code": state, **extra}


def journal(db, source_type, ref):
    return {code: (dr, cr) for code, dr, cr in q(
        db, "SELECT a.code, SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
            "JOIN accounts a ON a.id=l.account_id WHERE e.source_type=? AND e.source_ref=? GROUP BY a.code", (source_type, str(ref)))}


def count(db):
    return q(db, "SELECT COUNT(*) FROM bills")[0][0]


# ---------- place of supply and refusals ----------
def test_gst_cutover_cash_bill_stays_exact_paise_when_legacy_rounding_is_enabled(shop):
    client, db = shop
    cut_over(db)
    run(db, "UPDATE items SET sell_price=15456 WHERE id=?", (TEA,))
    run(db, "UPDATE settings SET value='Yes' WHERE key='round_bills_to_rupee'")
    run(db, "UPDATE settings SET value='Yes' WHERE key='round_noncash_too'")
    lines = [{"item_id": TEA, "qty_milli": 1000}]

    preview = client.post("/api/bills/preview", json={"lines": lines})
    assert preview.status_code == 200, preview.text
    assert preview.json()["round_off"] == 0
    assert preview.json()["net_total"] == sum(line["line_total"] for line in preview.json()["lines"]) == 15456

    saved = bill(client, lines=lines, key="gst-exact-paise-cash")

    assert saved["round_off"] == 0
    assert saved["net_total"] == sum(line["line_total"] for line in saved["lines"]) == 15456
    assert "4900" not in journal(db, "sale", saved["id"])

    upi = client.post(
        "/api/bills",
        json={"cashier_id": 2, "lines": lines, "payments": [{"mode": "upi", "amount": 15456}]},
        headers={"Idempotency-Key": "gst-exact-paise-upi"},
    )
    assert upi.status_code == 201, upi.text
    assert upi.json()["round_off"] == 0 and upi.json()["net_total"] == 15456
    assert "4900" not in journal(db, "sale", upi.json()["id"])


def test_before_cutover_nothing_changes_and_supply_fields_are_refused(shop):
    client, db = shop
    saved = bill(client)
    assert saved["invoice_no"].startswith("INV-") or "/" not in saved["invoice_no"]
    assert "gst" not in saved and q(db, "SELECT COUNT(*) FROM bill_gst") == [(0,)]
    body = {"cashier_id": 2, "supply": delivery(recipient_name="A"), "lines": [{"item_id": TEA, "qty_milli": 1000}],
            "payments": [{"mode": "cash", "amount": TEA_PRICE}]}
    assert client.post("/api/bills", json=body, headers={"Idempotency-Key": "gst-legacy-supply"}).status_code == 409


@pytest.mark.parametrize("customer, supply, supply_type, pos", [
    (None, None, "intra", "18"),
    (11, None, "intra", "18"),
    (11, delivery("18", "AT Road"), "intra", "18"),
    (10, delivery("27"), "inter", "27"),
    (None, delivery("27", recipient_name="Asha"), "inter", "27"),
    (12, delivery("18", "Jorhat"), "intra", "18"),
    (None, {"recipient_state_code": "27", "recipient_address": "Pune", "recipient_name": "Asha"}, "inter", "27"),
    (None, delivery("18", "Jorhat", recipient_name="A", recipient_address="Pune", recipient_state_code="27"), "intra", "18"),
])
def test_place_of_supply_and_balanced_tax_heads(shop, customer, supply, supply_type, pos):
    client, db = shop
    cut_over(db)
    saved = bill(client, customer=customer, supply=supply)
    assert (saved["gst"]["supply_type"], saved["gst"]["pos_state_code"]) == (supply_type, pos)
    assert saved["net_total"] == TEA_PRICE
    accounts = journal(db, "sale", saved["id"])
    if supply_type == "inter":
        assert (saved["taxable"], saved["cgst"], saved["sgst"], saved["igst"]) == (20952, 0, 0, 1048)
        assert accounts["2102"] == (0, 1048) and "2100" not in accounts and "2101" not in accounts
    else:
        assert (saved["taxable"], saved["cgst"], saved["sgst"], saved["igst"]) == (20952, 524, 524, 0)
        assert "2102" not in accounts
    assert sum(d for d, _ in accounts.values()) == sum(c for _, c in accounts.values())


@pytest.mark.parametrize("customer, supply, words", [
    (10, None, "another state"),
    (10, delivery("18", "Jorhat"), "delivery state is Assam"),
    (11, delivery("27"), "delivery state is Maharashtra"),
    (None, {"route": "delivery", "recipient_name": "A"}, "delivery address and state"),
    (None, delivery("27"), "name"),
    (None, delivery("97", recipient_name="A"), "valid delivery state"),
    (None, {"recipient_address": "Pune"}, "state of the billing address"),
    (10, delivery("27", recipient_name="Someone else"), "customer record"),
])
def test_refused_sales_write_nothing(shop, customer, supply, words):
    client, db = shop
    cut_over(db)
    before = count(db), q(db, "SELECT COUNT(*) FROM journal_entries"), q(db, "SELECT COUNT(*) FROM idempotency_keys")
    refused = bill(client, customer=customer, supply=supply, expect=400)
    assert words in refused["detail"]
    assert before == (count(db), q(db, "SELECT COUNT(*) FROM journal_entries"), q(db, "SELECT COUNT(*) FROM idempotency_keys"))


@pytest.mark.parametrize("extra", ["supply_category", "reverse_charge", "bill_to_state_code", "tax_type", "igst"])
def test_special_supplies_and_tax_heads_cannot_be_sent(shop, extra):
    client, db = shop
    cut_over(db)
    body = {"cashier_id": 2, "lines": [{"item_id": TEA, "qty_milli": 1000}], "payments": [{"mode": "cash", "amount": TEA_PRICE}],
            "supply": {extra: "x"}}
    assert client.post("/api/bills", json=body, headers={"Idempotency-Key": f"gst-{extra}-1"}).status_code == 422
    assert count(db) == 0


def test_an_invalid_buyer_or_shop_gstin_refuses(shop):
    client, db = shop
    cut_over(db)
    run(db, "UPDATE customers SET gstin = ? WHERE id = 10", (MH[:-1] + ("0" if MH[-1] != "0" else "1"),))
    assert "not valid" in bill(client, customer=10, supply=delivery(), expect=400)["detail"]
    run(db, "UPDATE settings SET value = '27AAAAA1111A1Z5' WHERE key = 'shop_gstin'")
    bill(client, expect=409)
    assert count(db) == 0


def test_fifty_thousand_needs_full_details_for_an_unregistered_buyer(shop):
    client, db = shop
    cut_over(db)
    lines = [{"item_id": TEA, "qty_milli": 100000, "unit_price": 100000}]
    assert "50,000" in bill(client, lines=lines, supply={"recipient_name": "A"}, expect=400)["detail"]
    saved = bill(client, lines=lines, supply={"recipient_name": "A", "recipient_address": "Jorhat", "recipient_state_code": "18",
                                              "delivery_address": "Jorhat", "delivery_state_code": "18"})
    assert saved["gst"]["delivery_address"] == "Jorhat"


def test_saving_the_delivery_address_is_explicit_and_the_snapshot_never_moves(shop):
    client, db = shop
    cut_over(db)
    first = bill(client, customer=12, supply=delivery("27", "Pune one"))
    assert q(db, "SELECT delivery_address FROM customers WHERE id=12") == [(None,)]
    bill(client, customer=12, supply=delivery("27", "Pune two", save_delivery_to_customer=True))
    assert q(db, "SELECT address, delivery_address, delivery_state_code FROM customers WHERE id=12") == [("Old address", "Pune two", "27")]
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='customer_delivery_address_saved'") == [(1,)]
    run(db, "UPDATE customers SET name='Renamed', address='New' WHERE id=12")
    again = client.get(f"/api/bills/{first['id']}").json()
    assert (again["gst"]["recipient_name"], again["gst"]["delivery_address"]) == ("Meera", "Pune one")
    for script in ("UPDATE bill_gst SET pos_state_code='18' WHERE bill_id=?", "DELETE FROM bill_gst WHERE bill_id=?",
                   "INSERT OR REPLACE INTO bill_gst SELECT * FROM bill_gst WHERE bill_id=?"):
        with pytest.raises(sqlite3.IntegrityError):
            run(db, script, (first["id"],))


def test_retry_returns_the_same_bill_and_a_changed_delivery_state_is_refused(shop):
    client, db = shop
    cut_over(db)
    body = {"cashier_id": 2, "supply": delivery(recipient_name="A"), "lines": [{"item_id": TEA, "qty_milli": 1000}],
            "payments": [{"mode": "cash", "amount": TEA_PRICE}]}
    headers = {"Idempotency-Key": "gst-retry-0001"}
    first = client.post("/api/bills", json=body, headers=headers).json()
    assert client.post("/api/bills", json=body, headers=headers).json() == first
    body["supply"] = delivery("18", recipient_name="A")
    assert client.post("/api/bills", json=body, headers=headers).status_code == 409
    assert count(db) == 1


# ---------- numbering ----------
def test_new_series_stay_within_sixteen_characters_and_a_refused_sale_takes_no_number(shop):
    client, db = shop
    cut_over(db)
    fy = gst_supply.financial_year(now_ist()[:10])
    assert bill(client)["invoice_no"] == f"V4/{fy}/000001"
    bill(client, customer=10, expect=400)
    second = bill(client)
    assert second["invoice_no"] == f"V4/{fy}/000002" and len(second["invoice_no"]) <= 16
    assert (gst_supply.financial_year("2027-03-31"), gst_supply.financial_year("2027-04-01")) == ("26-27", "27-28")


def test_the_cutover_is_written_once(shop):
    client, db = shop
    cut_over(db)
    for script in ("UPDATE settings SET value='2030-01-01 00:00:00' WHERE key='gst_cutover_at'",
                   "DELETE FROM settings WHERE key='gst_cutover_at'",
                   "INSERT OR REPLACE INTO settings(key,value) VALUES ('gst_cutover_at','2030-01-01 00:00:00')"):
        with pytest.raises(sqlite3.IntegrityError):
            run(db, script)


def test_after_cutover_the_database_refuses_a_bill_without_a_snapshot(shop):
    client, db = shop
    cut_over(db)
    run(db, "INSERT INTO bills(invoice_no, cashier_id, bill_at, tax_mode, status, taxable, net_total) VALUES ('X-1', 2, ?, 'inclusive', 'open', 0, 0)", (now_ist(),))
    with pytest.raises(sqlite3.IntegrityError, match="GST snapshot"):
        run(db, "UPDATE bills SET status='posted' WHERE invoice_no='X-1'")


# ---------- 0% classes ----------
def lines_of(*ids):
    return [{"item_id": i, "qty_milli": 1000} for i in ids]


def test_unresolved_sells_but_blocks_readiness_in_any_basket(shop):
    client, db = shop
    buy(client, DAL, 10000, 10000, "D1")
    cut_over(db)
    mixed = bill(client, lines=lines_of(TEA, DAL), supply={"recipient_name": "A"})
    assert [l["tax_class"] for l in mixed["lines"]] == ["taxable", None]
    b2b = bill(client, customer=11, lines=lines_of(TEA, DAL))           # Rev 3 D9: one Tax Invoice, no switch-off
    html = client.get(f"/api/bills/{b2b['id']}/print?format=invoice_a5").text
    assert "TAX INVOICE" in html and "unresolved" not in html.lower()
    month = now_ist()[:7]
    report = client.get(f"/api/reports/gst-workings?period_type=month&period_key={month}").json()
    assert report["data_gaps"]["unresolved_zero_rate_documents"] == 2
    assert report["filing_readiness"] == "not_ready_to_file"
    run(db, "UPDATE items SET tax_class='exempt' WHERE id=?", (DAL,))
    classified = bill(client, customer=11, lines=lines_of(TEA, DAL))
    assert [l["tax_class"] for l in classified["lines"]] == ["taxable", "exempt"]
    report = client.get(f"/api/reports/gst-workings?period_type=month&period_key={month}").json()
    assert report["data_gaps"]["unresolved_zero_rate_documents"] == 2      # saved bills are not rewritten
    assert {row["tax_class"] for row in report["tax_class_summary"]} == {"taxable", "exempt", "unresolved"}
    assert report["filing_readiness"] == "not_ready_to_file"
    assert report["report_status"] == "operational_not_filing"
    assert report["outward"]["b2b"]


def test_item_class_is_for_zero_rate_items_only(shop):
    client, db = shop
    assert q(db, "SELECT COUNT(*) FROM items WHERE gst_rate_bp > 0 AND tax_class IS NOT NULL AND tax_class <> 'taxable'") == [(0,)]
    assert client.put(f"/api/items/{TEA}", json={"tax_class": "exempt"}).status_code == 422
    assert client.put(f"/api/items/{DAL}", json={"tax_class": "taxable"}).status_code == 422
    assert client.put(f"/api/items/{TEA}", json={"gst_rate_bp": 500}).json()["tax_class"] == "taxable"
    assert client.put(f"/api/items/{DAL}", json={"tax_class": "nil_rated"}).json()["tax_class"] == "nil_rated"
    assert client.put(f"/api/items/{DAL}", json={"gst_rate_bp": 500}).json()["tax_class"] == "taxable"
    assert client.put(f"/api/items/{DAL}", json={"gst_rate_bp": 0}).json()["tax_class"] is None


# ---------- returns, voids, documents ----------
def test_inter_state_returns_and_void_reverse_igst_exactly_and_use_the_credit_note_series(shop):
    client, db = shop
    cut_over(db)
    saved = bill(client, customer=10, supply=delivery(), lines=[{"item_id": TEA, "qty_milli": 3000}])
    line = saved["lines"][0]["id"]
    body = {"bill_id": saved["id"], "cashier_id": 2, "approved_by": 4, "refund_mode": "cash", "reason": "Damaged",
            "lines": [{"bill_line_id": line, "qty_milli": 1000}]}
    first = client.post("/api/returns", json=body, headers={"Idempotency-Key": "gst-return-0001"})
    assert first.status_code == 201, first.text
    first = first.json()
    assert first["return_no"].startswith("V4C/") and first["cgst"] == first["sgst"] == 0 and first["igst"] > 0
    assert journal(db, "sales_return", first["id"])["2102"] == (first["igst"], 0)
    note = client.get(f"/api/returns/{first['id']}/credit-note").text
    for words in ("CREDIT NOTE", "Test Shop", SHOP, MH, "Maharashtra - 27", saved["invoice_no"], "Authorised Signatory"):
        assert words in note
    assert "not a GST tax document" not in note
    void = client.post(f"/api/bills/{saved['id']}/void", json={"cashier_id": 2, "approved_by": 4, "refund_mode": "cash",
                                                              "reason": "Cancelled"}, headers={"Idempotency-Key": "gst-void-00001"})
    assert void.status_code == 201, void.text
    totals = q(db, "SELECT SUM(taxable), SUM(cgst), SUM(sgst), SUM(igst) FROM sales_returns WHERE bill_id=?", (saved["id"],))
    assert totals == [(saved["taxable"], 0, 0, saved["igst"])]
    assert q(db, "SELECT SUM(l.credit - l.debit) FROM journal_lines l JOIN accounts a ON a.id=l.account_id WHERE a.code='2102'") == [(0,)]


@pytest.mark.parametrize("layout", ["invoice_a5", "invoice_a5_portrait"])
def test_inter_state_tax_invoice_shows_igst_and_the_saved_parties(shop, layout):
    client, db = shop
    cut_over(db)
    saved = bill(client, customer=10, supply=delivery())
    run(db, "UPDATE customers SET name='Changed', address='Elsewhere' WHERE id=10")
    html = client.get(f"/api/bills/{saved['id']}/print?format={layout}").text
    for words in ("TAX INVOICE", '<th colspan="2">IGST</th>', "Maharashtra - 27", "Mumbai Traders", "Deliver to: Fort, Mumbai",
                  saved["invoice_no"], "10.48"):
        assert words in html
    assert "<th>CGST</th>" not in html and "Changed" not in html


def test_mixed_basket_title_for_an_unregistered_buyer(shop):
    client, db = shop
    buy(client, DAL, 10000, 10000, "D1")
    cut_over(db)
    run(db, "UPDATE items SET tax_class='exempt' WHERE id=?", (DAL,))
    saved = bill(client, lines=lines_of(TEA, DAL))
    html = client.get(f"/api/bills/{saved['id']}/print?format=invoice_a5").text
    assert "INVOICE-CUM-BILL OF SUPPLY" in html and "(Exempt)" in html


def test_gst_mode_endpoint(shop):
    client, db = shop
    before = client.get("/api/system/gst-mode").json()
    codes = {s["code"] for s in before["states"]}
    assert before["active"] is False and {"18", "27", "26", "37", "38"} <= codes and not codes & {"25", "28", "97", "99"}
    cut_over(db)
    assert client.get("/api/system/gst-mode").json()["active"] is True


def test_cutover_tool_requires_an_owner_and_a_valid_shop_gstin(shop):
    from app.db.engine import build_engine
    from app.services.db import Db
    import gst_cutover

    client, db = shop
    engine = build_engine(f"sqlite:///{db.as_posix()}")
    with engine.connect() as conn:
        with pytest.raises(SystemExit):
            gst_cutover.set_cutover(Db(conn), 2)
        at = gst_cutover.set_cutover(Db(conn), 1)
        with pytest.raises(SystemExit):
            gst_cutover.set_cutover(Db(conn), 1)
        assert gst_cutover.health(Db(conn))["cutover"] == at
    engine.dispose()
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='gst_cutover_set'") == [(1,)]


# ---------- revision 0002: migration and restore ----------
def old_db(path, extra=""):
    con = sqlite3.connect(path)
    con.executescript((ROOT / "schema_0001_frozen.sql").read_text(encoding="utf-8"))
    con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))")
    con.execute("INSERT INTO alembic_version VALUES ('0001_schema_baseline')")
    con.execute("INSERT INTO customers(code, name, gstin) VALUES ('C1', 'Kept', 'whatever')")
    if extra:
        con.executescript(extra)
    con.commit()
    con.close()
    return path


def objects(path):
    con = sqlite3.connect(path)
    try:
        return (con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall(),
                con.execute("SELECT version_num FROM alembic_version").fetchall(),
                con.execute("SELECT * FROM customers").fetchall())
    finally:
        con.close()


def alembic(path):
    return subprocess.run([sys.executable, "-m", "alembic", "-c", str(BACKEND / "alembic.ini"), "upgrade", "head"], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "DATABASE_URL": f"sqlite:///{path.as_posix()}"})


def test_each_frozen_schema_is_the_previous_one_followed_by_its_migration_sql():
    one = (ROOT / "schema_0001_frozen.sql").read_bytes()
    two = (ROOT / "schema_0002_frozen.sql").read_bytes()
    three = (ROOT / "schema_0003_frozen.sql").read_bytes()
    four = (ROOT / "schema_0004_frozen.sql").read_bytes()
    assert two == one + schema_upgrade.GST_SUPPLY_SQL.read_bytes()
    assert three == two + schema_upgrade.GST_FILING_SQL.read_bytes()
    assert four == three + schema_upgrade.GST_DRAFT_SQL.read_bytes()
    five = (ROOT / "schema_0005_frozen.sql").read_bytes()
    assert five == four + schema_upgrade.GST_DRAFT_BILL_SQL.read_bytes()
    six = (ROOT / "schema_0006_frozen.sql").read_bytes()
    assert six == five + schema_upgrade.SALES_RETURN_CREDIT_SQL.read_bytes()
    seven = (ROOT / "schema_0007_frozen.sql").read_bytes()
    assert seven == six + schema_upgrade.GST_SELLER_SNAPSHOT_SQL.read_bytes()


def test_upgrade_from_0001_keeps_data(tmp_path):
    path = old_db(tmp_path / "a.db")
    result = alembic(path)
    assert result.returncode == 0, result.stderr
    after = objects(path)
    assert after[1] == [("0007_gst_seller_snapshot_category",)] and after[2][0][2] == "Kept"


def test_a_failure_in_the_last_statement_rolls_the_whole_migration_back(tmp_path):
    # the last statement creates items_tax_class_update: a clashing trigger makes exactly that one fail
    path = old_db(tmp_path / "b.db", "CREATE TRIGGER items_tax_class_update AFTER DELETE ON suppliers BEGIN SELECT 1; END;")
    before = objects(path)
    result = alembic(path)
    assert result.returncode != 0 and "items_tax_class_update" in result.stderr
    assert objects(path) == before


def test_a_failure_in_0003_leaves_a_0001_database(tmp_path):
    path = old_db(tmp_path / "c.db", "CREATE VIEW gst_effective_line_class AS SELECT 1 AS x;")
    before = objects(path)
    result = alembic(path)
    assert result.returncode != 0 and "gst_effective_line_class" in result.stderr
    assert objects(path) == before


def test_backups_are_written_at_the_current_revision_only(tmp_path):
    live = make_live(tmp_path / "old", wal=False)
    live.db.unlink()
    old_db(live.db)
    dest = tmp_path / "backups"
    dest.mkdir()
    with pytest.raises(br.C8Error):
        br.create_backup(live.db, live.key, dest)


def old_archive(tmp_path):
    live = make_live(tmp_path / "old", wal=False)
    con = sqlite3.connect(live.db)
    pins = con.execute("SELECT id, name, role, pin_hash FROM users").fetchall()
    settings = con.execute("SELECT key, value FROM settings WHERE key LIKE 'auth:%'").fetchall()
    con.close()
    live.db.unlink()
    old_db(live.db)
    con = sqlite3.connect(live.db)
    con.executemany("INSERT INTO users(id, name, role, pin_hash) VALUES (?,?,?,?)", pins)
    con.executemany("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", settings)
    con.commit()
    con.close()
    dest = tmp_path / "backups"
    dest.mkdir()
    # written the way the previous version writes it: the new code only creates backups at the current revision
    snapshot = tmp_path / br.DB_MEMBER
    br._snapshot(live.db, snapshot)
    return br._write_archive(dest, "axomkart-backup", "backup", "ready", snapshot, live.key.read_bytes(), "0001_schema_baseline")


def test_an_older_archive_restores_upgraded(tmp_path):
    archive = old_archive(tmp_path)
    result = br.verify_archive(archive)
    assert result.restorable and result.alembic_revision == "0001_schema_baseline"
    folder = br.restore_to_folder(archive, tmp_path / "restored").folder
    assert rows(folder / br.DB_MEMBER, "SELECT version_num FROM alembic_version") == [("0007_gst_seller_snapshot_category",)]
    assert rows(folder / br.DB_MEMBER, "SELECT name, delivery_address FROM customers") == [("Kept", None)]


def test_a_failed_restore_upgrade_restores_nothing(tmp_path, monkeypatch):
    archive = old_archive(tmp_path)
    broken = tmp_path / "broken.sql"
    broken.write_text(schema_upgrade.GST_FILING_SQL.read_text(encoding="utf-8") + "\nCREATE TABLE bill_gst(x);\n", encoding="utf-8")
    monkeypatch.setattr(schema_upgrade, "GST_FILING_SQL", broken)
    with pytest.raises(br.C8Error) as refused:
        br.restore_to_folder(archive, tmp_path / "restored")
    assert refused.value.code == "upgrade_failed"
    assert not (tmp_path / "restored" / br.DB_MEMBER).exists()


def archive_from_0006(tmp_path):
    db = tmp_path / "v6.db"
    con = sqlite3.connect(db)
    con.executescript((ROOT / "schema_0006_frozen.sql").read_text(encoding="utf-8"))
    con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))")
    con.execute("INSERT INTO alembic_version VALUES ('0006_sales_return_credit')")
    con.execute("INSERT INTO users(id, name, role) VALUES (1, 'Owner', 'owner'), (2, 'Cashier', 'cashier')")
    con.execute("INSERT INTO customers(code, name) VALUES ('C1', 'Kept')")
    con.execute("INSERT INTO bills(id, invoice_no, bill_at, cashier_id, tax_mode, taxable, net_total, status) "
                "VALUES (1, 'OLD-1', '2026-12-01 10:00:00', 2, 'inclusive', 0, 0, 'open')")
    con.execute("INSERT INTO bill_gst(bill_id, rules_version, supply_route, supply_type, pos_state_code, shop_state_code, "
                "shop_gstin, recipient_type) VALUES (1, 1, 'pickup', 'intra', '18', '18', ?, 'unregistered')", (SHOP,))
    con.commit()
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    snapshot = tmp_path / "v6-snapshot.db"
    br._snapshot(db, snapshot)
    dest = tmp_path / "v6-backups"
    dest.mkdir()
    return br._write_archive(dest, "axomkart-backup", "backup", "not_configured", snapshot, None, "0006_sales_return_credit")


def test_backup_from_0006_restores_upgraded_to_0007(tmp_path):
    archive = archive_from_0006(tmp_path)
    result = br.verify_archive(archive)
    assert result.restorable and result.alembic_revision == "0006_sales_return_credit"
    folder = br.restore_to_folder(archive, tmp_path / "restored-from-0006").folder
    restored = folder / br.DB_MEMBER
    assert rows(restored, "SELECT version_num FROM alembic_version") == [("0007_gst_seller_snapshot_category",)]
    assert rows(restored, "SELECT name FROM customers") == [("Kept",)]
    assert rows(restored, "SELECT shop_name, shop_trade_name, shop_address, supply_category FROM bill_gst WHERE bill_id=1") == [
        (None, None, None, None)]


def test_gstin_check_digit_matches_a_published_sample():
    assert gst_supply.valid_gstin("27AAPFU0939F1ZV") and not gst_supply.valid_gstin("27AAPFU0939F1ZA")


def test_a_failure_in_0007_rolls_the_whole_migration_back(tmp_path):
    # A pre-existing shop_address column makes the third 0007 statement fail after two columns were added.
    path = tmp_path / "e.db"
    con = sqlite3.connect(path)
    con.executescript((ROOT / "schema_0006_frozen.sql").read_text(encoding="utf-8"))
    con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))")
    con.execute("INSERT INTO alembic_version VALUES ('0006_sales_return_credit')")
    con.execute("INSERT INTO customers(code, name) VALUES ('C1', 'Kept')")
    con.execute("ALTER TABLE bill_gst ADD COLUMN shop_address TEXT")
    con.commit()
    con.close()
    before = objects(path)
    result = alembic(path)
    assert result.returncode != 0 and "shop_address" in result.stderr
    assert objects(path) == before
    con = sqlite3.connect(path)
    try:
        assert con.execute("SELECT version_num FROM alembic_version").fetchall() == [("0006_sales_return_credit",)]
        cols = {row[1] for row in con.execute("PRAGMA table_info(bill_gst)")}
        assert "shop_address" in cols
        assert not ({"shop_name", "shop_trade_name", "supply_category"} & cols)
    finally:
        con.close()


def test_a_failure_in_0003_alone_leaves_a_0002_database(tmp_path):
    path = old_db(tmp_path / "d.db")
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("BEGIN")
    schema_upgrade.apply_gst_supply(con)
    con.execute("UPDATE alembic_version SET version_num='0002_gst_supply'")
    con.execute("COMMIT")
    con.execute("CREATE VIEW gst_effective_line_class AS SELECT 1 AS x")
    con.close()
    before = objects(path)
    assert alembic(path).returncode != 0 and objects(path) == before


# ---------- Rev 3 section 3 and 5: boundaries and worked examples ----------
def test_state_name_alone_is_an_address_for_an_unregistered_buyer(shop):
    client, db = shop
    cut_over(db)
    saved = bill(client, supply={"recipient_state_code": "27"})
    assert (saved["gst"]["supply_type"], saved["gst"]["pos_state_code"]) == ("inter", "27")
    assert "Maharashtra - 27" in client.get(f"/api/bills/{saved['id']}/print?format=invoice_a5").text


@pytest.mark.parametrize("unit_price, status", [(5_249_998, 201), (5_250_000, 400)])
def test_the_fifty_thousand_boundary(shop, unit_price, status):
    client, db = shop          # 5% inclusive: 52,49,998 paise -> taxable 49,999.98 ; 52,50,000 -> taxable 50,000.00
    cut_over(db)
    bill(client, lines=[{"item_id": TEA, "qty_milli": 1000, "unit_price": unit_price}], expect=status)


def test_rule46_value_and_app_capture_value_are_separate_and_exclude_confirmed_zero_classes():
    lines = [
        {"gst_rate_bp": 500, "taxable": 3_000_000, "item": {"tax_class": "taxable"}},
        {"gst_rate_bp": 0, "taxable": 2_000_000, "item": {"tax_class": None}},
        {"gst_rate_bp": 0, "taxable": 8_000_000, "item": {"tax_class": "nil_rated"}},
        {"gst_rate_bp": 0, "taxable": 7_000_000, "item": {"tax_class": "exempt"}},
        {"gst_rate_bp": 0, "taxable": 6_000_000, "item": {"tax_class": "non_gst"}},
    ]
    values = gst_supply.buyer_details_thresholds(lines)
    assert values == {"rule46_taxable_paise": 3_000_000, "unresolved_zero_paise": 2_000_000,
                      "app_capture_paise": 5_000_000}


def test_capture_threshold_uses_positive_rate_value_after_line_discount(shop):
    client, db = shop
    cut_over(db)
    # Gross Rs 52,500 at 5% is Rs 50,000 taxable before discount; a 1% line discount takes it below.
    saved = bill(client, supply={"recipient_state_code": "18"}, lines=[
        {"item_id": TEA, "qty_milli": 1000, "unit_price": 5_250_000, "discount_bp": 100},
    ])
    assert saved["taxable"] < 5_000_000


@pytest.mark.parametrize("zero_class", ["nil_rated", "exempt", "non_gst"])
def test_confirmed_zero_classes_do_not_trigger_details_threshold(shop, zero_class):
    client, db = shop
    buy(client, DAL, 10000, 10000, "D1")
    cut_over(db)
    run(db, "UPDATE items SET tax_class=? WHERE id=?", (zero_class, DAL))
    # Positive-rate taxable value is just under Rs 50,000. Even a high-value confirmed 0% line is excluded.
    saved = bill(client, supply={"recipient_state_code": "18"}, lines=[
        {"item_id": TEA, "qty_milli": 1000, "unit_price": 5_249_998},
        {"item_id": DAL, "qty_milli": 1000, "unit_price": 1_000_000},
    ])
    assert saved["gst"]["recipient_type"] == "unregistered"


def test_unresolved_zero_value_is_added_to_capture_threshold_at_exact_boundary(shop):
    client, db = shop
    buy(client, DAL, 10000, 10000, "D1")
    cut_over(db)
    # Taxable value = Rs 49,999.98; unresolved 0% value = Rs 0.02; app capture reaches Rs 50,000.
    rejected = bill(client, supply={"recipient_state_code": "18"}, lines=[
        {"item_id": TEA, "qty_milli": 1000, "unit_price": 5_249_998},
        {"item_id": DAL, "qty_milli": 1000, "unit_price": 2},
    ], expect=400)
    assert "delivery address" in rejected["detail"]


@pytest.mark.parametrize("taxable_price", [22_000, 5_250_000])
@pytest.mark.parametrize("zero_class", ["nil_rated", "exempt"])
def test_rule46a_mixed_document_form_is_independent_of_bill_value(shop, taxable_price, zero_class):
    client, db = shop
    buy(client, DAL, 10000, 10000, "D1")
    cut_over(db)
    run(db, "UPDATE items SET tax_class=? WHERE id=?", (zero_class, DAL))
    supply = {"recipient_name": "Buyer", "recipient_address": "Billing address", "recipient_state_code": "18"}
    if taxable_price >= 5_000_000:
        supply.update({"route": "delivery", "delivery_address": "Delivery address", "delivery_state_code": "18"})
    saved = bill(client, supply=supply, lines=[
        {"item_id": TEA, "qty_milli": 1000, "unit_price": taxable_price},
        {"item_id": DAL, "qty_milli": 1000, "unit_price": 1},
    ])
    html = client.get(f"/api/bills/{saved['id']}/print?format=invoice_a5").text
    assert "INVOICE-CUM-BILL OF SUPPLY" in html


@pytest.mark.parametrize("zero_class", ["nil_rated", "exempt"])
def test_unregistered_pure_taxable_and_pure_exempt_document_forms(shop, zero_class):
    client, db = shop
    buy(client, DAL, 10000, 10000, "D1")
    cut_over(db)
    taxable = bill(client)
    assert "TAX INVOICE" in client.get(f"/api/bills/{taxable['id']}/print?format=invoice_a5").text
    run(db, "UPDATE items SET tax_class=? WHERE id=?", (zero_class, DAL))
    exempt = bill(client, lines=lines_of(DAL))
    assert "BILL OF SUPPLY" in client.get(f"/api/bills/{exempt['id']}/print?format=invoice_a5").text


def test_rev3_worked_examples():
    from app.services.sales_math import sale_line_amounts as amounts
    one = lambda price, rate, mode, inter: amounts(1000, price, 0, rate, mode, inter)
    assert (one(9999, 1800, "inclusive", True)["taxable"], one(9999, 1800, "inclusive", True)["igst"]) == (8474, 1525)
    assert one(9999, 1800, "inclusive", False)["taxable"] == 8473
    assert (one(105, 500, "exclusive", True)["line_total"], one(105, 500, "exclusive", False)["line_total"]) == (110, 111)
    a, b = one(40946, 1800, "inclusive", True), one(9554, 500, "inclusive", True)
    assert (a["taxable"], a["igst"], b["taxable"], b["igst"]) == (34700, 6246, 9099, 455)


def test_numbering_restarts_each_financial_year_and_two_sales_cannot_share_a_number(shop):
    from concurrent.futures import ThreadPoolExecutor
    from app.db.engine import build_engine
    from app.services.db import Db
    from app.services.ledger import atomic

    client, db = shop
    engine = build_engine(f"sqlite:///{db.as_posix()}")

    def take(series, day):
        with engine.connect() as conn:
            handle = Db(conn)
            with atomic(handle, immediate=True):
                return gst_supply.next_number(handle, series, day)

    assert take("credit_note", "2027-03-31") == "V4C/26-27/000001"
    assert take("credit_note", "2027-04-01") == "V4C/27-28/000001"
    with ThreadPoolExecutor(4) as pool:
        numbers = list(pool.map(lambda _: take("sale_invoice", "2026-12-14"), range(12)))
    engine.dispose()
    assert sorted(numbers) == [f"V4/26-27/{n:06d}" for n in range(1, 13)]


def test_late_credit_note_warning():
    warn = gst_supply.late_credit_note_warning
    assert warn("2026-12-14", "2027-11-30") is None and "30 November 2027" in warn("2026-12-14", "2027-12-01")
    assert warn("2027-03-31", "2027-12-01") and warn("2027-04-01", "2027-12-01") is None


# ---------- Rev 3 section 9: classifying sold lines, filed periods ----------
def sold_unresolved(shop):
    client, db = shop
    buy(client, DAL, 10000, 10000, "D1")
    cut_over(db)
    saved = bill(client, lines=lines_of(DAL))
    return client, db, saved, saved["lines"][0]["id"]


def reclass(client, line, **extra):
    return client.post("/api/gst/reclassifications",
                       json={"bill_line_ids": [line], "new_class": "exempt", "reason": "Unbranded pulses", **extra})


def test_classification_previews_then_appends_and_reports_read_it(shop):
    client, db, saved, line = sold_unresolved(shop)
    assert [row["bill_line_id"] for row in client.get("/api/gst/classification-pending").json()] == [line]
    month = now_ist()[:7]
    url = f"/api/reports/gst-workings?period_type=month&period_key={month}"
    assert client.get(url).json()["classification_pending"][0]["bill_line_id"] == line
    preview = reclass(client, line).json()
    assert preview["saved"] is False and q(db, "SELECT COUNT(*) FROM gst_line_reclass") == [(0,)]
    saved_result = reclass(client, line, confirm=True).json()
    assert saved_result["saved"] is True
    assert client.get("/api/gst/classification-pending").json() == []
    report = client.get(url).json()
    assert report["data_gaps"]["unresolved_zero_rate_lines"] == 0 and "classification_pending" not in report
    assert report["filing_readiness"] == "not_ready_to_file"
    assert report["report_status"] == "operational_not_filing"
    assert "unresolved_zero_rate_lines" not in report["readiness_reasons"]
    assert q(db, "SELECT tax_class FROM bill_lines WHERE id=?", (line,)) == [(None,)]          # the sale is never edited
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='gst_lines_classified'") == [(1,)]
    audit = q(db, "SELECT old_class, new_class, user_id, at FROM gst_line_reclass WHERE bill_line_id=?", (line,))[0]
    assert audit[:3] == (None, "exempt", 1)
    assert audit[3]
    assert reclass(client, line, confirm=True).status_code == 409
    for script in ("UPDATE gst_line_reclass SET new_class='non_gst'", "DELETE FROM gst_line_reclass",
                   "INSERT OR REPLACE INTO gst_line_reclass SELECT * FROM gst_line_reclass"):
        with pytest.raises(sqlite3.IntegrityError):
            run(db, script)


def test_filed_period_supersedes_only_a_live_record_for_the_same_return_and_period(tmp_path):
    db = tmp_path / "filed-periods.db"
    con = sqlite3.connect(db)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.close()
    run(db, "INSERT INTO users(id, name, role) VALUES (1, 'Owner', 'owner')")
    run(db, "INSERT INTO settings(key, value) VALUES ('period_locked_through', '2027-12-31') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
    filed = ("INSERT INTO gst_filed_periods(id, return_type, period_start, period_end, filed_on, totals_json, "
             "unresolved_at_filing, recorded_by, recorded_at, supersedes_id) "
             "VALUES (?, ?, ?, ?, ?, '{}', 0, 1, '2026-12-16 10:00:00', ?)")
    run(db, filed, (1, "GSTR-1", "2026-11-01", "2026-11-30", "2026-11-30", None))
    for params in (
        (2, "GSTR-3B", "2026-11-01", "2026-11-30", "2026-11-30", 1),       # wrong return type
        (3, "GSTR-1", "2026-11-02", "2026-11-30", "2026-11-30", 1),        # wrong period start
        (4, "GSTR-1", "2026-11-01", "2026-11-29", "2026-11-30", 1),        # wrong period end
        (5, "GSTR-1", "2026-11-01", "2026-11-30", "2026-11-30", 999),      # no such record
    ):
        with pytest.raises(sqlite3.IntegrityError, match="live record for the same return type and period"):
            run(db, filed, params)
    run(db, filed, (10, "GSTR-1", "2026-11-01", "2026-11-30", "2026-11-30", 1))
    with pytest.raises(sqlite3.IntegrityError):
        run(db, filed, (11, "GSTR-1", "2026-11-01", "2026-11-30", "2026-11-30", 1))   # already superseded


def test_classification_refuses_taxable_lines_taxable_class_and_filed_periods(shop):
    client, db, saved, line = sold_unresolved(shop)
    taxed = bill(client)["lines"][0]["id"]
    assert reclass(client, taxed, confirm=True).status_code == 400
    assert reclass(client, line, new_class="taxable", confirm=True).status_code == 422
    day = now_ist()[:10]
    filed = ("INSERT INTO gst_filed_periods(return_type, period_start, period_end, filed_on, totals_json, "
             "unresolved_at_filing, recorded_by, recorded_at) VALUES ('GSTR-1', ?, ?, ?, '{}', 1, 1, ?)")
    with pytest.raises(sqlite3.IntegrityError, match="Lock the period"):
        run(db, filed, (day, day, day, now_ist()))
    run(db, "INSERT INTO settings(key, value) VALUES ('period_locked_through', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (day,))
    run(db, filed, (day, day, day, now_ist()))
    with pytest.raises(sqlite3.IntegrityError, match="already recorded"):
        run(db, filed, (day, day, day, now_ist()))
    refused = reclass(client, line, confirm=True)
    assert refused.status_code == 409 and "already filed" in refused.json()["detail"]
    assert q(db, "SELECT COUNT(*) FROM gst_line_reclass") == [(0,)]


@pytest.mark.parametrize("role", ["cashier", "viewer"])
def test_only_owner_or_manager_classifies(shop, role):
    from app.services import gst_reclass
    from app.services.errors import ServiceError
    with pytest.raises(ServiceError) as refused:
        gst_reclass.classify(None, user_id=2, role=role, bill_line_ids=[1], new_class="exempt", reason="x", confirm=True)
    assert refused.value.status_code == 403


# ---------- revision 0007: seller snapshot and supply category ----------
def test_new_gst_bill_saves_seller_snapshot_and_supply_category(shop):
    client, db = shop
    cut_over(db)
    run(db, "INSERT INTO settings(key, value) VALUES ('shop_trade_name', 'Test Trade') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value")
    saved = bill(client)
    gst = saved["gst"]
    assert (gst["shop_name"], gst["shop_trade_name"], gst["shop_address"], gst["supply_category"]) == (
        "Test Shop", "Test Trade", "AT Road, Jorhat", "regular_domestic")
    for key, value in (("shop_name", "Renamed Shop"), ("shop_trade_name", "Renamed Trade"),
                       ("shop_address", "New Address")):
        run(db, "UPDATE settings SET value=? WHERE key=?", (value, key))
    html = client.get(f"/api/bills/{saved['id']}/print?format=invoice_a5").text
    assert "Test Shop" in html and "Test Trade" in html and "AT Road, Jorhat" in html
    assert "Renamed Shop" not in html and "Renamed Trade" not in html and "New Address" not in html
    again = client.get(f"/api/bills/{saved['id']}").json()
    assert (again["gst"]["shop_name"], again["gst"]["shop_trade_name"], again["gst"]["shop_address"]) == (
        "Test Shop", "Test Trade", "AT Road, Jorhat")
    for script in ("UPDATE bill_gst SET shop_name='X' WHERE bill_id=?",
                   "UPDATE bill_gst SET shop_trade_name='X' WHERE bill_id=?",
                   "UPDATE bill_gst SET shop_address='X' WHERE bill_id=?",
                   "UPDATE bill_gst SET supply_category='regular_domestic' WHERE bill_id=?"):
        with pytest.raises(sqlite3.IntegrityError):
            run(db, script, (saved["id"],))


def test_trade_name_is_optional_and_saved_as_null_when_absent(shop):
    client, db = shop
    cut_over(db)
    saved = bill(client)
    assert saved["gst"]["shop_trade_name"] is None
    html = client.get(f"/api/bills/{saved['id']}/print?format=invoice_a5").text
    assert "Test Shop" in html and "shop_trade_name" not in html
    run(db, "INSERT INTO settings(key, value) VALUES ('shop_trade_name', '   ') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value")
    second = bill(client)
    assert second["gst"]["shop_trade_name"] is None


@pytest.mark.parametrize("key, word", [("shop_name", "legal shop name"), ("shop_address", "shop address")])
def test_new_gst_bill_requires_legal_shop_name_and_address(shop, key, word):
    client, db = shop
    cut_over(db)
    run(db, "UPDATE settings SET value='   ' WHERE key=?", (key,))
    before = count(db)
    refused = bill(client, expect=409)
    assert word in refused["detail"]
    assert count(db) == before and q(db, "SELECT COUNT(*) FROM bill_gst") == [(0,)]


def test_supply_category_is_validated_by_the_service(shop):
    client, db = shop
    cut_over(db)
    from app.db.engine import build_engine
    from app.services.db import Db
    from app.services.errors import ServiceError
    engine = build_engine(f"sqlite:///{db.as_posix()}")
    try:
        with engine.connect() as conn:
            handle = Db(conn)
            for category in ("sez", "export", "deemed_export", "reverse_charge", "ecommerce"):
                with pytest.raises(ServiceError) as refused:
                    gst_supply.resolve(handle, {"supply_category": category}, None)
                assert refused.value.status_code == 400 and "regular domestic" in refused.value.detail
            assert gst_supply.resolve(handle, {}, None)["supply_category"] == "regular_domestic"
            assert gst_supply.resolve(handle, {"supply_category": gst_supply.SUPPLY_CATEGORY_REGULAR_DOMESTIC}, None)["supply_category"] == "regular_domestic"
    finally:
        engine.dispose()
    assert count(db) == 0


def test_supply_category_database_check_allows_only_regular_domestic_or_null(shop):
    _client, db = shop
    run(db, "INSERT INTO bills(invoice_no, cashier_id, bill_at, tax_mode, status, taxable, net_total) "
            "VALUES ('X-SEZ', 2, ?, 'inclusive', 'open', 0, 0)", (now_ist(),))
    bill_id = q(db, "SELECT id FROM bills WHERE invoice_no='X-SEZ'")[0][0]
    insert = ("INSERT INTO bill_gst(bill_id, rules_version, supply_route, supply_type, pos_state_code, shop_state_code, "
              "shop_gstin, shop_name, shop_address, supply_category, recipient_type) "
              "VALUES (?, 1, 'pickup', 'intra', '18', '18', ?, 'Test Shop', 'AT Road, Jorhat', ?, 'unregistered')")
    with pytest.raises(sqlite3.IntegrityError):
        run(db, insert, (bill_id, SHOP, "sez"))
    run(db, insert, (bill_id, SHOP, None))          # legacy rows stay NULL; no silent backfill
    assert q(db, "SELECT supply_category FROM bill_gst WHERE bill_id=?", (bill_id,)) == [(None,)]
    with pytest.raises(sqlite3.IntegrityError):
        run(db, "UPDATE bill_gst SET supply_category='regular_domestic' WHERE bill_id=?", (bill_id,))


def legacy_snapshot_bill(db, *, invoice_no="V4/26-27/000900", shop_name=None, shop_address="AT Road, Jorhat",
                         supply_category="regular_domestic"):
    run(db, "INSERT INTO bills(invoice_no, bill_at, cashier_id, tax_mode, taxable, cgst, sgst, igst, round_off, net_total, status) "
            "VALUES (?, ?, 2, 'inclusive', 20952, 524, 524, 0, 0, 22000, 'open')", (invoice_no, now_ist()))
    bill_id = q(db, "SELECT id FROM bills WHERE invoice_no=?", (invoice_no,))[0][0]
    run(db, "INSERT INTO bill_gst(bill_id, rules_version, supply_route, supply_type, pos_state_code, shop_state_code, "
            "shop_gstin, shop_name, shop_address, supply_category, recipient_type) "
            "VALUES (?, 1, 'pickup', 'intra', '18', '18', ?, ?, ?, ?, 'unregistered')",
        (bill_id, SHOP, shop_name, shop_address, supply_category))
    run(db, "INSERT INTO bill_lines(bill_id, line_no, item_id, product, hsn, qty_milli, unit_price, discount, taxable, "
            "gst_rate_bp, cgst, sgst, igst, line_total, unit_cost, cogs, tax_class, uqc_code, unit_label) "
            "VALUES (?, 1, ?, 'Tea Gold', '0902', 1000, 22000, 0, 20952, 500, 524, 524, 0, 22000, 18900, 18900, "
            "'taxable', 'NOS', 'Pack')", (bill_id, TEA))
    run(db, "INSERT INTO payments(bill_id, mode, amount) VALUES (?, 'cash', 22000)", (bill_id,))
    run(db, "UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
    return bill_id


def test_incomplete_seller_snapshot_refuses_print_and_credit_note(shop):
    client, db = shop
    cut_over(db)
    bill_id = legacy_snapshot_bill(db, shop_name=None)
    for fmt in ("invoice_a5", "invoice_a5_portrait", "80mm", "a5"):
        response = client.get(f"/api/bills/{bill_id}/print?format={fmt}")
        assert response.status_code == 409
        assert "seller snapshot" in response.text
    # A legacy posted return on this bill still cannot print a credit note.
    line_id = q(db, "SELECT id FROM bill_lines WHERE bill_id=?", (bill_id,))[0][0]
    run(db, "INSERT INTO sales_returns(return_no, return_at, bill_id, refund_mode, refund_amount, taxable, cgst, sgst, igst, "
            "cogs, reason, cashier_id, status) VALUES ('V4C/26-27/000900', ?, ?, 'cash', 22000, 20952, 524, 524, 0, 18900, "
            "'Legacy', 2, 'open')", (now_ist(), bill_id))
    return_id = q(db, "SELECT id FROM sales_returns WHERE return_no='V4C/26-27/000900'")[0][0]
    run(db, "INSERT INTO sales_return_lines(return_id, bill_line_id, item_id, qty_milli, taxable, cgst, sgst, igst, cogs) "
            "VALUES (?, ?, ?, 1000, 20952, 524, 524, 0, 18900)", (return_id, line_id, TEA))
    run(db, "UPDATE sales_returns SET status='posted' WHERE id=?", (return_id,))
    note = client.get(f"/api/returns/{return_id}/credit-note")
    assert note.status_code == 409 and "seller snapshot" in note.text


def test_incomplete_seller_snapshot_refuses_return_and_void_before_number_allocation(shop):
    client, db = shop
    plain = bill(client)                 # non-GST bill, before the cutover
    plain_line = plain["lines"][0]["id"]
    cut_over(db)
    bill_id = legacy_snapshot_bill(db, shop_name="Test Shop", shop_address=None)
    line_id = q(db, "SELECT id FROM bill_lines WHERE bill_id=?", (bill_id,))[0][0]
    before = (q(db, "SELECT COUNT(*) FROM sales_returns"), q(db, "SELECT COUNT(*) FROM sales_return_lines"),
              q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='sale_return'"),
              q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='sales_return'"),
              q(db, "SELECT COUNT(*) FROM document_sequences"))
    returned = client.post("/api/returns", json={"bill_id": bill_id, "cashier_id": 2, "refund_mode": "cash",
                                                 "approved_by": 4, "reason": "Damaged",
                                                 "lines": [{"bill_line_id": line_id, "qty_milli": 1000}]},
                           headers={"Idempotency-Key": "gst-incomplete-return"})
    assert returned.status_code == 409
    detail = returned.json()["detail"]
    assert "saved seller snapshot is incomplete" in detail and "shop address is missing" in detail
    assert "never edited or backfilled" in detail
    voided = client.post(f"/api/bills/{bill_id}/void", json={"cashier_id": 2, "approved_by": 4, "refund_mode": "cash",
                                                              "reason": "Cancelled"},
                         headers={"Idempotency-Key": "gst-incomplete-void"})
    assert voided.status_code == 409
    assert "saved seller snapshot is incomplete" in voided.json()["detail"]
    after = (q(db, "SELECT COUNT(*) FROM sales_returns"), q(db, "SELECT COUNT(*) FROM sales_return_lines"),
             q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='sale_return'"),
             q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='sales_return'"),
             q(db, "SELECT COUNT(*) FROM document_sequences"))
    assert after == before
    assert q(db, "SELECT COUNT(*) FROM bill_voids") == [(0,)]
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint IN ('POST /api/returns', 'POST /api/bills/{bill_id}/void')") == [(0,)]
    # Non-GST bills keep the existing return behaviour.
    ok = client.post("/api/returns", json={"bill_id": plain["id"], "cashier_id": 2, "refund_mode": "cash",
                                          "approved_by": 4, "reason": "Damaged",
                                          "lines": [{"bill_line_id": plain_line, "qty_milli": 1000}]},
                     headers={"Idempotency-Key": "plain-return-0001"})
    assert ok.status_code == 201, ok.text


def test_credit_note_keeps_the_saved_seller_snapshot_after_profile_changes(shop):
    client, db = shop
    cut_over(db)
    run(db, "INSERT INTO settings(key, value) VALUES ('shop_trade_name', 'Test Trade') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value")
    saved = bill(client, customer=10, supply=delivery(), lines=[{"item_id": TEA, "qty_milli": 2000}])
    for key, value in (("shop_name", "Renamed Shop"), ("shop_trade_name", "Renamed Trade"),
                       ("shop_address", "New Address")):
        run(db, "UPDATE settings SET value=? WHERE key=?", (value, key))
    line = saved["lines"][0]["id"]
    returned = client.post("/api/returns", json={"bill_id": saved["id"], "cashier_id": 2, "refund_mode": "cash",
                                                 "approved_by": 4, "reason": "Damaged",
                                                 "lines": [{"bill_line_id": line, "qty_milli": 1000}]},
                           headers={"Idempotency-Key": "gst-snapshot-return"})
    assert returned.status_code == 201, returned.text
    note = client.get(f"/api/returns/{returned.json()['id']}/credit-note").text
    for words in ("Test Shop", "AT Road, Jorhat", SHOP, "Mumbai Traders"):
        assert words in note
    for stale in ("Renamed Shop", "Renamed Trade", "New Address"):
        assert stale not in note
    again = client.get(f"/api/bills/{saved['id']}").json()
    assert (again["gst"]["shop_name"], again["gst"]["shop_trade_name"], again["gst"]["shop_address"]) == (
        "Test Shop", "Test Trade", "AT Road, Jorhat")


def test_fresh_schema_has_seller_snapshot_columns_and_category_check(tmp_path):
    path = tmp_path / "fresh.db"
    con = sqlite3.connect(path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(bill_gst)")}
        assert {"shop_name", "shop_trade_name", "shop_address", "supply_category"} <= cols
    finally:
        con.close()


def test_upgrade_from_frozen_0006_adds_seller_and_category_columns_without_backfill(tmp_path):
    path = tmp_path / "from-0006.db"
    con = sqlite3.connect(path)
    con.executescript((ROOT / "schema_0006_frozen.sql").read_text(encoding="utf-8"))
    con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))")
    con.execute("INSERT INTO alembic_version VALUES ('0006_sales_return_credit')")
    con.execute("INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier')")
    con.execute("INSERT INTO bills(id,invoice_no,bill_at,cashier_id,tax_mode,taxable,net_total,status) "
                "VALUES (1,'OLD-1','2026-12-01 10:00:00',2,'inclusive',0,0,'open')")
    con.execute("INSERT INTO bill_gst(bill_id, rules_version, supply_route, supply_type, pos_state_code, shop_state_code, "
                "shop_gstin, recipient_type) VALUES (1,1,'pickup','intra','18','18',?, 'unregistered')", (SHOP,))
    con.commit()
    con.close()
    result = alembic(path)
    assert result.returncode == 0, result.stderr
    con = sqlite3.connect(path)
    try:
        assert con.execute("SELECT version_num FROM alembic_version").fetchall() == [("0007_gst_seller_snapshot_category",)]
        cols = {row[1] for row in con.execute("PRAGMA table_info(bill_gst)")}
        assert {"shop_name", "shop_trade_name", "shop_address", "supply_category"} <= cols
        assert con.execute("SELECT shop_name, shop_trade_name, shop_address, supply_category "
                           "FROM bill_gst WHERE bill_id=1").fetchone() == (None, None, None, None)
    finally:
        con.close()


# ---------- Slice 06: serial limit and approved titles ----------
def _bill_for_serial_overflow(db, *, invoice_no="V4/26-27/000810"):
    run(db, "INSERT INTO bills(invoice_no, bill_at, cashier_id, tax_mode, taxable, cgst, sgst, igst, round_off, "
            "net_total, status) VALUES (?, ?, 2, 'inclusive', 20952, 524, 524, 0, 0, 22000, 'open')",
        (invoice_no, now_ist()))
    bill_id = q(db, "SELECT id FROM bills WHERE invoice_no=?", (invoice_no,))[0][0]
    run(db, "INSERT INTO bill_gst(bill_id, rules_version, supply_route, supply_type, pos_state_code, shop_state_code, "
            "shop_gstin, shop_name, shop_address, supply_category, recipient_type) "
            "VALUES (?, 1, 'pickup', 'intra', '18', '18', ?, 'Test Shop', 'AT Road, Jorhat', 'regular_domestic', "
            "'unregistered')", (bill_id, SHOP))
    run(db, "INSERT INTO bill_lines(bill_id, line_no, item_id, product, hsn, qty_milli, unit_price, discount, taxable, "
            "gst_rate_bp, cgst, sgst, igst, line_total, unit_cost, cogs, tax_class, uqc_code, unit_label) "
            "VALUES (?, 1, ?, 'Tea Gold', '0902', 1000, 22000, 0, 20952, 500, 524, 524, 0, 22000, 18900, 18900, "
            "'taxable', 'NOS', 'Pack')", (bill_id, TEA))
    run(db, "INSERT INTO payments(bill_id, mode, amount) VALUES (?, 'cash', 22000)", (bill_id,))
    run(db, "UPDATE bills SET status='posted' WHERE id=?", (bill_id,))
    return bill_id, q(db, "SELECT id FROM bill_lines WHERE bill_id=?", (bill_id,))[0][0]


def _return_side_effects(db):
    return (q(db, "SELECT COUNT(*) FROM sales_returns"), q(db, "SELECT COUNT(*) FROM sales_return_lines"),
            q(db, "SELECT COUNT(*) FROM stock_movements WHERE reason='sale_return'"),
            q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='sales_return'"),
            q(db, "SELECT COUNT(*) FROM bill_voids"),
            q(db, "SELECT document_type, next_number FROM document_sequences ORDER BY document_type"),
            q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE endpoint IN "
                  "('POST /api/returns', 'POST /api/bills/{bill_id}/void')"))


@pytest.mark.parametrize("series,prefix,expected,fs_fy", [
    ("credit_note", "V4C/26-27/", "V4C/26-27/999999", "26-27"),
    ("sale_invoice", "V4/26-27/", "V4/26-27/999999", "26-27"),
])
def test_serial_boundary_and_overflow_refuse_before_sequence_advances(shop, series, prefix, expected, fs_fy):
    from app.db.engine import build_engine
    from app.services.db import Db
    from app.services.errors import ServiceError
    from app.services.ledger import atomic

    client, db = shop
    cut_over(db)
    engine = build_engine(f"sqlite:///{db.as_posix()}")

    def take():
        with engine.connect() as conn:
            handle = Db(conn)
            with atomic(handle, immediate=True):
                return gst_supply.next_number(handle, series, "2027-03-31")

    try:
        key = f"{series}_20{fs_fy}"
        run(db, "INSERT INTO document_sequences(document_type, prefix, next_number) VALUES (?, ?, 999999) "
                "ON CONFLICT(document_type) DO UPDATE SET prefix=excluded.prefix, next_number=excluded.next_number",
            (key, prefix))
        assert take() == expected and len(expected) == (16 if series == "credit_note" else 15)
        assert q(db, "SELECT next_number FROM document_sequences WHERE document_type=?", (key,)) == [(1000000,)]
        with pytest.raises(ServiceError) as exc:
            take()
        assert exc.value.status_code == 409
        assert "series is full" in exc.value.detail and "16" in exc.value.detail
        assert q(db, "SELECT next_number FROM document_sequences WHERE document_type=?", (key,)) == [(1000000,)]
    finally:
        engine.dispose()


def test_serial_overflow_refuses_bill_return_and_void_before_posting(shop):
    client, db = shop
    cut_over(db)
    fy = gst_supply.financial_year(now_ist()[:10])
    run(db, "INSERT INTO document_sequences(document_type, prefix, next_number) VALUES (?, ?, 1000000) "
            "ON CONFLICT(document_type) DO UPDATE SET prefix=excluded.prefix, next_number=excluded.next_number",
        (f"sale_invoice_20{fy}", f"V4/{fy}/"))
    before_bill = (q(db, "SELECT COUNT(*) FROM bills"), q(db, "SELECT COUNT(*) FROM journal_entries"),
                   q(db, "SELECT COUNT(*) FROM idempotency_keys"))
    refused = bill(client, expect=409, key="gst-s06-serial-overflow")
    assert "series is full" in refused["detail"]
    assert (q(db, "SELECT COUNT(*) FROM bills"), q(db, "SELECT COUNT(*) FROM journal_entries"),
            q(db, "SELECT COUNT(*) FROM idempotency_keys")) == before_bill
    assert q(db, "SELECT next_number FROM document_sequences WHERE document_type=?",
             (f"sale_invoice_20{fy}",)) == [(1000000,)]

    bill_id, line_id = _bill_for_serial_overflow(db)
    run(db, "INSERT INTO document_sequences(document_type, prefix, next_number) VALUES (?, ?, 1000000) "
            "ON CONFLICT(document_type) DO UPDATE SET prefix=excluded.prefix, next_number=excluded.next_number",
        (f"credit_note_20{fy}", f"V4C/{fy}/"))
    before = _return_side_effects(db)
    body = {"bill_id": bill_id, "cashier_id": 2, "refund_mode": "cash", "approved_by": 4,
            "lines": [{"bill_line_id": line_id, "qty_milli": 1000}]}
    returned = client.post("/api/returns", json=body, headers={"Idempotency-Key": "gst-s06-return-overflow"})
    assert returned.status_code == 409 and "series is full" in returned.json()["detail"]
    assert _return_side_effects(db) == before
    voided = client.post(f"/api/bills/{bill_id}/void",
                         json={"cashier_id": 2, "refund_mode": "cash", "approved_by": 4, "reason": "Cancelled"},
                         headers={"Idempotency-Key": "gst-s06-void-overflow"})
    assert voided.status_code == 409 and "series is full" in voided.json()["detail"]
    assert _return_side_effects(db) == before
    assert q(db, "SELECT next_number FROM document_sequences WHERE document_type=?",
             (f"credit_note_20{fy}",)) == [(1000000,)]


def test_document_titles_for_pure_approved_baskets(shop):
    client, db = shop
    for item_id, sku, tax_class in ((101, "S06-NIL", "nil_rated"), (102, "S06-EXE", "exempt"),
                                    (103, "S06-NONGST", "non_gst")):
        run(db, "INSERT INTO items(id, sku, name, unit, allow_fraction, sell_price, gst_rate_bp, hsn, tax_class) "
                "VALUES (?, ?, ?, 'Pack', 0, 3000, 0, '1702', ?)", (item_id, sku, sku, tax_class))
        buy(client, item_id, 10000, 1000, f"S06-{sku}")
    cut_over(db)
    for label, kwargs in (("registered", {"customer": 11}), ("unregistered", {})):
        taxable = bill(client, lines=lines_of(TEA), **kwargs)
        assert "TAX INVOICE" in client.get(f"/api/bills/{taxable['id']}/print?format=invoice_a5").text
        for item_id in (101, 102, 103):
            zero = bill(client, lines=lines_of(item_id), **kwargs)
            html = client.get(f"/api/bills/{zero['id']}/print?format=invoice_a5").text
            assert "BILL OF SUPPLY" in html and "INVOICE-CUM-BILL OF SUPPLY" not in html, label
            assert "TAX INVOICE" not in html
