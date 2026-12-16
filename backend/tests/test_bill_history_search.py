"""Bill history search is done by the server, so a bill older than the 100 newest can still be found.

Matches, as a plain case-insensitive substring: the invoice number, the customer's actual name, and the label the bill list
shows for a bill with no customer ("Walk-in customer"). '%' and '_' are ordinary characters, not LIKE wildcards.
Read-only: nothing here changes a bill, a payment, stock or GST.
"""
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

# Free-text customer names the shop can really enter: mixed case, accents, a script without case, LIKE wildcards, quotes.
NAMES = {
    "ravi": "Ravi Kumar",
    "accent": "ÉMILE Ångström",
    "assamese": "অসম স্টোৰ",
    "wild": "50% Off_Club",
    "quote": "D'Souza & Sons",
    "other": "Other Person",
    "retired": "Retired Trader",      # deactivated after billing, so the sales screens no longer load this customer
}
FILLERS = 105          # more than the 100 bills the screen loads without a search


@pytest.fixture(scope="module")
def history(tmp_path_factory):
    from authkit import authed_client, stamp_revision

    tmp_path = tmp_path_factory.mktemp("bill-history-search")
    db_path = tmp_path / "history.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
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
            client.seed_user("Search Owner", "owner")
            item = client.post("/api/items", json={"sku": "HS-1", "name": "Tea", "unit": "box", "sell_price": 10000,
                                                   "cost_price": 5000, "gst_rate_bp": 0, "hsn": "0902", "allow_fraction": 1})
            assert item.status_code == 201, item.text
            customers = {}
            for key, name in NAMES.items():
                made = client.post("/api/customers", json={"code": "HS-" + key.upper(), "name": name})
                assert made.status_code == 201, made.text
                customers[key] = made.json()["id"]
            opening = client.post("/api/opening", json={"as_of": "2026-11-01", "cash": 1000, "lines": [
                {"item_id": item.json()["id"], "qty_milli": 400000, "unit_cost": 5000}]})
            assert opening.status_code == 201, opening.text

            def sell(customer_key):
                body = {"lines": [{"item_id": item.json()["id"], "qty_milli": 1000}], "payments": [{"mode": "cash", "amount": 10000}]}
                if customer_key:
                    body["customer_id"] = customers[customer_key]
                saved = client.post("/api/bills", json=body, headers={"Idempotency-Key": f"hs-{uuid4()}"})
                assert saved.status_code == 201, saved.text
                return saved.json()

            oldest = {key: sell(key) for key in ("ravi", "accent", "assamese", "wild", "quote", "other", "retired")}
            oldest["walkin"] = sell(None)
            gone = client.post(f"/api/customers/{customers['retired']}/deactivate")
            assert gone.status_code == 200, gone.text
            for _ in range(FILLERS):
                sell("other")                         # newer than everything above; fills the 100-bill window
            yield client, customers, oldest
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def found(client, term=None, **extra):
    params = {"limit": 100, **extra}
    if term is not None:
        params["search"] = term
    response = client.get("/api/bills", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def ids(rows):
    return {row["id"] for row in rows}


def test_the_screen_window_cannot_see_the_older_bills_but_a_search_can(history):
    client, _customers, oldest = history
    window = ids(found(client))
    assert len(window) == 100
    assert oldest["ravi"]["id"] not in window and oldest["walkin"]["id"] not in window
    assert ids(found(client, "ravi")) == {oldest["ravi"]["id"]}


def test_no_search_and_blank_search_behave_exactly_as_before(history):
    client, _customers, _oldest = history
    plain = found(client)
    assert [row["id"] for row in plain] == sorted(ids(plain), reverse=True)
    for blank in ("", "   "):
        assert found(client, blank) == plain


def test_search_by_invoice_number_whole_or_part_in_any_case(history):
    client, _customers, oldest = history
    invoice = oldest["ravi"]["invoice_no"]
    assert oldest["ravi"]["id"] in ids(found(client, invoice))
    assert found(client, invoice)[0]["invoice_no"] == invoice or invoice in {row["invoice_no"] for row in found(client, invoice)}
    assert ids(found(client, invoice.lower())) == ids(found(client, invoice.upper())) == ids(found(client, invoice))
    assert found(client, "no-such-invoice-9999") == []


@pytest.mark.parametrize("term", ["ravi", "RAVI", "rAvI kUmAr", "  ravi kumar  ", "kumar"])
def test_customer_name_search_ignores_case_and_surrounding_spaces(history, term):
    client, _customers, oldest = history
    assert ids(found(client, term)) == {oldest["ravi"]["id"]}


@pytest.mark.parametrize("term", ["émile", "ÉMILE", "Émile ångström", "ÅNGSTRÖM", "ångström"])
def test_accented_names_match_in_any_case(history, term):
    client, _customers, oldest = history
    assert ids(found(client, term)) == {oldest["accent"]["id"]}


def test_a_name_in_a_script_without_case_matches_itself(history):
    client, _customers, oldest = history
    for term in ("অসম", "স্টোৰ", "অসম স্টোৰ"):
        assert ids(found(client, term)) == {oldest["assamese"]["id"]}


def test_quotes_and_ampersands_are_just_text(history):
    client, _customers, oldest = history
    for term in ("d'souza", "D'SOUZA & SONS", "& sons", "'"):
        assert ids(found(client, term)) == {oldest["quote"]["id"]}


@pytest.mark.parametrize("term", ["Walk-in customer", "walk-in customer", "WALK-IN CUSTOMER", "walk", "Walk-in", "in cust", "customer"])
def test_the_walk_in_label_finds_bills_with_no_customer(history, term):
    client, _customers, oldest = history
    rows = found(client, term)
    assert rows and all(row["customer_id"] is None for row in rows)
    assert ids(rows) == {oldest["walkin"]["id"]}


def test_walk_in_search_does_not_return_customer_bills_and_a_real_name_does_not_return_walk_ins(history):
    client, customers, oldest = history
    assert oldest["other"]["id"] not in ids(found(client, "walk-in customer"))
    assert oldest["walkin"]["id"] not in ids(found(client, "ravi"))
    assert all(row["customer_id"] == customers["other"] for row in found(client, "other person"))


def test_percent_is_a_literal_character_not_a_wildcard(history):
    client, _customers, oldest = history
    assert ids(found(client, "%")) == {oldest["wild"]["id"]}                  # a wildcard would match every bill
    assert ids(found(client, "50%")) == {oldest["wild"]["id"]}
    assert found(client, "%off") == []                                         # the name has '% Off', not '%off'
    assert found(client, "5%0") == []


def test_underscore_is_a_literal_character_not_a_wildcard(history):
    client, _customers, oldest = history
    assert ids(found(client, "_")) == {oldest["wild"]["id"]}
    assert ids(found(client, "off_club")) == {oldest["wild"]["id"]}
    assert found(client, "5_") == []                                           # '_' would otherwise match the '0' of '50'
    assert found(client, "off club") == []                                     # ...and a space


def test_a_backslash_or_other_sql_characters_never_error_or_match_everything(history):
    client, _customers, _oldest = history
    for term in ("\\", "\\%", "%%", "a%b", "x' OR '1'='1", '"; DROP TABLE bills; --', "[a-z]", "*", "?"):
        assert found(client, term) == [], term
    assert len(found(client)) == 100                                           # the table is still there


def test_search_combines_with_the_customer_filter_and_the_limit(history):
    client, customers, oldest = history
    assert found(client, "ravi", customer_id=customers["other"]) == []
    assert ids(found(client, "ravi", customer_id=customers["ravi"])) == {oldest["ravi"]["id"]}
    newest_three = found(client, "other person", limit=3)
    assert len(newest_three) == 3
    assert [row["id"] for row in newest_three] == sorted(ids(newest_three), reverse=True)
    assert max(ids(newest_three)) == max(ids(found(client)))                   # newest first, same as the unsearched list


def test_search_rows_carry_the_same_fields_as_the_plain_list(history):
    client, _customers, oldest = history
    row = found(client, "ravi")[0]
    plain = found(client)[0]
    assert set(row) == set(plain)
    assert row["voided"] in (0, 1, False, True) and "returned_qty_milli" in row and "sold_qty_milli" in row


def test_each_row_names_its_customer_so_the_screen_need_not_look_the_name_up(history):
    client, customers, oldest = history
    named = found(client, "ravi")[0]
    assert named["customer_id"] == customers["ravi"] and named["customer_name"] == NAMES["ravi"]
    assert found(client, "walk-in customer")[0]["customer_name"] is None
    assert all("customer_name" in row for row in found(client))
    assert {row["customer_name"] for row in found(client, "other person")} == {NAMES["other"]}


def test_a_deactivated_customer_is_still_found_by_name_and_named_in_the_result(history):
    client, customers, oldest = history
    assert [c["id"] for c in client.get("/api/customers", params={"active": 1}).json() if c["id"] == customers["retired"]] == []
    rows = found(client, "retired trader")
    assert ids(rows) == {oldest["retired"]["id"]}
    assert rows[0]["customer_name"] == NAMES["retired"] and rows[0]["customer_id"] == customers["retired"]
    assert ids(found(client, "TRADER")) == ids(rows)
