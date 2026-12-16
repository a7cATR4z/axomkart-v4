"""C6: daily close, owner drawings and bank deposits, period lock, GST set-off / correction / payment, financial-year close.

Written before the code. Every test uses a throwaway database built from the frozen schema.sql.
Tests that need a fixed calendar (GST months, financial years) set the clock with the `clock` fixture; the day-close and
cash tests use dates relative to today, the same IST clock the app uses.
Ledger figures are seeded with direct SQL journal entries (`post`) so the expected numbers are worked out independently of the app.
"""
import hashlib
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from itertools import count
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.ledger import now_ist  # noqa: E402

SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Viewer','viewer'),(4,'Manager','manager');
INSERT INTO users(id,name,role,active) VALUES (5,'Gone Manager','manager',0),(6,'Gone Owner','owner',0);
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,cost_price,gst_rate_bp) VALUES (4,'SALT','Salt','Pack',2500,2000,0);
"""
NOTE_WORD = "M3"          # every response that depends on a user id says that authentication arrives with M3


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from fastapi.testclient import TestClient

    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "test.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(SEED)
    con.commit()
    con.close()
    test_engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with test_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    test_engine.dispose()


@pytest.fixture()
def clock(monkeypatch):
    """Fix the date the C6 services see as today, e.g. clock('2026-12-05')."""
    import app.services.c6_support as support

    def set_day(day, time="10:00:00"):
        monkeypatch.setattr(support, "now_ist", lambda: f"{day} {time}")

    return set_day


# ---------- helpers ----------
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


def ymd(days: int) -> str:
    return (date.fromisoformat(now_ist()[:10]) + timedelta(days=days)).isoformat()


_je = count(1)
_keys = count(1)


def post(db_path, day, *lines, source_type="seed"):
    """Seed one balanced, posted journal entry straight into SQLite. lines = (account_code, debit, credit)."""
    lines = [ln for ln in lines if ln[1] or ln[2]]
    assert sum(ln[1] for ln in lines) == sum(ln[2] for ln in lines), "test seed must balance"
    n = next(_je)
    con = sqlite3.connect(db_path)
    try:
        eid = con.execute("INSERT INTO journal_entries(journal_no, entry_date, source_type, source_ref, memo) VALUES (?,?,?,?,'seed')",
                          (f"T-{n}", day, source_type, f"T{n}")).lastrowid
        for code, dr, cr in lines:
            con.execute("INSERT INTO journal_lines(entry_id, account_id, debit, credit) VALUES (?, (SELECT id FROM accounts WHERE code=?), ?, ?)",
                        (eid, code, dr, cr))
        con.execute("UPDATE journal_entries SET status='posted' WHERE id=?", (eid,))
        con.commit()
    finally:
        con.close()


def net(db_path, code, upto=None):
    """Independent ledger balance: debit minus credit of posted entries, optionally through a date."""
    sql = ("SELECT COALESCE(SUM(l.debit),0)-COALESCE(SUM(l.credit),0) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
           "JOIN accounts a ON a.id=l.account_id WHERE e.status='posted' AND a.code=?")
    params = [code]
    if upto:
        sql += " AND e.entry_date <= ?"
        params.append(upto)
    return q(db_path, sql, params)[0][0]


def journal_of(db_path, source_type, source_ref):
    rows = q(db_path, "SELECT a.code, SUM(l.debit), SUM(l.credit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                      "JOIN accounts a ON a.id=l.account_id WHERE e.source_type=? AND e.source_ref=? GROUP BY a.code", (source_type, source_ref))
    return {code: (dr, cr) for code, dr, cr in rows}


def assert_books_ok(db_path):
    assert q(db_path, "SELECT COUNT(*) FROM unbalanced_entries") == [(0,)]
    assert q(db_path, "SELECT COUNT(*) FROM journal_entries WHERE status <> 'posted'") == [(0,)]


def snapshot(db_path):
    """Everything a refused or failed posting must leave untouched: rows, document numbers, keys, the lock and the set-off rows."""
    tables = ("journal_entries", "journal_lines", "day_close", "gst_setoffs", "gst_payments", "fy_close", "idempotency_keys", "audit_log")
    counts = tuple(q(db_path, f"SELECT COUNT(*) FROM {t}")[0][0] for t in tables)
    return (counts, tuple(q(db_path, "SELECT document_type, next_number FROM document_sequences ORDER BY document_type")),
            tuple(q(db_path, "SELECT value FROM settings WHERE key='period_locked_through'")),
            tuple(q(db_path, "SELECT * FROM gst_setoffs ORDER BY id")))


def full_snapshot(db_path):
    """Hash every user table, including settings, master data, stock and authentication state."""
    con = sqlite3.connect(db_path)
    try:
        tables = [row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {table: hashlib.sha256(repr(con.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()).encode()).hexdigest()
                for table in tables}
    finally:
        con.close()


def audit(db_path, action):
    import json
    return [(u, ref, json.loads(d), amt) for u, ref, d, amt in
            q(db_path, "SELECT user_id, reference, details, amount FROM audit_log WHERE action=? ORDER BY id", (action,))]


def key():
    return {"Idempotency-Key": f"k-{next(_keys)}"}


# ---------- request helpers ----------
def close(client, counted, day=None, *, closer=2, approver=None, k=None):
    body = {"business_date": day or ymd(0), "counted_cash": counted, "closed_by": closer}
    if approver is not None:
        body["approved_by"] = approver
    return client.post("/api/day-close", json=body, headers={"Idempotency-Key": k or f"k-{next(_keys)}"})


def move(client, kind, amount, *, user=1, memo=None, k=None):
    body = {"kind": kind, "amount": amount, "user_id": user}
    if memo is not None:
        body["memo"] = memo
    return client.post("/api/cash-movements", json=body, headers={"Idempotency-Key": k or f"k-{next(_keys)}"})


def advance(client, day, *, user=1):
    return client.post("/api/period-lock/advance", json={"user_id": user, "locked_through": day})


FIG = dict(igst_credit_used=8000, cgst_credit_used=3000, sgst_credit_used=3000, payable_igst=0, payable_cgst=4000, payable_sgst=4000)


def seed_october(db):
    """October: output CGST 9000, SGST 9000, IGST 4000; input CGST 3000, SGST 3000, IGST 8000 (paise)."""
    post(db, "2026-10-15", ("1000", 62000, 0), ("4000", 0, 40000), ("2100", 0, 9000), ("2101", 0, 9000), ("2102", 0, 4000))
    post(db, "2026-10-20", ("1100", 50000, 0), ("1201", 3000, 0), ("1202", 3000, 0), ("1203", 8000, 0), ("2000", 0, 64000))


def setoff(client, period_end="2026-10-31", *, user=4, k=None, **fig):
    body = {"period_end": period_end, "user_id": user, **{**FIG, **fig}}
    return client.post("/api/gst/setoffs", json=body, headers={"Idempotency-Key": k or f"k-{next(_keys)}"})


def correct(client, period_end="2026-10-31", *, user=4, reason="Accountant revised the return", k=None, **fig):
    body = {"user_id": user, "reason": reason, **{**FIG, **fig}}
    return client.post(f"/api/gst/setoffs/{period_end}/corrections", json=body, headers={"Idempotency-Key": k or f"k-{next(_keys)}"})


def gst_pay(client, amount, mode="bank", *, user=4, challan=None, k=None):
    body = {"user_id": user, "amount": amount, "mode": mode}
    if challan:
        body["challan_reference"] = challan
    return client.post("/api/gst/payments", json=body, headers={"Idempotency-Key": k or f"k-{next(_keys)}"})


def fy_close(client, label="2026-27", *, user=1, k=None, notes=None):
    body = {"fy_label": label, "user_id": user}
    if notes:
        body["notes"] = notes
    return client.post("/api/fy-close", json=body, headers={"Idempotency-Key": k or f"k-{next(_keys)}"})


def seed_year(db):
    """Financial year 2026-27: sales 100000, returns 5000, round-off 200, COGS 60000, rent 10000, cash over 150 (credit)."""
    post(db, "2026-11-10", ("1000", 100000, 0), ("4000", 0, 100000))
    post(db, "2026-12-01", ("4100", 5000, 0), ("1000", 0, 5000))
    post(db, "2027-01-05", ("1000", 200, 0), ("4900", 0, 200))
    post(db, "2027-02-01", ("5000", 60000, 0), ("1100", 0, 60000))
    post(db, "2027-03-31", ("5100", 10000, 0), ("1000", 0, 10000))
    post(db, "2027-03-31", ("1000", 150, 0), ("5800", 0, 150))


# =====================================================================
# Daily close
# =====================================================================
def test_expected_cash_is_the_cash_ledger_through_the_business_date(env):
    client, db = env
    y = ymd(-1)
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    post(db, y, ("1000", 20000, 0), ("4000", 0, 20000))
    post(db, y, ("5100", 3000, 0), ("1000", 0, 3000))
    post(db, y, ("1010", 7000, 0), ("4000", 0, 7000))                 # bank/UPI is not cash
    post(db, ymd(0), ("1000", 9999, 0), ("4000", 0, 9999))           # dated after the business date: not counted
    r = close(client, 117000, y)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["opening_cash"], d["expected_cash"], d["counted_cash"], d["variance"], d["close_no"]) == (100000, 117000, 117000, 0, 1)
    assert d["journal_no"] is None and d["approval_status"] == "not_required"
    assert q(db, "SELECT business_date, close_no, opening_cash, expected_cash, counted_cash, variance, approved_by, closed_by FROM day_close") == [
        (y, 1, 100000, 117000, 117000, 0, None, 2)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='day_close'") == [(0,)]      # nothing to post at zero variance
    assert NOTE_WORD in d["authentication_note"]
    assert_books_ok(db)


def test_cash_over_posts_dr_cash_cr_over_short_and_the_ledger_then_equals_the_count(env):
    client, db = env
    y = ymd(-1)
    post(db, ymd(-3), ("1000", 117000, 0), ("3000", 0, 117000))
    d = close(client, 120000, y).json()
    assert (d["expected_cash"], d["counted_cash"], d["variance"]) == (117000, 120000, 3000)
    assert d["journal_no"] == f"JE-DC-{y}-1" and d["approval_status"] == "not_required"
    assert journal_of(db, "day_close", f"{y}#1") == {"1000": (3000, 0), "5800": (0, 3000)}
    assert q(db, "SELECT entry_date, posted_by, status FROM journal_entries WHERE source_type='day_close'") == [(y, 2, "posted")]
    assert net(db, "1000", y) == 120000
    assert_books_ok(db)


def test_cash_short_posts_dr_over_short_cr_cash(env):
    client, db = env
    y = ymd(-1)
    post(db, ymd(-3), ("1000", 117000, 0), ("3000", 0, 117000))
    d = close(client, 113000, y).json()
    assert d["variance"] == -4000
    assert journal_of(db, "day_close", f"{y}#1") == {"5800": (4000, 0), "1000": (0, 4000)}
    assert net(db, "1000", y) == 113000
    assert_books_ok(db)


def test_variance_above_the_threshold_needs_an_active_owner_or_manager_and_is_recorded_as_verified(env):
    client, db = env
    y = ymd(-1)
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    assert q(db, "SELECT value FROM settings WHERE key='cash_variance_pin_threshold'") == [("5000",)]
    before = snapshot(db)
    r = close(client, 105001, y)                                      # +5001 > 5000
    assert r.status_code == 403 and "approved_by" in r.json()["detail"], r.text
    r = close(client, 94999, y)                                       # -5001: the size counts, not the sign
    assert r.status_code == 403
    for bad in (2, 3):                                                # cashier / viewer cannot approve
        assert close(client, 105001, y, approver=bad).status_code == 403
    for bad in (5, 6, 99):                                            # inactive / unknown approver
        assert close(client, 105001, y, approver=bad).status_code == 400
    assert snapshot(db) == before
    ok = close(client, 105001, y, approver=4)
    assert ok.status_code == 201, ok.text
    d = ok.json()
    assert (d["variance"], d["approved_by"], d["approval_status"]) == (5001, 4, "verified_by_login_or_pin")
    assert NOTE_WORD in d["authentication_note"]
    assert audit(db, "day_close")[0][2]["approval_status"] == "verified_by_login_or_pin"


def test_a_variance_exactly_at_the_threshold_needs_no_approval_in_either_direction(env):
    client, db = env
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    over = close(client, 105000, ymd(-1))                              # +5000 is not strictly greater than 5000
    assert over.status_code == 201 and (over.json()["variance"], over.json()["approval_status"]) == (5000, "not_required")
    short = close(client, 100000, ymd(0))                              # the ledger now holds 105000: -5000
    assert short.status_code == 201 and (short.json()["variance"], short.json()["approval_status"]) == (-5000, "not_required")


def test_an_invalid_threshold_setting_refuses_the_close_instead_of_guessing(env):
    client, db = env
    run(db, "UPDATE settings SET value='abc' WHERE key='cash_variance_pin_threshold'")
    before = snapshot(db)
    r = close(client, 0)
    assert r.status_code == 409 and "cash_variance_pin_threshold" in r.json()["detail"]
    assert snapshot(db) == before


def test_only_an_active_owner_manager_or_cashier_can_close(env):
    client, db = env
    before = snapshot(db)
    assert close(client, 0, closer=3).status_code == 403            # viewer
    assert close(client, 0, closer=5).status_code == 401            # inactive: cannot log in
    assert close(client, 0, closer=99).status_code == 401           # unknown: cannot log in
    assert snapshot(db) == before
    for days, user in ((-3, 1), (-2, 4), (-1, 2)):                  # owner, manager, cashier; dates ascend because of the ordering rule
        assert close(client, 0, ymd(days), closer=user).status_code == 201


def test_closing_the_same_date_again_needs_approval_and_starts_from_the_posted_result(env):
    client, db = env
    y = ymd(-1)
    post(db, ymd(-3), ("1000", 117000, 0), ("3000", 0, 117000))
    assert close(client, 120000, y).status_code == 201                # variance +3000 posted
    before = snapshot(db)
    assert close(client, 120000, y).status_code == 403                # a repeat close has no approver
    assert close(client, 120000, y, approver=2).status_code == 403    # a cashier cannot approve it
    assert snapshot(db) == before
    post(db, y, ("1000", 500, 0), ("4000", 0, 500))                   # a late posting on the same date
    r = close(client, 120500, y, approver=4)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["close_no"], d["opening_cash"], d["expected_cash"], d["variance"], d["approved_by"]) == (2, 117000, 120500, 0, 4)
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='day_close'") == [(1,)]      # the second variance is zero: no journal
    assert d["approval_status"] == "verified_by_login_or_pin"


def test_sale_after_day_close_is_included_in_approved_repeat_close(env, clock, monkeypatch):
    client, db = env
    day = "2026-11-20"
    clock(day, "11:00:00")
    import app.services.billing as billing_service
    monkeypatch.setattr(billing_service, "now_ist", lambda: f"{day} 11:30:00")
    opened = client.post("/api/opening", json={
        "as_of": "2026-11-19", "cash": 117000,
        "lines": [{"item_id": 4, "qty_milli": 1000, "unit_cost": 2000}],
    })
    assert opened.status_code == 201, opened.text

    first = close(client, 117000, day)
    assert first.status_code == 201, first.text
    sale = client.post("/api/bills", json={
        "cashier_id": 2, "lines": [{"item_id": 4, "qty_milli": 1000}],
        "payments": [{"mode": "cash", "amount": 2500}],
    }, headers={"Idempotency-Key": f"c6-day-close-sale-{uuid4()}"})
    assert sale.status_code == 201, sale.text
    assert q(db, "SELECT expected_cash, counted_cash FROM day_close WHERE business_date=? AND close_no=1", (day,)) == [
        (117000, 117000)]

    repeated = close(client, 119500, day, approver=4)
    assert repeated.status_code == 201, repeated.text
    assert (repeated.json()["close_no"], repeated.json()["expected_cash"], repeated.json()["variance"]) == (2, 119500, 0)


def test_an_earlier_date_cannot_be_closed_after_a_later_one(env):
    client, db = env
    assert close(client, 0, ymd(-1)).status_code == 201
    before = snapshot(db)
    r = close(client, 0, ymd(-2))
    assert r.status_code == 409 and "later" in r.json()["detail"].lower()
    assert snapshot(db) == before
    assert close(client, 0, ymd(0)).status_code == 201                 # a later date is fine


def test_date_rules(env):
    client, db = env
    before = snapshot(db)
    assert close(client, 0, ymd(1)).status_code == 400                # tomorrow
    assert close(client, 0, "2026-02-30").status_code == 422          # not a real date
    assert close(client, 0, "26-11-01").status_code == 422
    assert snapshot(db) == before
    assert close(client, 0, ymd(0)).status_code == 201                # today is allowed


def test_a_locked_date_cannot_be_closed_even_with_zero_variance(env):
    client, db = env
    run(db, "UPDATE settings SET value=? WHERE key='period_locked_through'", (ymd(-1),))
    before = snapshot(db)
    r = close(client, 0, ymd(-1))                                      # zero variance: no journal, so only the service check can refuse
    assert r.status_code == 400 and "locked" in r.json()["detail"].lower()
    post_ = close(client, 100, ymd(-2))
    assert post_.status_code == 400
    assert snapshot(db) == before
    assert close(client, 0, ymd(0)).status_code == 201


@pytest.mark.parametrize("bad", [-1, 1.5, "100", True, None, 10**12])
def test_counted_cash_validation(env, bad):
    client, db = env
    before = snapshot(db)
    r = client.post("/api/day-close", json={"business_date": ymd(0), "counted_cash": bad, "closed_by": 2}, headers=key())
    assert r.status_code == 422
    assert snapshot(db) == before


def test_day_close_idempotency(env):
    client, db = env
    post(db, ymd(-3), ("1000", 117000, 0), ("3000", 0, 117000))
    first = close(client, 120000, ymd(-1), k="close-1")
    again = close(client, 120000, ymd(-1), k="close-1")
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json() and again.headers.get("Idempotent-Replay") == "true"
    assert q(db, "SELECT COUNT(*) FROM day_close") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='day_close'") == [(1,)]
    assert q(db, "SELECT idempotency_key, endpoint, length(request_hash) FROM idempotency_keys") == [("close-1", "POST /api/day-close", 64)]
    before = snapshot(db)
    for other in (dict(counted=120001), dict(counted=120000, closer=4), dict(counted=120000, day=ymd(0))):
        r = close(client, other["counted"], other.get("day", ymd(-1)), closer=other.get("closer", 2), k="close-1")
        assert r.status_code == 409 and "different request" in r.json()["detail"].lower(), r.text
    assert snapshot(db) == before
    body = {"business_date": ymd(0), "counted_cash": 0, "closed_by": 2}
    assert client.post("/api/day-close", json=body).status_code == 422                     # a key is required
    assert client.post("/api/day-close", json=body, headers={"Idempotency-Key": " "}).status_code == 422
    assert client.post("/api/day-close", json=body, headers={"Idempotency-Key": "x" * 201}).status_code == 422
    assert snapshot(db) == before


def test_a_new_key_for_the_same_date_is_a_repeat_close_and_needs_approval(env):
    client, db = env
    assert close(client, 0, ymd(-1), k="a").status_code == 201
    assert close(client, 0, ymd(-1), k="b").status_code == 403


def test_day_close_failure_after_the_row_is_written_rolls_everything_back(env, monkeypatch):
    client, db = env
    post(db, ymd(-3), ("1000", 117000, 0), ("3000", 0, 117000))
    import app.services.day_close as service

    def boom(*args, **kwargs):
        raise RuntimeError("journal could not be posted")

    monkeypatch.setattr(service, "post_journal", boom)
    before = snapshot(db)
    with pytest.raises(RuntimeError):
        close(client, 120000, ymd(-1))
    assert snapshot(db) == before
    monkeypatch.undo()
    assert close(client, 120000, ymd(-1)).status_code == 201


def test_two_simultaneous_closes_with_one_key_post_once(env):
    client, db = env
    post(db, ymd(-3), ("1000", 117000, 0), ("3000", 0, 117000))
    from app.db.engine import build_engine
    from app.services import day_close as service
    from app.services.db import Db

    engine = build_engine(f"sqlite:///{db.as_posix()}")
    body = {"business_date": ymd(-1), "counted_cash": 120000, "closed_by": 2, "approved_by": None}

    def attempt(_n):
        with engine.connect() as conn:
            return service.close_day(Db(conn), body, "same-key")[1]

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            replays = sorted(pool.map(attempt, range(2)))
    finally:
        engine.dispose()
    assert replays == [False, True]
    assert q(db, "SELECT COUNT(*) FROM day_close") == [(1,)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='day_close'") == [(1,)]
    assert_books_ok(db)


def test_day_close_can_be_read_back_and_never_edited(env):
    client, db = env
    post(db, ymd(-3), ("1000", 117000, 0), ("3000", 0, 117000))
    first = close(client, 120000, ymd(-1)).json()
    assert client.get(f"/api/day-close/{first['id']}").json() == first
    assert [row["id"] for row in client.get("/api/day-close", params={"business_date": ymd(-1)}).json()] == [first["id"]]
    assert client.get("/api/day-close", params={"business_date": ymd(-5)}).json() == []
    assert client.get("/api/day-close/99").status_code == 404
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)(f"/api/day-close/{first['id']}").status_code == 405
    con = sqlite3.connect(db)
    try:
        for sql in ("UPDATE day_close SET counted_cash=1", "DELETE FROM day_close"):
            with pytest.raises(sqlite3.DatabaseError):
                con.execute(sql)
    finally:
        con.close()


# =====================================================================
# Owner drawings and bank deposits (so they are never counted as cash variance)
# =====================================================================
def test_owner_drawing_posts_dr_drawings_cr_cash(env):
    client, db = env
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    r = move(client, "owner_drawing", 20000, memo="Household")
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["document_no"], d["kind"], d["amount"], d["entry_date"], d["user_id"]) == ("OD-1", "owner_drawing", 20000, ymd(0), 1)
    assert "Household" in d["memo"] and NOTE_WORD in d["authentication_note"]
    assert journal_of(db, "owner_drawing", "1") == {"3200": (20000, 0), "1000": (0, 20000)}
    assert net(db, "1000") == 80000
    assert audit(db, "cash_movement")[0][2]["document_no"] == "OD-1"
    assert_books_ok(db)


def test_bank_deposit_posts_dr_bank_cr_cash(env):
    client, db = env
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    d = move(client, "bank_deposit", 30000, user=4).json()
    assert (d["document_no"], d["amount"]) == ("BD-1", 30000)
    assert journal_of(db, "bank_deposit", "1") == {"1010": (30000, 0), "1000": (0, 30000)}
    assert net(db, "1000") == 70000 and net(db, "1010") == 30000
    assert_books_ok(db)


def test_cash_movement_roles(env):
    client, db = env
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    before = snapshot(db)
    for user in (2, 3, 4):                                            # drawings: owner only
        assert move(client, "owner_drawing", 100, user=user).status_code == 403
    for user in (2, 3):                                               # deposits: owner or manager
        assert move(client, "bank_deposit", 100, user=user).status_code == 403
    for user in (5, 6, 99):                                           # inactive / unknown: cannot log in
        assert move(client, "bank_deposit", 100, user=user).status_code == 401
    assert snapshot(db) == before
    assert move(client, "bank_deposit", 100, user=4).status_code == 201
    assert move(client, "bank_deposit", 100, user=1).status_code == 201


def test_a_movement_cannot_take_more_cash_than_the_ledger_holds_and_nothing_is_saved(env):
    client, db = env
    post(db, ymd(-3), ("1000", 5000, 0), ("3000", 0, 5000))
    before = snapshot(db)
    r = move(client, "owner_drawing", 5001)
    assert r.status_code == 400 and "cash" in r.json()["detail"].lower()
    assert snapshot(db) == before
    assert move(client, "owner_drawing", 5000).status_code == 201


@pytest.mark.parametrize("body", [{"kind": "owner_drawing", "amount": 0}, {"kind": "owner_drawing", "amount": -5},
                                  {"kind": "owner_drawing", "amount": 1.5}, {"kind": "owner_drawing", "amount": "5"},
                                  {"kind": "owner_drawing", "amount": True}, {"kind": "gift", "amount": 5},
                                  {"kind": "bank_deposit", "amount": 5, "extra": 1}])
def test_cash_movement_validation(env, body):
    client, db = env
    post(db, ymd(-3), ("1000", 5000, 0), ("3000", 0, 5000))
    before = snapshot(db)
    assert client.post("/api/cash-movements", json={"user_id": 1, **body}, headers=key()).status_code == 422
    assert snapshot(db) == before


def test_a_locked_period_refuses_a_movement_and_does_not_use_up_the_number(env):
    client, db = env
    post(db, ymd(-3), ("1000", 5000, 0), ("3000", 0, 5000))
    run(db, "UPDATE settings SET value=? WHERE key='period_locked_through'", (ymd(0),))
    before = snapshot(db)
    r = move(client, "owner_drawing", 100)
    assert r.status_code == 400 and "locked" in r.json()["detail"].lower()
    assert snapshot(db) == before
    run(db, "UPDATE settings SET value='' WHERE key='period_locked_through'")
    assert move(client, "owner_drawing", 100).json()["document_no"] == "OD-1"


def test_cash_movement_idempotency_and_rollback(env, monkeypatch):
    client, db = env
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    first = move(client, "owner_drawing", 1000, k="d-1")
    again = move(client, "owner_drawing", 1000, k="d-1")
    assert (first.status_code, again.status_code) == (201, 200) and again.json() == first.json()
    assert again.headers.get("Idempotent-Replay") == "true"
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='owner_drawing'") == [(1,)]
    before = snapshot(db)
    assert move(client, "owner_drawing", 2000, k="d-1").status_code == 409
    assert move(client, "bank_deposit", 1000, k="d-1").status_code == 409
    assert move(client, "owner_drawing", 1000, user=4, k="d-1").status_code == 409
    assert snapshot(db) == before
    assert client.post("/api/cash-movements", json={"kind": "owner_drawing", "amount": 5, "user_id": 1}).status_code == 422
    import app.services.cash_movements as service
    monkeypatch.setattr(service, "post_journal", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        move(client, "bank_deposit", 500)
    assert snapshot(db) == before


def test_cash_movements_can_be_listed_and_read_and_are_never_edited(env):
    client, db = env
    post(db, ymd(-3), ("1000", 100000, 0), ("3000", 0, 100000))
    move(client, "owner_drawing", 1000)
    move(client, "bank_deposit", 2000, user=4)
    move(client, "owner_drawing", 3000)
    assert [d["document_no"] for d in client.get("/api/cash-movements").json()] == ["OD-2", "BD-1", "OD-1"]
    assert client.get("/api/cash-movements/BD-1").json()["amount"] == 2000
    for bad in ("OD-9", "XX-1", "OD-x"):
        assert client.get(f"/api/cash-movements/{bad}").status_code == 404
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)("/api/cash-movements/OD-1").status_code == 405


def test_drawings_and_deposits_are_not_cash_variance_and_real_flows_feed_expected_cash(env):
    """Opening, purchase-free stock, a real cash sale and a real cash supplier payment, then a drawing and a deposit."""
    client, db = env
    r = client.post("/api/opening", json={"as_of": ymd(-30), "user_id": 1, "cash": 500000,
                                          "lines": [{"item_id": 4, "qty_milli": 5000, "unit_cost": 2000}]})
    assert r.status_code == 201, r.text
    sale = client.post("/api/bills", json={"cashier_id": 2, "lines": [{"item_id": 4, "qty_milli": 1000}],
                                           "payments": [{"mode": "cash", "amount": 2500}]},
                       headers={"Idempotency-Key": f"c6-real-cash-sale-{uuid4()}"})
    assert sale.status_code == 201, sale.text
    pay = client.post("/api/supplier-payments", json={"supplier_id": 1, "amount": 4000, "mode": "cash", "cashier_id": 2},
                      headers={"Idempotency-Key": "day-close-cash-supplier-payment"})
    assert pay.status_code == 201, pay.text
    assert move(client, "owner_drawing", 10000).status_code == 201
    assert move(client, "bank_deposit", 20000, user=4).status_code == 201
    expected = 500000 + 2500 - 4000 - 10000 - 20000                    # worked out by hand, not from the ledger
    wrong = close(client, 500000 + 2500 - 4000, k="w1")                # a count that ignores the drawing and the deposit
    assert wrong.status_code == 403                                    # +30000 over: it would have needed approval and posted a variance
    d = close(client, expected).json()
    assert (d["expected_cash"], d["variance"], d["journal_no"]) == (expected, 0, None)
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='day_close'") == [(0,)]
    assert_books_ok(db)


def test_a_cash_gst_payment_lowers_expected_cash_through_the_ledger(env, clock):
    client, db = env
    post(db, "2026-10-01", ("1000", 100000, 0), ("3000", 0, 100000))
    post(db, "2026-10-05", ("5100", 9000, 0), ("2200", 0, 9000))
    clock("2026-10-20")
    assert gst_pay(client, 4000, "cash").status_code == 201
    d = close(client, 96000, "2026-10-20").json()
    assert (d["opening_cash"], d["expected_cash"], d["variance"]) == (100000, 96000, 0)


# =====================================================================
# Period lock
# =====================================================================
def test_the_lock_advances_forward_only_and_is_audit_logged(env, clock):
    client, db = env
    clock("2026-11-20")
    assert client.get("/api/period-lock").json()["locked_through"] is None
    r = advance(client, "2026-11-10", user=4)
    assert r.status_code == 200, r.text
    assert (r.json()["locked_through"], r.json()["changed"]) == ("2026-11-10", True) and NOTE_WORD in r.json()["authentication_note"]
    assert q(db, "SELECT value FROM settings WHERE key='period_locked_through'") == [("2026-11-10",)]
    assert client.get("/api/period-lock").json()["locked_through"] == "2026-11-10"
    assert audit(db, "period_lock_advance")[0][:2] == (4, "2026-11-10")
    before = snapshot(db)
    same = advance(client, "2026-11-10")
    assert same.status_code == 200 and same.json()["changed"] is False
    assert snapshot(db) == before                                      # a no-op is not logged
    back = advance(client, "2026-11-05")
    assert back.status_code == 409 and "m3" in back.json()["detail"].lower()
    assert advance(client, "2026-11-20").status_code == 400            # today: not before today
    assert advance(client, "2026-12-01").status_code == 400
    assert advance(client, "2026-02-30").status_code == 422
    assert advance(client, "2026-11-12", user=2).status_code == 403
    assert advance(client, "2026-11-12", user=3).status_code == 403
    assert advance(client, "2026-11-12", user=5).status_code == 401   # inactive: cannot log in
    assert snapshot(db) == before
    assert advance(client, "2026-11-15", user=1).json()["locked_through"] == "2026-11-15"


def test_there_is_no_reopen_route_in_c6(env):
    client, db = env
    for method, path in (("post", "/api/period-lock/reopen"), ("put", "/api/period-lock"), ("delete", "/api/period-lock"),
                         ("patch", "/api/period-lock"), ("post", "/api/period-lock/unlock"), ("post", "/api/period-lock")):
        assert client.request(method.upper(), path, json={"user_id": 1, "locked_through": ""}).status_code in (404, 405), (method, path)
    assert q(db, "SELECT value FROM settings WHERE key='period_locked_through'") == [("",)]


def test_a_lock_blocks_posting_into_the_locked_days(env, clock):
    client, db = env
    clock("2026-11-20")
    assert advance(client, "2026-11-10").status_code == 200
    assert close(client, 0, "2026-11-10").status_code == 400
    assert close(client, 0, "2026-11-11").status_code == 201
    with pytest.raises(sqlite3.DatabaseError):                         # the database trigger still refuses a journal in the locked period
        post(db, "2026-11-09", ("1000", 1, 0), ("4000", 0, 1))


def test_a_draft_purchase_dated_inside_the_range_blocks_the_lock_until_it_is_dealt_with(env, clock):
    client, db = env
    clock("2026-11-20")
    draft = client.post("/api/purchases", json={"supplier_id": 1, "bill_no": "D1", "bill_date": "2026-11-05", "supply_type": "intra",
                                                "payment_mode": "cash", "lines": [{"item_id": 4, "qty_milli": 1000, "unit_cost": 2000}]})
    assert draft.status_code == 201, draft.text
    before = snapshot(db)
    r = advance(client, "2026-11-10")
    assert r.status_code == 409 and "draft" in r.json()["detail"].lower()
    assert snapshot(db) == before
    assert advance(client, "2026-11-04").status_code == 200            # dated after the lock: not in range
    assert client.delete(f"/api/purchases/{draft.json()['id']}").status_code in (200, 204)
    assert advance(client, "2026-11-10").status_code == 200


def test_the_lock_cannot_pass_the_end_of_a_financial_year_that_still_has_to_be_closed(env, clock):
    client, db = env
    seed_year(db)
    clock("2027-04-10")
    r = advance(client, "2027-04-05")
    assert r.status_code == 409 and "financial year" in r.json()["detail"].lower() and "2027-03-31" in r.json()["detail"]
    assert advance(client, "2027-03-30").status_code == 200            # before the year end is fine
    assert fy_close(client).status_code == 201                         # and the close is still possible, then it locks itself
    assert q(db, "SELECT value FROM settings WHERE key='period_locked_through'") == [("2027-03-31",)]
    assert advance(client, "2027-04-05").status_code == 200


def test_an_empty_year_does_not_stop_the_lock(env, clock):
    client, db = env
    post(db, "2026-11-10", ("1000", 100, 0), ("4000", 0, 100))
    clock("2026-12-20")
    assert advance(client, "2026-12-10").status_code == 200            # FY 2025-26 ended 2026-03-31 with nothing to close


# =====================================================================
# GST set-off
# =====================================================================
def test_setoff_posts_a_balanced_journal_from_the_entered_figures(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    r = setoff(client)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["period_end"], d["igst_credit_used"], d["cgst_credit_used"], d["sgst_credit_used"]) == ("2026-10-31", 8000, 3000, 3000)
    assert (d["payable_igst"], d["payable_cgst"], d["payable_sgst"], d["created_by"]) == (0, 4000, 4000, 4)
    assert d["output_cleared"] == {"cgst": 9000, "sgst": 9000, "igst": 4000} and d["corrections"] == 0
    assert journal_of(db, "gst_setoff", "2026-10-31") == {"2100": (9000, 0), "2101": (9000, 0), "2102": (4000, 0),
                                                         "1201": (0, 3000), "1202": (0, 3000), "1203": (0, 8000), "2200": (0, 8000)}
    assert q(db, "SELECT entry_date, posted_by, status FROM journal_entries WHERE source_type='gst_setoff'") == [("2026-10-31", 4, "posted")]
    assert [net(db, c) for c in ("2100", "2101", "2102", "1201", "1202", "1203")] == [0] * 6
    assert net(db, "2200") == -8000
    row = q(db, "SELECT period_end, igst_credit_used, cgst_credit_used, sgst_credit_used, payable_igst, payable_cgst, payable_sgst, "
                "created_by, journal_entry_id FROM gst_setoffs")
    assert row == [("2026-10-31", 8000, 3000, 3000, 0, 4000, 4000, 4, d["journal_entry_id"])]
    assert audit(db, "gst_setoff")[0][:2] == (4, "2026-10-31")
    assert NOTE_WORD in d["authentication_note"]
    assert_books_ok(db)


def test_each_month_clears_only_its_own_liability_and_unused_credit_carries_forward(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    assert setoff(client, cgst_credit_used=2000, payable_cgst=5000).status_code == 201     # 1000 CGST credit left over
    assert net(db, "1201") == 1000
    post(db, "2026-11-12", ("1000", 12000, 0), ("4000", 0, 10000), ("2100", 0, 1000), ("2101", 0, 1000))
    r = setoff(client, "2026-11-30", igst_credit_used=0, cgst_credit_used=1000, sgst_credit_used=0,
               payable_igst=0, payable_cgst=0, payable_sgst=1000)
    assert r.status_code == 201, r.text
    assert r.json()["output_cleared"] == {"cgst": 1000, "sgst": 1000, "igst": 0}
    assert journal_of(db, "gst_setoff", "2026-11-30") == {"2100": (1000, 0), "2101": (1000, 0), "1201": (0, 1000), "2200": (0, 1000)}
    assert net(db, "1201") == 0 and net(db, "2200") == -(9000 + 1000)
    assert_books_ok(db)


@pytest.mark.parametrize("override, word", [
    (dict(payable_sgst=3999), "equal"),                                       # figures do not tie to the ledger output
    (dict(cgst_credit_used=3001, payable_cgst=3999), "credit"),               # more CGST credit than the books hold
    (dict(payable_igst=4001, payable_cgst=3999), "payable"),                  # cash payable in a head above that head's output
    (dict(igst_credit_used=8001, payable_cgst=3999), "credit"),
])
def test_figures_that_do_not_tie_to_the_ledger_are_refused_and_nothing_is_saved(env, clock, override, word):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    before = snapshot(db)
    r = setoff(client, **override)
    assert r.status_code == 409 and word in r.json()["detail"].lower(), r.text
    assert snapshot(db) == before
    assert setoff(client).status_code == 201                                 # the failed attempts did not use anything up


def test_the_mismatch_message_shows_the_ledger_figures(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    detail = setoff(client, payable_sgst=3000).json()["detail"]
    assert "22000" in detail and "21000" in detail


def test_nothing_to_set_off_is_refused(env, clock):
    client, db = env
    clock("2026-12-05")
    zero = dict(igst_credit_used=0, cgst_credit_used=0, sgst_credit_used=0, payable_igst=0, payable_cgst=0, payable_sgst=0)
    before = snapshot(db)
    r = setoff(client, **zero)
    assert r.status_code == 409 and "nothing" in r.json()["detail"].lower()
    assert snapshot(db) == before


def test_a_net_debit_output_head_is_refused_not_guessed(env, clock):
    client, db = env
    clock("2026-12-05")
    post(db, "2026-10-10", ("2100", 500, 0), ("1000", 0, 500))               # returns exceed sales: output CGST is a net debit
    zero = dict(igst_credit_used=0, cgst_credit_used=0, sgst_credit_used=0, payable_igst=0, payable_cgst=0, payable_sgst=0)
    before = snapshot(db)
    r = setoff(client, **zero)
    assert r.status_code == 409 and "negative" in r.json()["detail"].lower()
    assert snapshot(db) == before


def test_period_end_rules(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    before = snapshot(db)
    assert setoff(client, "2026-10-30").status_code == 422                   # not a month end
    assert setoff(client, "2026-02-30").status_code == 422
    assert setoff(client, "2026-12-31").status_code == 400                   # month not over yet
    run(db, "UPDATE settings SET value='2026-10-31' WHERE key='period_locked_through'")
    assert setoff(client).status_code == 400                                 # locked
    run(db, "UPDATE settings SET value='' WHERE key='period_locked_through'")
    assert snapshot(db) == before
    assert setoff(client).status_code == 201
    again = setoff(client)
    assert again.status_code == 409 and "correction" in again.json()["detail"].lower()
    older = setoff(client, "2026-09-30")
    assert older.status_code == 409 and "later" in older.json()["detail"].lower()


def test_setoff_roles_and_validation(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    before = snapshot(db)
    for user in (2, 3):
        assert setoff(client, user=user).status_code == 403
    for user in (5, 6, 99):                                           # inactive / unknown: cannot log in
        assert setoff(client, user=user).status_code == 401
    for bad in (-1, 1.5, "5", True, None):
        assert setoff(client, payable_cgst=bad).status_code == 422
    r = client.post("/api/gst/setoffs", json={"period_end": "2026-10-31", "user_id": 4, **FIG, "extra": 1}, headers=key())
    assert r.status_code == 422
    assert snapshot(db) == before
    assert setoff(client, user=1).status_code == 201


def test_setoff_idempotency_and_rollback(env, clock, monkeypatch):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    import app.services.gst as service
    real = service.post_journal

    def after_post(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("failed after the journal was written")

    before = snapshot(db)
    monkeypatch.setattr(service, "post_journal", after_post)
    with pytest.raises(RuntimeError):
        setoff(client, k="s-1")
    assert snapshot(db) == before
    monkeypatch.undo()
    clock("2026-12-05")
    first = setoff(client, k="s-1")
    again = setoff(client, k="s-1")
    assert (first.status_code, again.status_code) == (201, 200) and again.json() == first.json()
    assert q(db, "SELECT COUNT(*) FROM gst_setoffs") == [(1,)] and q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='gst_setoff'") == [(1,)]
    after = snapshot(db)
    assert setoff(client, k="s-1", payable_sgst=3999, payable_cgst=4001).status_code == 409
    assert setoff(client, k="s-1", user=1).status_code == 409
    assert snapshot(db) == after
    assert client.post("/api/gst/setoffs", json={"period_end": "2026-10-31", "user_id": 4, **FIG}).status_code == 422


def test_setoffs_can_be_read_and_have_no_edit_or_delete_route(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    created = setoff(client).json()
    assert client.get("/api/gst/setoffs/2026-10-31").json() == created
    assert [row["period_end"] for row in client.get("/api/gst/setoffs").json()] == ["2026-10-31"]
    assert client.get("/api/gst/setoffs/2026-09-30").status_code == 404
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)("/api/gst/setoffs/2026-10-31").status_code == 405


# =====================================================================
# GST set-off correction (reverse and replace)
# =====================================================================
NEW = dict(cgst_credit_used=2000, payable_cgst=5000)        # accountant keeps 1000 CGST credit and pays 1000 more


def test_a_correction_reverses_the_old_journal_posts_a_replacement_and_logs_it(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    original = setoff(client).json()
    r = correct(client, **NEW)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["period_end"], d["correction_no"], d["reason"]) == ("2026-10-31", 1, "Accountant revised the return")
    assert d["previous"] == {k: FIG[k] for k in FIG} and d["reversed_journal_no"] == original["journal_no"]
    assert d["setoff"]["cgst_credit_used"] == 2000 and d["setoff"]["payable_cgst"] == 5000 and d["setoff"]["corrections"] == 1
    assert NOTE_WORD in d["authentication_note"]
    # the original journal is untouched and is reversed line for line
    orig = journal_of(db, "gst_setoff", "2026-10-31")
    assert orig == {"2100": (9000, 0), "2101": (9000, 0), "2102": (4000, 0), "1201": (0, 3000), "1202": (0, 3000), "1203": (0, 8000), "2200": (0, 8000)}
    assert journal_of(db, "gst_setoff_reversal", "2026-10-31#1") == {"2100": (0, 9000), "2101": (0, 9000), "2102": (0, 4000),
                                                                      "1201": (3000, 0), "1202": (3000, 0), "1203": (8000, 0), "2200": (8000, 0)}
    assert q(db, "SELECT COUNT(*) FROM journal_entries r JOIN journal_entries o ON o.id=r.reverses_entry_id "
                 "WHERE r.source_type='gst_setoff_reversal' AND o.journal_no=?", (original["journal_no"],)) == [(1,)]
    assert journal_of(db, "gst_setoff", "2026-10-31#1") == {"2100": (9000, 0), "2101": (9000, 0), "2102": (4000, 0),
                                                           "1201": (0, 2000), "1202": (0, 3000), "1203": (0, 8000), "2200": (0, 9000)}
    assert q(db, "SELECT entry_date FROM journal_entries WHERE source_type IN ('gst_setoff','gst_setoff_reversal')") == [("2026-10-31",)] * 3
    # net ledger result equals a fresh set-off with the corrected figures
    assert (net(db, "1201"), net(db, "1202"), net(db, "1203"), net(db, "2200")) == (1000, 0, 0, -9000)
    assert [net(db, c) for c in ("2100", "2101", "2102")] == [0, 0, 0]
    row = q(db, "SELECT cgst_credit_used, payable_cgst, journal_entry_id, created_by FROM gst_setoffs")
    assert row[0][:2] == (2000, 5000) and row[0][2] != original["journal_entry_id"] and row[0][3] == 4
    entry = audit(db, "gst_setoff_correction")
    assert len(entry) == 1 and entry[0][:2] == (4, "2026-10-31#1")
    assert entry[0][2]["reason"] == "Accountant revised the return" and entry[0][2]["previous"]["payable_cgst"] == 4000
    assert entry[0][2]["setoff"]["payable_cgst"] == 5000
    assert_books_ok(db)


def test_a_second_correction_reverses_the_replacement_and_numbers_continue(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    assert correct(client, **NEW).status_code == 201
    r = correct(client, reason="Second revision")                     # back to the original figures
    assert r.status_code == 201, r.text
    assert (r.json()["correction_no"], r.json()["setoff"]["corrections"]) == (2, 2)
    assert r.json()["previous"]["cgst_credit_used"] == 2000
    assert journal_of(db, "gst_setoff_reversal", "2026-10-31#2")["2200"] == (9000, 0)
    assert (net(db, "1201"), net(db, "2200")) == (0, -8000)
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE reverses_entry_id IS NOT NULL") == [(2,)]
    assert_books_ok(db)


def test_a_bad_correction_rolls_the_reversal_back_too(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    before = snapshot(db)
    for bad in (dict(payable_sgst=3999), dict(cgst_credit_used=3001, payable_cgst=3999), dict(payable_igst=4001, payable_cgst=3999)):
        r = correct(client, **bad)
        assert r.status_code == 409, r.text
        assert snapshot(db) == before                                  # the reversal posted first is gone as well
    assert net(db, "2200") == -8000


def test_a_correction_must_change_something_and_needs_a_reason(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    before = snapshot(db)
    assert correct(client).status_code == 409                          # same figures as now
    for reason in ("", "   ", None):
        body = {"user_id": 4, **FIG, **NEW}
        if reason is not None:
            body["reason"] = reason
        assert client.post("/api/gst/setoffs/2026-10-31/corrections", json=body, headers=key()).status_code == 422
    assert snapshot(db) == before


def test_correction_roles_and_unknown_period(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    before = snapshot(db)
    for user in (2, 3):
        assert correct(client, user=user, **NEW).status_code == 403
    for user in (5, 99):                                              # inactive / unknown: cannot log in
        assert correct(client, user=user, **NEW).status_code == 401
    assert correct(client, "2026-09-30", **NEW).status_code == 404
    assert snapshot(db) == before
    assert correct(client, user=1, **NEW).status_code == 201


def test_only_the_latest_set_off_can_be_corrected(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    assert setoff(client).status_code == 201
    post(db, "2026-11-12", ("1000", 12000, 0), ("4000", 0, 10000), ("2100", 0, 1000), ("2101", 0, 1000))
    post(db, "2026-11-14", ("1100", 300, 0), ("1201", 300, 0), ("2000", 0, 600))
    nov = dict(igst_credit_used=0, cgst_credit_used=0, sgst_credit_used=0, payable_igst=0, payable_cgst=1000, payable_sgst=1000)
    assert setoff(client, "2026-11-30", **nov).status_code == 201
    before = snapshot(db)
    r = correct(client, "2026-10-31", **NEW)
    assert r.status_code == 409 and "latest" in r.json()["detail"].lower()
    assert snapshot(db) == before
    fixed = correct(client, "2026-11-30", **{**nov, "cgst_credit_used": 300, "payable_cgst": 700})
    assert fixed.status_code == 201, fixed.text
    assert (net(db, "1201"), net(db, "2200")) == (0, -(8000 + 1700))


def test_a_locked_period_cannot_be_corrected_and_there_is_no_reopen(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    assert advance(client, "2026-10-31").status_code == 200
    before = snapshot(db)
    r = correct(client, **NEW)
    assert r.status_code == 400 and "locked" in r.json()["detail"].lower()
    assert snapshot(db) == before


def test_a_correction_that_raises_the_payable_after_it_was_paid_is_allowed(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)                                                     # 8000 payable
    assert gst_pay(client, 8000).status_code == 201                    # fully paid
    assert correct(client, **NEW).status_code == 201                   # payable rises to 9000
    assert net(db, "2200") == -1000
    assert_books_ok(db)


def test_a_correction_cannot_leave_less_payable_than_was_already_paid(env, clock):
    client, db = env
    seed_october(db)
    post(db, "2026-10-25", ("1100", 3000, 0), ("1201", 1000, 0), ("1202", 1000, 0), ("2000", 0, 5000))     # 1000 spare credit each
    clock("2026-12-05")
    assert setoff(client).status_code == 201                           # 8000 payable
    assert gst_pay(client, 8000).status_code == 201
    before = snapshot(db)
    r = correct(client, igst_credit_used=8000, cgst_credit_used=4000, sgst_credit_used=4000, payable_igst=0, payable_cgst=3000, payable_sgst=3000)
    assert r.status_code == 409 and "paid" in r.json()["detail"].lower(), r.text      # would leave 6000 payable against 8000 paid
    assert snapshot(db) == before


def test_correction_idempotency_and_rollback_after_the_replacement(env, clock, monkeypatch):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    import app.services.gst as service
    real, calls = service.post_journal, []

    def flaky(*args, **kwargs):
        calls.append(1)
        result = real(*args, **kwargs)
        if len(calls) == 2:
            raise RuntimeError("failed after the replacement journal")
        return result

    before = snapshot(db)
    monkeypatch.setattr(service, "post_journal", flaky)
    with pytest.raises(RuntimeError):
        correct(client, k="c-1", **NEW)
    assert len(calls) == 2 and snapshot(db) == before
    monkeypatch.undo()
    clock("2026-12-05")
    first = correct(client, k="c-1", **NEW)
    again = correct(client, k="c-1", **NEW)
    assert (first.status_code, again.status_code) == (201, 200) and again.json() == first.json()
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE reverses_entry_id IS NOT NULL") == [(1,)]
    after = snapshot(db)
    assert correct(client, k="c-1", reason="other", **NEW).status_code == 409
    assert correct(client, k="c-1", user=1, **NEW).status_code == 409
    assert snapshot(db) == after
    assert client.post("/api/gst/setoffs/2026-10-31/corrections", json={"user_id": 4, "reason": "x", **FIG}).status_code == 422


def test_the_same_key_cannot_be_reused_across_endpoints(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    assert setoff(client, k="shared").status_code == 201
    assert correct(client, k="shared", **NEW).status_code == 409


@pytest.mark.parametrize("operation", ("setoff", "correction", "payment"))
@pytest.mark.parametrize("attestation", ("unresolved", "missing", "forged", "garbage", "verified_memo_mismatch"))
def test_c6_gst_writes_fail_closed_without_changing_any_table(env, clock, operation, attestation):
    client, db = env
    verified = attestation == "verified_memo_mismatch"
    opening_body = {"as_of": "2026-10-01", "cash": 100}
    if verified:
        opening_body["gst_opening"] = {"status": "verified", "input_cgst": 0, "input_sgst": 0, "input_igst": 0,
                                        "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0}
    opening = client.post("/api/opening", json=opening_body)
    assert opening.status_code == 201, opening.text
    if attestation in ("forged", "garbage"):
        value = "verified" if attestation == "forged" else "garbage"
        run(db, "UPDATE settings SET value=? WHERE key='gst_opening_status'", (value,))
    elif attestation == "missing":
        run(db, "DELETE FROM settings WHERE key='gst_opening_status'")
    elif attestation == "verified_memo_mismatch":
        run(db, "UPDATE settings SET value='unresolved' WHERE key='gst_opening_status'")
    clock("2026-12-05")
    before = full_snapshot(db)
    if operation == "setoff":
        result = setoff(client)
    elif operation == "correction":
        result = correct(client, period_end="2026-10-31")
    else:
        result = gst_pay(client, 1000)
    assert result.status_code == 409 and "opening GST position" in result.json()["detail"]
    assert full_snapshot(db) == before


def test_verified_opening_itc_is_available_to_c6_setoff(env, clock):
    client, db = env
    opening = client.post("/api/opening", json={
        "as_of": "2026-10-01", "cash": 1, "gst_opening": {
            "status": "verified", "input_cgst": 5000, "input_sgst": 0, "input_igst": 0,
            "output_cgst": 0, "output_sgst": 0, "output_igst": 0, "gst_payable": 0,
        },
    })
    assert opening.status_code == 201, opening.text
    seed_october(db)
    clock("2026-12-05")
    result = setoff(client, cgst_credit_used=8000, payable_cgst=0, payable_sgst=3000)
    assert result.status_code == 201, result.text
    assert result.json()["cgst_credit_used"] == 8000


def test_verified_opening_output_and_payable_flow_through_setoff_and_payment(env, clock):
    client, db = env
    opening = client.post("/api/opening", json={
        "as_of": "2026-10-01", "cash": 1, "gst_opening": {
            "status": "verified", "input_cgst": 5000, "input_sgst": 0, "input_igst": 0,
            "output_cgst": 1000, "output_sgst": 0, "output_igst": 0, "gst_payable": 2000,
        },
    })
    assert opening.status_code == 201, opening.text
    assert journal_of(db, "opening", "opening")["2100"] == (0, 1000)
    seed_october(db)
    clock("2026-12-05")
    settled = setoff(client, cgst_credit_used=8000, payable_cgst=1000, payable_sgst=2000, payable_igst=1000)
    assert settled.status_code == 201, settled.text
    assert net(db, "2100", upto="2026-10-31") == 0
    assert net(db, "2200") == -6000
    paid = gst_pay(client, 6000, "bank")
    assert paid.status_code == 201, paid.text
    assert net(db, "2200") == 0
    before = snapshot(db)
    overpayment = gst_pay(client, 1, "bank")
    assert overpayment.status_code == 409
    assert snapshot(db) == before


# =====================================================================
# GST payment
# =====================================================================
def test_gst_payment_posts_dr_gst_payable_cr_bank_or_cash(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    r = gst_pay(client, 5000, "upi", challan="CPIN123")
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["payment_no"], d["payment_date"], d["amount"], d["mode"], d["challan_reference"], d["created_by"]) == (
        "GP-1", "2026-12-05", 5000, "upi", "CPIN123", 4)
    assert journal_of(db, "gst_payment", "GP-1") == {"2200": (5000, 0), "1010": (0, 5000)}
    cash = gst_pay(client, 3000, "cash", user=1).json()
    assert cash["payment_no"] == "GP-2" and journal_of(db, "gst_payment", "GP-2") == {"2200": (3000, 0), "1000": (0, 3000)}
    assert net(db, "2200") == 0
    assert q(db, "SELECT payment_no, payment_date, amount, mode, challan_reference, created_by FROM gst_payments ORDER BY id") == [
        ("GP-1", "2026-12-05", 5000, "upi", "CPIN123", 4), ("GP-2", "2026-12-05", 3000, "cash", None, 1)]
    assert audit(db, "gst_payment")[0][1] == "GP-1" and NOTE_WORD in d["authentication_note"]
    assert_books_ok(db)


def test_gst_payment_refusals(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    assert gst_pay(client, 100).status_code == 409                     # nothing payable yet
    setoff(client)
    before = snapshot(db)
    assert gst_pay(client, 8001).status_code == 409                    # more than the payable balance
    for user in (2, 3):
        assert gst_pay(client, 100, user=user).status_code == 403
    for user in (5, 99):                                              # inactive / unknown: cannot log in
        assert gst_pay(client, 100, user=user).status_code == 401
    for bad in (0, -1, 1.5, "1", True):
        assert client.post("/api/gst/payments", json={"user_id": 4, "amount": bad, "mode": "bank"}, headers=key()).status_code == 422
    assert client.post("/api/gst/payments", json={"user_id": 4, "amount": 5, "mode": "cheque"}, headers=key()).status_code == 422
    assert snapshot(db) == before
    run(db, "UPDATE settings SET value='2026-12-05' WHERE key='period_locked_through'")
    assert gst_pay(client, 100).status_code == 400
    run(db, "UPDATE settings SET value='' WHERE key='period_locked_through'")
    assert gst_pay(client, 8000).status_code == 201
    assert gst_pay(client, 1).status_code == 409                       # fully paid


def test_a_cash_gst_payment_cannot_exceed_the_cash_in_the_ledger(env, clock):
    client, db = env
    post(db, "2026-10-01", ("1000", 1000, 0), ("3000", 0, 1000))
    post(db, "2026-10-05", ("5100", 9000, 0), ("2200", 0, 9000))
    clock("2026-10-20")
    before = snapshot(db)
    r = gst_pay(client, 5000, "cash")
    assert r.status_code == 400 and "cash" in r.json()["detail"].lower()
    assert snapshot(db) == before
    assert gst_pay(client, 5000, "bank").status_code == 201            # a bank payment is not limited by cash


def test_gst_payment_idempotency_and_rollback(env, clock, monkeypatch):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    import app.services.gst as service
    before = snapshot(db)
    monkeypatch.setattr(service, "post_journal", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        gst_pay(client, 1000)
    assert snapshot(db) == before
    monkeypatch.undo()
    clock("2026-12-05")
    first = gst_pay(client, 1000, k="p-1")
    again = gst_pay(client, 1000, k="p-1")
    assert (first.status_code, again.status_code) == (201, 200) and again.json() == first.json()
    assert q(db, "SELECT COUNT(*) FROM gst_payments") == [(1,)] and net(db, "2200") == -7000
    assert gst_pay(client, 2000, k="p-1").status_code == 409
    assert gst_pay(client, 1000, "cash", k="p-1").status_code == 409
    assert client.post("/api/gst/payments", json={"user_id": 4, "amount": 5, "mode": "bank"}).status_code == 422


def test_gst_payments_can_be_read_and_never_edited(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    gst_pay(client, 1000)
    gst_pay(client, 2000, "cash")
    assert [p["payment_no"] for p in client.get("/api/gst/payments").json()] == ["GP-2", "GP-1"]
    assert client.get("/api/gst/payments/GP-1").json()["amount"] == 1000
    assert client.get("/api/gst/payments/GP-9").status_code == 404
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)("/api/gst/payments/GP-1").status_code == 405


# =====================================================================
# Financial-year close
# =====================================================================
def test_fy_close_moves_net_income_and_expense_to_retained_earnings_and_locks_the_year(env, clock):
    client, db = env
    seed_year(db)
    post(db, "2027-04-02", ("1000", 777, 0), ("4000", 0, 777))         # next year's sale: untouched
    post(db, "2027-02-10", ("3200", 400, 0), ("1000", 0, 400))         # owner drawings are equity and are not closed
    cash_before = net(db, "1000", "2027-03-31")
    clock("2027-04-10")
    r = fy_close(client, notes="Year end")
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["fy_label"], d["fy_start"], d["close_date"], d["net_sales"], d["cogs"], d["expenses"], d["net_profit"]) == (
        "2026-27", "2026-04-01", "2027-03-31", 95000, 60000, 9850, 25350)
    assert (d["closed_by"], d["notes"], d["locked_through"]) == (1, "Year end", "2027-03-31") and NOTE_WORD in d["authentication_note"]
    assert journal_of(db, "fy_close", "2026-27") == {"4000": (100000, 0), "4100": (0, 5000), "4900": (200, 0), "5000": (0, 60000),
                                                    "5100": (0, 10000), "5800": (150, 0), "3100": (0, 25350)}
    assert q(db, "SELECT journal_no, entry_date, posted_by FROM journal_entries WHERE source_type='fy_close'") == [("JE-FYC-2026-27", "2027-03-31", 1)]
    for code in ("4000", "4100", "4900", "5000", "5100", "5800"):
        assert net(db, code, "2027-03-31") == 0, code
    assert net(db, "4000") == -777                                     # April's sale remains in the new year
    assert net(db, "3100") == -25350 and net(db, "3200", "2027-03-31") == 400
    assert net(db, "1000", "2027-03-31") == cash_before                # balance-sheet balances carry forward unchanged
    row = q(db, "SELECT fy_label, close_date, net_sales, cogs, expenses, net_profit, journal_entry_id, closed_by, notes FROM fy_close")
    assert row == [("2026-27", "2027-03-31", 95000, 60000, 9850, 25350, d["journal_entry_id"], 1, "Year end")]
    assert q(db, "SELECT value FROM settings WHERE key='period_locked_through'") == [("2027-03-31",)]
    assert audit(db, "fy_close")[0][:2] == (1, "2026-27")
    assert_books_ok(db)


def test_a_loss_is_debited_to_retained_earnings(env, clock):
    client, db = env
    post(db, "2026-12-01", ("5100", 7000, 0), ("1000", 0, 7000))
    post(db, "2027-01-01", ("1000", 2000, 0), ("4000", 0, 2000))
    clock("2027-04-10")
    d = fy_close(client).json()
    assert (d["net_sales"], d["cogs"], d["expenses"], d["net_profit"]) == (2000, 0, 7000, -5000)
    assert journal_of(db, "fy_close", "2026-27") == {"4000": (2000, 0), "5100": (0, 7000), "3100": (5000, 0)}
    assert net(db, "3100") == 5000
    assert_books_ok(db)


def test_fy_close_preconditions(env, clock):
    client, db = env
    seed_year(db)
    before = snapshot(db)
    clock("2027-03-31")
    r = fy_close(client)
    assert r.status_code == 409 and "ended" in r.json()["detail"].lower()          # the year has not ended yet
    clock("2027-04-10")
    for label in ("2026-28", "2026", "26-27", "2026-2027", "FY2026-27", "2026/27"):
        assert fy_close(client, label).status_code == 422, label
    assert fy_close(client, "2099-00").status_code == 409                          # well formed, but that year has not ended
    for user in (2, 3, 4):                                                          # owner only
        assert fy_close(client, user=user).status_code == 403
    for user in (6, 99):                                                            # inactive owner / unknown user
        assert fy_close(client, user=user).status_code == 401
    assert snapshot(db) == before
    draft = client.post("/api/purchases", json={"supplier_id": 1, "bill_no": "D1", "bill_date": "2026-12-01", "supply_type": "intra",
                                                "payment_mode": "cash", "lines": [{"item_id": 4, "qty_milli": 1000, "unit_cost": 2000}]})
    assert draft.status_code == 201, draft.text
    r = fy_close(client)
    assert r.status_code == 409 and "draft" in r.json()["detail"].lower()
    assert snapshot(db) == before
    assert client.delete(f"/api/purchases/{draft.json()['id']}").status_code in (200, 204)
    run(db, "UPDATE settings SET value='2027-03-31' WHERE key='period_locked_through'")
    r = fy_close(client)
    assert r.status_code == 409 and "locked" in r.json()["detail"].lower()
    run(db, "UPDATE settings SET value='' WHERE key='period_locked_through'")
    assert fy_close(client).status_code == 201
    assert fy_close(client).status_code == 409                                      # already closed


def test_nothing_to_close_is_refused(env, clock):
    client, db = env
    clock("2027-04-10")
    assert fy_close(client).status_code == 409
    post(db, "2026-11-01", ("1000", 100, 0), ("3000", 0, 100))         # balance-sheet only
    before = snapshot(db)
    r = fy_close(client)
    assert r.status_code == 409 and "nothing to close" in r.json()["detail"].lower()
    assert snapshot(db) == before


def test_years_must_be_closed_in_order(env, clock):
    client, db = env
    seed_year(db)
    post(db, "2027-06-01", ("1000", 5000, 0), ("4000", 0, 5000))
    clock("2028-04-10")
    before = snapshot(db)
    r = fy_close(client, "2027-28")
    assert r.status_code == 409 and "2026-27" in r.json()["detail"]
    assert snapshot(db) == before
    assert fy_close(client, "2026-27").status_code == 201
    d = fy_close(client, "2027-28").json()
    assert (d["net_sales"], d["net_profit"], d["close_date"]) == (5000, 5000, "2028-03-31")
    assert net(db, "3100") == -(25350 + 5000)
    assert_books_ok(db)


def test_fy_close_idempotency_and_rollback(env, clock, monkeypatch):
    client, db = env
    seed_year(db)
    clock("2027-04-10")
    import app.services.fy_close as service
    real = service.post_journal

    def after_post(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("failed after the closing journal was written")

    before = snapshot(db)
    monkeypatch.setattr(service, "post_journal", after_post)
    with pytest.raises(RuntimeError):
        fy_close(client, k="f-1")
    assert snapshot(db) == before                                      # no journal, no row, and the lock did not move
    monkeypatch.undo()
    clock("2027-04-10")
    first = fy_close(client, k="f-1")
    again = fy_close(client, k="f-1")
    assert (first.status_code, again.status_code) == (201, 200) and again.json() == first.json()
    assert q(db, "SELECT COUNT(*) FROM fy_close") == [(1,)] and q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='fy_close'") == [(1,)]
    after = snapshot(db)
    assert fy_close(client, "2025-26", k="f-1").status_code == 409
    assert snapshot(db) == after
    assert client.post("/api/fy-close", json={"fy_label": "2026-27", "user_id": 1}).status_code == 422


def test_fy_close_can_be_read_and_never_edited(env, clock):
    client, db = env
    seed_year(db)
    clock("2027-04-10")
    created = fy_close(client).json()
    got = client.get("/api/fy-close/2026-27").json()
    assert {k: v for k, v in created.items() if k != "locked_through"} == {k: v for k, v in got.items() if k != "locked_through"}
    assert [row["fy_label"] for row in client.get("/api/fy-close").json()] == ["2026-27"]
    assert client.get("/api/fy-close/2025-26").status_code == 404
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)("/api/fy-close/2026-27").status_code == 405


def test_posting_into_a_closed_year_stays_blocked_by_the_lock(env, clock):
    client, db = env
    seed_year(db)
    clock("2027-04-10")
    assert fy_close(client).status_code == 201
    assert close(client, 0, "2027-03-31").status_code == 400
    with pytest.raises(sqlite3.DatabaseError):
        post(db, "2027-03-30", ("1000", 1, 0), ("4000", 0, 1))


# =====================================================================
# Cross-cutting
# =====================================================================
def test_the_frozen_schema_is_byte_identical(env):
    digest = hashlib.sha256((ROOT / "schema.sql").read_bytes()).hexdigest()
    assert digest == "4bf22a6ec349176c884354617b1125b8a6895d308be1972cf8446ab4b95b7a79"


def test_c6_adds_no_database_objects(env):
    client, db = env
    fresh = sqlite3.connect(":memory:")
    fresh.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    expected = sorted(fresh.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name != 'alembic_version'").fetchall())
    fresh.close()
    assert close(client, 0).status_code == 201                         # use the application first, then compare
    assert sorted(q(db, "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name != 'alembic_version'")) == expected


def test_every_c6_posting_is_in_the_audit_log_and_audit_rows_cannot_change(env, clock):
    client, db = env
    seed_october(db)
    clock("2026-12-05")
    setoff(client)
    gst_pay(client, 100)
    con = sqlite3.connect(db)
    try:
        for sql in ("UPDATE audit_log SET action='x'", "DELETE FROM audit_log"):
            with pytest.raises(sqlite3.DatabaseError):
                con.execute(sql)
    finally:
        con.close()
    assert {a for (a,) in q(db, "SELECT action FROM audit_log WHERE action NOT IN ('login_ok')")} == {"gst_setoff", "gst_payment"}
