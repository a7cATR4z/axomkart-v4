"""Contract tests for a bank-to-cash drawer transfer (no app implementation yet)."""

import sqlite3

import pytest

from test_c6 import env, journal_of, move, q, snapshot  # first: test_c6 puts backend/ on sys.path
from app.services import c6_support  # noqa: E402


TODAY = "2026-11-24"


@pytest.fixture(autouse=True)
def pin_business_date(monkeypatch):
    # cash_movements and day_close import this same support module.
    monkeypatch.setattr(c6_support, "today_ist", lambda: TODAY)


@pytest.mark.parametrize(("user_id", "memo"), [(1, None), (4, "Till float top-up")])
def test_bank_withdrawal_posts_cash_debit_bank_credit_without_bank_floor_and_audits(env, user_id, memo):
    client, db = env
    bank_before = next(row["net"] for row in client.get("/api/reports/trial-balance").json() if row["code"] == "1010")
    assert bank_before == 0

    response = move(client, "bank_withdrawal", 25_000, user=user_id, memo=memo, k=f"bank-withdrawal-{user_id}")

    assert response.status_code == 201, response.text
    document = response.json()
    assert document["kind"] == "bank_withdrawal"
    assert document["amount"] == 25_000
    assert journal_of(db, "bank_withdrawal", "1") == {
        "1000": (25_000, 0),
        "1010": (0, 25_000),
    }
    bank_after = next(row["net"] for row in client.get("/api/reports/trial-balance").json() if row["code"] == "1010")
    assert bank_after == -25_000  # No bank-balance floor: withdrawal exceeds the booked balance.
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='cash_movement'")[0][0] == 1


def test_bank_withdrawal_idempotency_replays_conflicts_and_distinct_keys_post_once_each(env):
    client, db = env
    first = move(client, "bank_withdrawal", 1_000, user=4, k="withdraw-replay-a")
    replay = move(client, "bank_withdrawal", 1_000, user=4, k="withdraw-replay-a")
    conflict = move(client, "bank_withdrawal", 1_001, user=4, k="withdraw-replay-a")
    second_intent = move(client, "bank_withdrawal", 1_000, user=4, k="withdraw-replay-b")

    assert first.status_code == 201, first.text
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json() == first.json()
    assert conflict.status_code == 409, conflict.text
    assert second_intent.status_code == 201, second_intent.text
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='bank_withdrawal'")[0][0] == 2
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='cash_movement'")[0][0] == 2


