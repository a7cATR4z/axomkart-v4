"""Expenses and P&L API contract tests, written before implementation from proposal v2.2.1."""
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

CSRF = {"X-AxomKart-Request": "1"}
USERS = {"owner": 1, "manager": 2, "cashier": 3, "viewer": 4, "inactive": 5}
TODAY = "2026-11-21"


@pytest.fixture()
def expense_env(tmp_path, monkeypatch):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "expenses-pnl.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript("""
      INSERT INTO users(id,name,role) VALUES
        (1,'Owner','owner'),(2,'Manager','manager'),(3,'Cashier','cashier'),(4,'Viewer','viewer');
      INSERT INTO users(id,name,role,active) VALUES (5,'Inactive','manager',0);
    """)
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    # Keep the server date deterministic and consistent with the test ledger.
    import app.services.c6_support as support
    monkeypatch.setattr(support, "now_ist", lambda: f"{TODAY} 12:00:00")
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    engine.dispose()


def request_as(client, user_id, method, url, **kwargs):
    headers = {**CSRF, **kwargs.pop("headers", {})}
    if user_id is not None:
        headers["Cookie"] = f"axomkart_session={client.token_for(user_id)}"
    with client.raw():
        return client.request(method, url, headers=headers, **kwargs)


def seed_journal(db_path, day, lines, *, source="test_seed", ref="seed"):
    assert sum(line[1] for line in lines) == sum(line[2] for line in lines)
    con = sqlite3.connect(db_path)
    try:
        entry_id = con.execute(
            "INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref,memo) VALUES(?,?,?,?,?)",
            (f"T-{ref}", day, source, ref, "test seed"),
        ).lastrowid
        for code, debit, credit in lines:
            con.execute(
                "INSERT INTO journal_lines(entry_id,account_id,debit,credit) "
                "VALUES(?,(SELECT id FROM accounts WHERE code=?),?,?)",
                (entry_id, code, debit, credit),
            )
        con.execute("UPDATE journal_entries SET status='posted' WHERE id=?", (entry_id,))
        con.commit()
        return entry_id
    finally:
        con.close()


def query(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def cash_opening(db_path, amount=100_000):
    seed_journal(db_path, TODAY, [("1000", amount, 0), ("3000", 0, amount)], source="opening", ref="cash")


def expense_body(**overrides):
    return {"category_code": "5100", "amount": 2500, "mode": "cash", "description": "Shop rent", **overrides}


def post_expense(client, *, user=USERS["owner"], key="expense-key-1", **overrides):
    return request_as(client, user, "POST", "/api/expenses", json=expense_body(**overrides),
                      headers={"Idempotency-Key": key})


def test_create_expense_posts_balanced_journal_for_every_allowed_mode(expense_env):
    client, db = expense_env
    cash_opening(db)
    for index, (category, mode, account) in enumerate(
        (category, mode, account)
        for category in ("5100", "5200", "5300", "5400", "5500")
        for mode, account in (("cash", "1000"), ("upi", "1010"), ("bank", "1010"))
    ):
        response = post_expense(client, key=f"mode-{index}", category_code=category, mode=mode)
        assert response.status_code == 201, response.text
        document = response.json()
        assert document["entry_date"] == TODAY
        assert document["mode"] == mode and document["category_code"] == category
        assert document["amount"] == 2500 and document["description"] == "Shop rent"
        assert document["expense_id"] > 0
        lines = query(db, "SELECT a.code,l.debit,l.credit FROM journal_lines l JOIN accounts a ON a.id=l.account_id "
                         "WHERE l.entry_id=? ORDER BY a.code", (document["expense_id"],))
        expected_lines = [(account, 0, 2500), (category, 2500, 0)]
        assert lines == expected_lines
        assert query(db, "SELECT source_type,status FROM journal_entries WHERE id=?", (document["expense_id"],)) == [
            ("manual_expense", "posted")]
    upper_bound = post_expense(client, key="max-amount", amount=100_000_000_000, mode="bank")
    assert upper_bound.status_code == 201 and upper_bound.json()["amount"] == 100_000_000_000
    assert query(db, "SELECT COUNT(*) FROM expenses")[0][0] == 0
    assert query(db, "SELECT COUNT(*) FROM audit_log WHERE action='manual_expense'")[0][0] == 16


def test_expense_memo_round_trips_description_and_payment_mode(expense_env):
    client, db = expense_env
    cash_opening(db)
    description = "[manual-expense:bank] Owner's note ##TOTAL##"
    posted = post_expense(client, key="memo-round-trip", mode="upi", description=description)
    assert posted.status_code == 201, posted.text
    expense_id = posted.json()["expense_id"]
    persisted_memo = query(db, "SELECT memo FROM journal_entries WHERE id=?", (expense_id,))[0][0]
    assert persisted_memo == f"[manual-expense:upi] {description}"
    listed = request_as(client, USERS["owner"], "GET", "/api/expenses")
    assert listed.status_code == 200
    row = next(item for item in listed.json() if item["expense_id"] == expense_id)
    assert row["mode"] == "upi" and row["description"] == description


@pytest.mark.parametrize("body", [
    {"category_code": "5000", "amount": 100, "mode": "cash", "description": "Rent"},
    {"category_code": "5600", "amount": 100, "mode": "cash", "description": "Rent"},
    {"category_code": "5999", "amount": 100, "mode": "cash", "description": "Rent"},
    {"category_code": "5100", "amount": 100, "mode": "card", "description": "Rent"},
    {"category_code": "5100", "amount": 0, "mode": "cash", "description": "Rent"},
    {"category_code": "5100", "amount": 100_000_000_001, "mode": "cash", "description": "Rent"},
    {"category_code": "5100", "amount": True, "mode": "cash", "description": "Rent"},
    {"category_code": "5100", "amount": 100, "mode": "cash", "description": "  "},
    {"category_code": "5100", "amount": 100, "mode": "cash", "description": "x" * 201},
    {"category_code": "5100", "amount": 100, "mode": "cash", "description": "Rent", "date": TODAY},
])
def test_invalid_expense_payloads_are_rejected_without_writes(expense_env, body):
    client, db = expense_env
    cash_opening(db)
    before = (query(db, "SELECT COUNT(*) FROM journal_entries"),
              query(db, "SELECT COUNT(*) FROM audit_log"),
              query(db, "SELECT COUNT(*) FROM idempotency_keys"),
              query(db, "SELECT * FROM document_sequences"))
    response = request_as(client, USERS["owner"], "POST", "/api/expenses", json=body,
                          headers={"Idempotency-Key": "invalid-payload"})
    assert response.status_code == 422, response.text
    after = (query(db, "SELECT COUNT(*) FROM journal_entries"),
             query(db, "SELECT COUNT(*) FROM audit_log"),
             query(db, "SELECT COUNT(*) FROM idempotency_keys"),
             query(db, "SELECT * FROM document_sequences"))
    assert after == before


def test_expense_idempotency_replays_and_rejects_changed_request(expense_env):
    client, db = expense_env
    cash_opening(db)
    first = post_expense(client, key="same-expense")
    replay = post_expense(client, key="same-expense")
    changed = post_expense(client, key="same-expense", amount=2600)
    assert first.status_code == 201 and replay.status_code == 200
    assert replay.json() == first.json()
    assert changed.status_code == 409
    assert query(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='manual_expense'") == [(1,)]


def test_idempotency_failure_after_journal_and_sequence_rolls_back_everything(expense_env):
    client, db = expense_env
    cash_opening(db)
    before = (query(db, "SELECT COUNT(*) FROM journal_entries"), query(db, "SELECT COUNT(*) FROM audit_log"),
              query(db, "SELECT COUNT(*) FROM idempotency_keys"), query(db, "SELECT * FROM document_sequences"))
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TRIGGER test_abort_expense AFTER INSERT ON journal_entries "
                    "WHEN NEW.source_type='manual_expense' BEGIN SELECT RAISE(ABORT,'forced expense failure'); END")
        con.commit()
    finally:
        con.close()
    response = post_expense(client, key="rollback-expense")
    assert response.status_code == 400 and "forced expense failure" in response.text
    after = (query(db, "SELECT COUNT(*) FROM journal_entries"), query(db, "SELECT COUNT(*) FROM audit_log"),
             query(db, "SELECT COUNT(*) FROM idempotency_keys"), query(db, "SELECT * FROM document_sequences"))
    assert after == before


@pytest.mark.parametrize("header", [None, "x" * 201])
def test_missing_or_oversized_idempotency_key_is_422_without_write(expense_env, header):
    client, db = expense_env
    cash_opening(db)
    headers = {} if header is None else {"Idempotency-Key": header}
    before = query(db, "SELECT COUNT(*) FROM journal_entries"), query(db, "SELECT COUNT(*) FROM idempotency_keys")
    response = request_as(client, USERS["owner"], "POST", "/api/expenses", json=expense_body(), headers=headers)
    assert response.status_code == 422
    assert (query(db, "SELECT COUNT(*) FROM journal_entries"), query(db, "SELECT COUNT(*) FROM idempotency_keys")) == before


@pytest.mark.parametrize("header", [None, "x" * 201])
def test_missing_or_oversized_reversal_idempotency_key_is_422(expense_env, header):
    client, db = expense_env
    cash_opening(db)
    posted = post_expense(client, key="reverse-key-source")
    assert posted.status_code == 201, posted.text
    headers = {} if header is None else {"Idempotency-Key": header}
    response = request_as(client, USERS["owner"], "POST", f"/api/expenses/{posted.json()['expense_id']}/reversal",
                          json={"reason": "Bad key"}, headers=headers)
    assert response.status_code == 422


@pytest.mark.parametrize("user_id", [USERS["cashier"], USERS["viewer"]])
def test_cashier_and_viewer_cannot_create_list_or_read_pnl(expense_env, user_id):
    client, _db = expense_env
    assert post_expense(client, user=user_id, key=f"denied-{user_id}").status_code == 403
    assert request_as(client, user_id, "GET", "/api/expenses").status_code == 403
    assert request_as(client, user_id, "GET", "/api/reports/profit-and-loss",
                      params={"start_date": TODAY, "end_date": TODAY}).status_code == 403


def test_expense_and_pnl_routes_require_an_active_session(expense_env):
    client, _db = expense_env
    with client.anonymous():
        assert client.get("/api/expenses").status_code == 401
        assert client.get("/api/reports/profit-and-loss", params={"start_date": TODAY, "end_date": TODAY}).status_code == 401
        assert client.post("/api/expenses", json=expense_body(), headers={"Idempotency-Key": "anonymous"}).status_code == 401
    assert request_as(client, USERS["inactive"], "GET", "/api/expenses").status_code == 401


def test_cash_floor_is_checked_against_today_inside_the_write_and_accepts_exact_balance(expense_env):
    client, db = expense_env
    cash_opening(db, 2500)
    accepted = post_expense(client, key="exact-cash")
    assert accepted.status_code == 201, accepted.text
    assert query(db, "SELECT COALESCE(SUM(l.debit-l.credit),0) FROM journal_lines l "
                     "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
                     "WHERE a.code='1000' AND e.status='posted' AND e.entry_date<=?", (TODAY,)) == [(0,)]
    before = query(db, "SELECT COUNT(*) FROM journal_entries")
    refused = post_expense(client, key="cash-over", amount=1)
    assert refused.status_code == 400 and "cash" in refused.text.lower()
    assert query(db, "SELECT COUNT(*) FROM journal_entries") == before


def test_simultaneous_cash_expenses_cannot_overdraw(expense_env):
    client, db = expense_env
    cash_opening(db, 10000)
    token = client.token_for(USERS["owner"])
    barrier = Barrier(2)

    def submit(key):
        with TestClient(app, base_url="http://127.0.0.1") as concurrent_client:
            barrier.wait(timeout=5)
            return concurrent_client.post("/api/expenses", json=expense_body(amount=7000), headers={
                **CSRF, "Cookie": f"axomkart_session={token}", "Idempotency-Key": key,
            })

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ("cash-race-a", "cash-race-b")))
    assert sorted(response.status_code for response in results) == [201, 400]
    assert query(db, "SELECT COALESCE(SUM(l.debit-l.credit),0) FROM journal_lines l "
                     "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
                     "WHERE a.code='1000' AND e.status='posted' AND e.entry_date<=?", (TODAY,)) == [(3000,)]


def test_reverse_cash_and_bank_expenses_restores_source_account_without_floor(expense_env):
    client, db = expense_env
    cash_opening(db, 10000)
    posted = post_expense(client, key="to-reverse-cash")
    assert posted.status_code == 201
    cash_expense_id = posted.json()["expense_id"]
    bank = post_expense(client, key="to-reverse-bank", mode="bank")
    assert bank.status_code == 201
    for expense_id in (cash_expense_id, bank.json()["expense_id"]):
        reversed_response = request_as(client, USERS["owner"], "POST",
            f"/api/expenses/{expense_id}/reversal", json={"reason": "Entered in error"},
            headers={"Idempotency-Key": f"reverse-{expense_id}"})
        assert reversed_response.status_code == 201, reversed_response.text
        assert reversed_response.json()["source_type"] == "manual_expense_reversal"
        assert reversed_response.json()["reverses_entry_id"] == expense_id
    cash_delta = query(db, "SELECT SUM(l.debit-l.credit) FROM journal_lines l "
                          "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
                          "WHERE a.code='1000' AND e.source_type='manual_expense_reversal'")[0][0]
    bank_delta = query(db, "SELECT SUM(l.debit-l.credit) FROM journal_lines l "
                          "JOIN journal_entries e ON e.id=l.entry_id JOIN accounts a ON a.id=l.account_id "
                          "WHERE a.code='1010' AND e.source_type='manual_expense_reversal'")[0][0]
    assert (cash_delta, bank_delta) == (2500, 2500)
    assert query(db, "SELECT COUNT(*) FROM expenses")[0][0] == 0


def test_reversal_role_validation_unknown_and_duplicate_guard(expense_env):
    client, db = expense_env
    cash_opening(db)
    posted = post_expense(client, key="reversal-source")
    assert posted.status_code == 201, posted.text
    expense_id = posted.json()["expense_id"]
    path = f"/api/expenses/{expense_id}/reversal"
    for user in (USERS["manager"], USERS["cashier"], USERS["viewer"]):
        assert request_as(client, user, "POST", path, json={"reason": "Reason"},
                          headers={"Idempotency-Key": f"role-{user}"}).status_code == 403
    for body in ({}, {"reason": "  "}, {"reason": "x" * 201}, {"reason": "Reason", "date": TODAY}):
        response = request_as(client, USERS["owner"], "POST", path, json=body,
                              headers={"Idempotency-Key": f"bad-{len(str(body))}"})
        assert response.status_code == 422
    assert request_as(client, USERS["owner"], "POST", "/api/expenses/99999/reversal",
                      json={"reason": "No row"}, headers={"Idempotency-Key": "unknown"}).status_code == 404
    wrong_source = seed_journal(db, TODAY, [("1000", 100, 0), ("3000", 0, 100)], ref="wrong-source")
    already_reversal = seed_journal(db, TODAY, [("1000", 100, 0), ("3000", 0, 100)],
                                    source="manual_expense_reversal", ref="reversal-source")
    for invalid_id in (wrong_source, already_reversal):
        assert request_as(client, USERS["owner"], "POST", f"/api/expenses/{invalid_id}/reversal",
            json={"reason": "Not an original expense"}, headers={"Idempotency-Key": f"bad-target-{invalid_id}"}).status_code == 404
    first = request_as(client, USERS["owner"], "POST", path, json={"reason": "Duplicate guard"},
                       headers={"Idempotency-Key": "reverse-once"})
    replay = request_as(client, USERS["owner"], "POST", path, json={"reason": "Duplicate guard"},
                        headers={"Idempotency-Key": "reverse-once"})
    second = request_as(client, USERS["owner"], "POST", path, json={"reason": "Second"},
                        headers={"Idempotency-Key": "reverse-twice"})
    assert first.status_code == 201 and replay.status_code == 200 and replay.json() == first.json()
    assert second.status_code == 409
    assert query(db, "SELECT COUNT(*) FROM journal_entries WHERE reverses_entry_id=?", (expense_id,)) == [(1,)]
    listing = request_as(client, USERS["manager"], "GET", "/api/expenses")
    assert listing.status_code == 200
    reversed_row = next(row for row in listing.json() if row["expense_id"] == expense_id)
    assert reversed_row["status"] == "reversed" and reversed_row["reversal"]["reason"] == "Duplicate guard"


def test_two_competing_reversals_create_exactly_one_journal(expense_env):
    client, db = expense_env
    cash_opening(db)
    posted = post_expense(client, key="concurrent-reversal-source")
    assert posted.status_code == 201, posted.text
    expense_id = posted.json()["expense_id"]
    token = client.token_for(USERS["owner"])
    barrier = Barrier(2)

    def reverse(key):
        with TestClient(app, base_url="http://127.0.0.1") as concurrent_client:
            barrier.wait(timeout=5)
            return concurrent_client.post(f"/api/expenses/{expense_id}/reversal", json={"reason": "Race"},
                headers={**CSRF, "Cookie": f"axomkart_session={token}", "Idempotency-Key": key})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reverse, ("reverse-race-a", "reverse-race-b")))
    assert sorted(response.status_code for response in results) == [201, 409]
    assert query(db, "SELECT COUNT(*) FROM journal_entries WHERE reverses_entry_id=?", (expense_id,)) == [(1,)]


def test_pnl_signed_accounts_range_and_opening_and_year_close_exclusions(expense_env):
    client, db = expense_env
    # Opening and year-close lines contain deliberate P&L-account noise and must not appear.
    seed_journal(db, "2026-11-07", [("4000", 0, 10000), ("3000", 10000, 0)], source="opening", ref="pnl-opening")
    seed_journal(db, "2026-11-05", [("1000", 10000, 0), ("4000", 0, 10000)], ref="sale")
    seed_journal(db, "2026-11-04", [("1000", 20000, 0), ("4000", 0, 20000)], ref="before-range")
    seed_journal(db, "2026-11-06", [("4100", 2000, 0), ("1000", 0, 2000)], ref="return")
    seed_journal(db, "2026-11-07", [("5000", 3000, 0), ("1100", 0, 3000)], ref="cogs")
    seed_journal(db, "2026-11-08", [("4900", 500, 0), ("1000", 0, 500)], ref="rounding")
    seed_journal(db, "2026-11-09", [("5100", 4000, 0), ("1000", 0, 4000)], ref="expense")
    seed_journal(db, "2026-11-10", [("5100", 0, 250), ("1000", 250, 0)], ref="expense-credit")
    seed_journal(db, "2026-11-11", [("1000", 15000, 0), ("4000", 0, 15000)], ref="after-range")
    seed_journal(db, "2026-11-09", [("4000", 0, 90000), ("3000", 90000, 0)], source="fy_close", ref="pnl-fy-close")
    response = request_as(client, USERS["owner"], "GET", "/api/reports/profit-and-loss",
                          params={"start_date": "2026-11-05", "end_date": "2026-11-10"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert (report["net_sales"], report["cogs"], report["gross_profit"], report["other_income"],
            report["operating_expenses"], report["net_profit"]) == (8000, 3000, 5000, -500, 3750, 750)
    assert request_as(client, USERS["owner"], "GET", "/api/reports/profit-and-loss",
                      params={"start_date": "2026-11-10", "end_date": "2026-11-05"}).status_code == 422


def test_pnl_excludes_draft_entries(expense_env):
    client, db = expense_env
    con = sqlite3.connect(db)
    try:
        draft_id = con.execute(
            "INSERT INTO journal_entries(journal_no,entry_date,source_type,source_ref,memo) VALUES(?,?,?,?,?)",
            ("DRAFT-PNL", TODAY, "test_draft", "draft-pnl", "Unposted test data"),
        ).lastrowid
        con.execute("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES(?,(SELECT id FROM accounts WHERE code='5100'),50000,0)", (draft_id,))
        con.execute("INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES(?,(SELECT id FROM accounts WHERE code='1000'),0,50000)", (draft_id,))
        con.commit()
    finally:
        con.close()
    response = request_as(client, USERS["owner"], "GET", "/api/reports/profit-and-loss",
                          params={"start_date": TODAY, "end_date": TODAY})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["operating_expenses"] == 0 and report["net_profit"] == 0
    assert next(row for row in report["accounts"] if row["code"] == "5100")["debit"] == 0


def test_pnl_empty_range_returns_zero_headlines_and_account_detail(expense_env):
    client, _db = expense_env
    response = request_as(client, USERS["manager"], "GET", "/api/reports/profit-and-loss",
                          params={"start_date": "2026-11-01", "end_date": "2026-11-01"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert all(report[key] == 0 for key in
               ("net_sales", "cogs", "gross_profit", "other_income", "operating_expenses", "net_profit"))
    assert all(row["debit"] == row["credit"] == row["net"] == 0 for row in report["accounts"])


def test_pnl_headlines_reconcile_to_account_detail(expense_env):
    client, db = expense_env
    seed_journal(db, TODAY, [("4000", 0, 10000), ("1000", 10000, 0)], ref="headline-sale")
    seed_journal(db, TODAY, [("4100", 1500, 0), ("1000", 0, 1500)], ref="headline-sales-return")
    seed_journal(db, TODAY, [("5000", 3000, 0), ("1100", 0, 3000)], ref="headline-cogs")
    seed_journal(db, TODAY, [("4900", 0, 200), ("1000", 200, 0)], ref="headline-rounding-credit")
    seed_journal(db, TODAY, [("5100", 4000, 0), ("1000", 0, 4000)], ref="headline-expense")
    seed_journal(db, TODAY, [("5200", 0, 250), ("1000", 250, 0)], ref="headline-expense-credit")
    response = request_as(client, USERS["owner"], "GET", "/api/reports/profit-and-loss",
                          params={"start_date": TODAY, "end_date": TODAY})
    assert response.status_code == 200, response.text
    report = response.json()
    detail = {row["code"]: row for row in report["accounts"]}
    detail_sales = -(detail["4000"]["net"] + detail["4100"]["net"])
    detail_cogs = detail["5000"]["net"]
    detail_other_income = -sum(row["net"] for row in report["accounts"]
                               if row["type"] == "Income" and row["code"] not in ("4000", "4100"))
    detail_operating_expenses = sum(row["net"] for row in report["accounts"]
                                    if row["type"] == "Expense" and row["code"] != "5000")
    detail_net_profit = -sum(row["net"] for row in report["accounts"] if row["type"] == "Income") \
        - sum(row["net"] for row in report["accounts"] if row["type"] == "Expense")
    assert report["net_sales"] == detail_sales
    assert report["cogs"] == detail_cogs
    assert report["gross_profit"] == detail_sales - detail_cogs
    assert report["other_income"] == detail_other_income
    assert report["operating_expenses"] == detail_operating_expenses
    assert report["net_profit"] == detail_net_profit
    assert report["net_profit"] == report["gross_profit"] + report["other_income"] - report["operating_expenses"]


def test_pnl_is_inclusive_and_expense_list_is_stable_newest_first(expense_env):
    client, db = expense_env
    seed_journal(db, "2026-11-20", [("1000", 10000, 0), ("3000", 0, 10000)], ref="old-cash")
    older = post_expense(client, key="list-old")
    newer = post_expense(client, key="list-new", description="New expense")
    assert older.status_code == newer.status_code == 201
    listing = request_as(client, USERS["manager"], "GET", "/api/expenses")
    assert listing.status_code == 200, listing.text
    assert [row["expense_id"] for row in listing.json()] == [newer.json()["expense_id"], older.json()["expense_id"]]
    assert len(listing.json()) <= 100
    assert request_as(client, USERS["manager"], "GET", "/api/reports/profit-and-loss",
                      params={"start_date": TODAY, "end_date": TODAY}).status_code == 200
    assert request_as(client, USERS["owner"], "GET", "/api/expenses", params={"limit": 101}).status_code == 422


def test_expense_after_day_close_is_included_in_approved_repeat_close(expense_env):
    client, db = expense_env
    cash_opening(db, 20000)
    first_close = request_as(client, USERS["cashier"], "POST", "/api/day-close",
        json={"business_date": TODAY, "counted_cash": 20000}, headers={"Idempotency-Key": "close-before-expense"})
    assert first_close.status_code == 201, first_close.text
    expense = post_expense(client, key="after-close", amount=2500)
    assert expense.status_code == 201, expense.text
    assert query(db, "SELECT expected_cash FROM day_close WHERE id=?", (first_close.json()["id"],)) == [(20000,)]
    repeat = request_as(client, USERS["owner"], "POST", "/api/day-close",
        json={"business_date": TODAY, "counted_cash": 17500, "approved_by": USERS["owner"]},
        headers={"Idempotency-Key": "approved-repeat-close"})
    assert repeat.status_code == 201, repeat.text
    assert repeat.json()["expected_cash"] == 17500


def test_locked_period_refuses_post_and_reversal_without_consuming_records(expense_env):
    client, db = expense_env
    cash_opening(db)
    posted = post_expense(client, key="locked-reversal-source", mode="bank")
    assert posted.status_code == 201, posted.text
    before = query(db, "SELECT COUNT(*) FROM journal_entries"), query(db, "SELECT COUNT(*) FROM audit_log"), \
        query(db, "SELECT COUNT(*) FROM idempotency_keys")
    con = sqlite3.connect(db)
    try:
        con.execute("UPDATE settings SET value=? WHERE key='period_locked_through'", (TODAY,))
        con.commit()
    finally:
        con.close()
    failed_post = post_expense(client, key="locked-post", mode="bank")
    failed_reverse = request_as(client, USERS["owner"], "POST",
        f"/api/expenses/{posted.json()['expense_id']}/reversal", json={"reason": "Locked"},
        headers={"Idempotency-Key": "locked-reversal"})
    assert failed_post.status_code == failed_reverse.status_code == 400
    assert (query(db, "SELECT COUNT(*) FROM journal_entries"), query(db, "SELECT COUNT(*) FROM audit_log"),
            query(db, "SELECT COUNT(*) FROM idempotency_keys")) == before


def test_expenses_list_reversal_and_pnl_are_not_written_to_expenses_table(expense_env):
    _client, db = expense_env
    assert query(db, "SELECT COUNT(*) FROM expenses") == [(0,)]
    assert query(db, "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND tbl_name='expenses'")[0][0] >= 1


def test_expense_reversal_on_a_later_day_nets_in_its_own_period(expense_env, monkeypatch):
    client, db = expense_env
    cash_opening(db, 10000)
    posted = post_expense(client, key="cross-period")
    assert posted.status_code == 201
    expense_id = posted.json()["expense_id"]
    import app.services.c6_support as support
    monkeypatch.setattr(support, "now_ist", lambda: "2026-11-22 09:00:00")
    reversed_response = request_as(client, USERS["owner"], "POST", f"/api/expenses/{expense_id}/reversal",
        json={"reason": "Wrong period"}, headers={"Idempotency-Key": "cross-period-reversal"})
    assert reversed_response.status_code == 201, reversed_response.text
    original_period = request_as(client, USERS["owner"], "GET", "/api/reports/profit-and-loss",
        params={"start_date": TODAY, "end_date": TODAY}).json()
    reversal_period = request_as(client, USERS["owner"], "GET", "/api/reports/profit-and-loss",
        params={"start_date": "2026-11-22", "end_date": "2026-11-22"}).json()
    assert original_period["operating_expenses"] == 2500
    assert reversal_period["operating_expenses"] == -2500