@pytest.mark.parametrize(("kind", "amount"), [("bank_withdrawal", 0), ("bank_withdrawal", -1), ("unknown_kind", 1)])
def test_bank_withdrawal_rejects_nonpositive_amounts_and_unknown_kind_without_writes(env, kind, amount):
    client, db = env
    response = move(client, kind, amount, user=4)

    assert response.status_code == 422
    assert q(db, "SELECT COUNT(*) FROM journal_entries")[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='cash_movement'")[0][0] == 0


@pytest.mark.parametrize("user_id", [2, 3])  # IDs refused by the existing bank_deposit role test.
def test_bank_withdrawal_refuses_cashier_and_viewer(env, user_id):
    client, db = env
    response = move(client, "bank_withdrawal", 100, user=user_id)

    assert response.status_code == 403
    assert q(db, "SELECT COUNT(*) FROM journal_entries")[0][0] == 0
    assert q(db, "SELECT COUNT(*) FROM audit_log WHERE action='cash_movement'")[0][0] == 0


@pytest.mark.parametrize("user_id", [5, 6, 99])
def test_bank_withdrawal_refuses_inactive_and_unknown_users_without_writes(env, user_id):
    client, db = env
    before = snapshot(db)

    response = move(client, "bank_withdrawal", 100, user=user_id)

    assert response.status_code == 401
    assert snapshot(db) == before


def test_bank_withdrawal_same_key_with_different_kind_or_user_conflicts_without_writes(env):
    client, db = env
    first = move(client, "bank_withdrawal", 1_000, user=1, k="withdraw-cross-conflict")
    assert first.status_code == 201, first.text
    before = snapshot(db)

    other_kind = move(client, "bank_deposit", 1_000, user=1, k="withdraw-cross-conflict")
    other_user = move(client, "bank_withdrawal", 1_000, user=4, k="withdraw-cross-conflict")

    assert other_kind.status_code == 409, other_kind.text
    assert other_user.status_code == 409, other_user.text
    assert snapshot(db) == before


def test_bank_withdrawal_post_journal_failure_rolls_back_everything(env, monkeypatch):
    import app.services.cash_movements as service

    client, db = env
    before = snapshot(db)
    monkeypatch.setattr(service, "post_journal", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    with pytest.raises(RuntimeError, match="boom"):
        move(client, "bank_withdrawal", 500, user=4, k="withdraw-journal-failure")

    assert snapshot(db) == before


@pytest.mark.parametrize("amount", [1.5, "5", True])
def test_bank_withdrawal_rejects_non_integer_paise_amounts_without_writes(env, amount):
    client, db = env
    before = snapshot(db)

    response = move(client, "bank_withdrawal", amount, user=4)

    assert response.status_code == 422
    assert snapshot(db) == before


def test_bank_withdrawal_rejects_an_extra_request_field_without_writes(env):
    client, db = env
    before = snapshot(db)
    response = client.post("/api/cash-movements", json={
        "kind": "bank_withdrawal", "amount": 100, "extra": "forbidden",
    }, headers={"Idempotency-Key": "withdraw-extra-field"})

    assert response.status_code == 422
    assert snapshot(db) == before


def test_bank_withdrawal_locked_period_does_not_consume_key_or_number(env):
    client, db = env
    with sqlite3.connect(db) as con:
        con.execute("UPDATE settings SET value = ? WHERE key = 'period_locked_through'", (TODAY,))

    key = "withdraw-locked-period-first-number"
    refused = move(client, "bank_withdrawal", 100, user=4, k=key)
    assert refused.status_code == 400 and "locked" in refused.json()["detail"].lower()
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='bank_withdrawal'")[0][0] == 0

    with sqlite3.connect(db) as con:
        con.execute("UPDATE settings SET value = '' WHERE key = 'period_locked_through'")
    accepted = move(client, "bank_withdrawal", 100, user=4, k=key)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["document_no"] == "BW-1"


def test_bank_withdrawal_refuses_a_closed_period_like_bank_deposit(env):
    client, db = env
    with sqlite3.connect(db) as con:
        con.execute("UPDATE settings SET value = ? WHERE key = 'period_locked_through'", (TODAY,))

    deposit = move(client, "bank_deposit", 100, user=4, k="closed-period-deposit")
    withdrawal = move(client, "bank_withdrawal", 100, user=4, k="closed-period-withdrawal")

    assert withdrawal.status_code == deposit.status_code
    if deposit.status_code != 201:
        assert withdrawal.json()["detail"] == deposit.json()["detail"]
    assert q(db, "SELECT COUNT(*) FROM journal_entries")[0][0] == 0


def test_day_close_cash_tracks_withdrawal_deposit_and_owner_drawing_in_preview_and_post(env):
    client, db = env

    def preview(expected):
        response = client.get("/api/day-close/preview", params={"business_date": TODAY, "counted_cash": expected})
        assert response.status_code == 200, response.text
        assert response.json()["expected_cash"] == expected

    pnl_before = client.get("/api/reports/profit-and-loss", params={"start_date": TODAY, "end_date": TODAY})
    assert pnl_before.status_code == 200, pnl_before.text

    withdrawal = move(client, "bank_withdrawal", 10_000, user=4, k="day-close-bank-withdrawal")
    assert withdrawal.status_code == 201, withdrawal.text
    preview(10_000)
    pnl_after_withdrawal = client.get("/api/reports/profit-and-loss", params={"start_date": TODAY, "end_date": TODAY})
    # The report timestamp can cross a second boundary between requests; compare the P&L data itself.
    before_payload, after_payload = pnl_before.json(), pnl_after_withdrawal.json()
    before_payload.pop("generated_at", None)
    after_payload.pop("generated_at", None)
    assert after_payload == before_payload

    deposit = move(client, "bank_deposit", 2_000, user=4, k="day-close-bank-deposit")
    assert deposit.status_code == 201, deposit.text
    preview(8_000)

    drawing = move(client, "owner_drawing", 3_000, user=1, k="day-close-owner-drawing")
    assert drawing.status_code == 201, drawing.text
    preview(5_000)

    closed = client.post("/api/day-close", json={"business_date": TODAY, "counted_cash": 5_000},
                         headers={"Idempotency-Key": "day-close-post-separate-key"})
    assert closed.status_code == 201, closed.text
    assert closed.json()["expected_cash"] == 5_000
    debit, credit = q(db, "SELECT COALESCE(SUM(debit),0), COALESCE(SUM(credit),0) FROM journal_lines")[0]
    assert debit == credit
