"""M3: HTTP behaviour of PIN authentication (dummy PINs only).

`call()` sends a request exactly as given, with one user's real session cookie, so forged body fields reach the server.
The shared authkit client is used only to seed users and to log them in through POST /api/auth/login.
"""
import os
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402,F401

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import auth  # noqa: E402

CSRF = {"X-AxomKart-Request": "1"}
OWNER, MANAGER, CASHIER, VIEWER, GONE = 1, 2, 3, 4, 5
PUBLIC = {("GET", "/api/system/health"), ("GET", "/api/auth/names"), ("POST", "/api/auth/login"), ("POST", "/api/auth/logout")}
T0 = 1_800_000_000.0


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision, pin_for  # noqa: F401

    db_path = tmp_path / "m3api.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.commit()
    con.close()
    test_engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with test_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        assert client.seed_user("Owner", "owner") == OWNER
        assert client.seed_user("Manager", "manager") == MANAGER
        assert client.seed_user("Cashier", "cashier") == CASHIER
        assert client.seed_user("Viewer", "viewer") == VIEWER
        assert client.seed_user("Gone", "manager", active=0) == GONE
        yield client
    app.dependency_overrides.clear()
    test_engine.dispose()


def pin(user_id):
    from authkit import pin_for
    return pin_for(user_id)


def call(client, user_id, method, url, **kwargs):
    """Send the request exactly as given, as `user_id` (None = no cookie at all)."""
    headers = dict(CSRF)
    headers.update(kwargs.pop("headers", {}))
    if method.upper() == "POST" and (url == "/api/returns" or (url.startswith("/api/bills/") and url.endswith("/void"))):
        headers.setdefault("Idempotency-Key", f"m3-return-void-{uuid4()}")
    if user_id is not None:
        headers["Cookie"] = f"axomkart_session={client.token_for(user_id)}"
    with client.raw():
        return client.request(method, url, headers=headers, **kwargs)


def raw_login(client, name, pin_text, **kwargs):
    with client.raw():
        response = client.post("/api/auth/login", json={"name": name, "pin": pin_text}, headers={**CSRF, **kwargs.pop("headers", {})})
    client.cookies.clear()
    return response


def ids(client, table="users"):
    return [r[0] for r in client._query(f"SELECT id FROM {table} ORDER BY id")]


# ---------- every route is protected ----------
def test_every_api_route_except_the_login_ones_refuses_a_request_with_no_session(env):
    checked = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api/"):
            continue
        for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
            if (method, path) in PUBLIC:
                continue
            url = path.replace("{item_id}", "1").replace("{period_end}", "2026-11-30")
            for part in [p for p in url.split("/") if p.startswith("{")]:
                url = url.replace(part, "1")
            response = call(env, None, method, url)
            assert response.status_code == 401, (method, path, response.status_code, response.text)
            checked.append((method, path))
    assert len(checked) > 60


def test_a_garbage_or_foreign_cookie_is_refused(env):
    for cookie in ("axomkart_session=nonsense", "axomkart_session=", "other=1"):
        with env.raw():
            assert env.get("/api/items", headers={"Cookie": cookie}).status_code == 401


# ---------- login, cookie, logout ----------
def test_names_are_public_and_show_only_names(env):
    with env.raw():
        r = env.get("/api/auth/names")
    assert r.status_code == 200 and r.json() == {"state": "ready", "names": ["Cashier", "Manager", "Owner", "Viewer"]}


def test_login_sets_a_strict_httponly_cookie_and_returns_the_user(env):
    with env.raw():
        r = env.post("/api/auth/login", json={"name": "Cashier", "pin": pin(CASHIER)}, headers=CSRF)
    assert r.status_code == 200 and r.json()["user"] == {"id": CASHIER, "name": "Cashier", "role": "cashier"}
    assert (r.json()["idle_minutes"], r.json()["absolute_hours"]) == (30, 12)
    cookie = r.headers["set-cookie"].lower()
    assert cookie.startswith("axomkart_session=") and "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert "secure" not in cookie                                                    # plain http on 127.0.0.1 only
    assert pin(CASHIER) not in r.text


def test_wrong_pin_unknown_name_and_inactive_user_all_get_the_same_401(env):
    answers = {raw_login(env, n, p).text for n, p in (("Cashier", "482916"), ("Nobody", pin(CASHIER)), ("Gone", pin(GONE)))}
    assert len(answers) == 1
    assert raw_login(env, "Gone", pin(GONE)).status_code == 401


def test_me_logout_and_revocation(env):
    r = call(env, CASHIER, "GET", "/api/auth/me")
    assert r.status_code == 200 and r.json() == {"id": CASHIER, "name": "Cashier", "role": "cashier"}
    token = env.token_for(CASHIER)
    out = call(env, CASHIER, "POST", "/api/auth/logout")
    assert out.status_code == 200 and "axomkart_session" in out.headers["set-cookie"]
    with env.raw():
        assert env.get("/api/auth/me", headers={"Cookie": f"axomkart_session={token}"}).status_code == 401
    assert call(env, None, "POST", "/api/auth/logout").status_code == 200            # logging out twice is harmless


def test_login_without_the_request_header_or_from_another_origin_is_refused(env):
    with env.raw():
        body = {"name": "Cashier", "pin": pin(CASHIER)}
        assert env.post("/api/auth/login", json=body).status_code == 403
        assert env.post("/api/auth/login", json=body, headers={**CSRF, "Origin": "http://evil.example"}).status_code == 403
        assert env.post("/api/auth/login", json=body, headers={**CSRF, "Origin": "null"}).status_code == 403
        assert env.post("/api/auth/login", json=body, headers={**CSRF, "Origin": "http://127.0.0.1"}).status_code == 200
        assert env.get("/api/auth/names").status_code == 200                         # safe methods need no header
    env.cookies.clear()


def test_every_unsafe_api_method_needs_the_request_header_even_with_a_valid_session(env):
    token = env.token_for(OWNER)
    with env.raw():
        r = env.post("/api/users", json={"name": "X", "role": "cashier"}, headers={"Cookie": f"axomkart_session={token}"})
    assert r.status_code == 403 and "header" in r.text.lower()
    assert ids(env) == [1, 2, 3, 4, 5]


def test_only_loopback_host_names_are_served(env):
    with env.raw():
        assert env.get("/api/auth/names", headers={"Host": "evil.example"}).status_code == 400
        assert env.get("/api/auth/names", headers={"Host": "192.168.1.20:8000"}).status_code == 400
        assert env.get("/api/auth/names", headers={"Host": "localhost:8000"}).status_code == 200


# ---------- lockout and expiry over HTTP ----------
def test_five_wrong_pins_lock_the_user_and_the_lock_expires(env, monkeypatch):
    clock = {"t": T0}
    monkeypatch.setattr(auth, "now", lambda: clock["t"])
    assert [raw_login(env, "Cashier", "482916").status_code for _ in range(5)] == [401, 401, 401, 401, 429]
    assert raw_login(env, "Cashier", pin(CASHIER)).status_code == 429
    clock["t"] += 15 * 60 + 1
    assert raw_login(env, "Cashier", pin(CASHIER)).status_code == 200


def test_idle_session_ends_after_thirty_minutes(env, monkeypatch):
    clock = {"t": T0}
    monkeypatch.setattr(auth, "now", lambda: clock["t"])
    token = raw_login(env, "Manager", pin(MANAGER)).cookies.get("axomkart_session")
    clock["t"] += 29 * 60
    with env.raw():
        assert env.get("/api/auth/me", headers={"Cookie": f"axomkart_session={token}"}).status_code == 200
        clock["t"] += 31 * 60
        assert env.get("/api/auth/me", headers={"Cookie": f"axomkart_session={token}"}).status_code == 401


def test_a_missing_key_file_stops_everything_with_a_clear_message(env):
    os.unlink(os.environ[auth.KEY_ENV])
    r = call(env, OWNER, "GET", "/api/auth/me")
    assert r.status_code == 503 and "key" in r.text.lower()
    assert raw_login(env, "Owner", pin(OWNER)).status_code == 503


# ---------- PIN change and user administration ----------
def test_changing_your_own_pin_ends_your_sessions(env):
    r = call(env, CASHIER, "POST", "/api/auth/pin", json={"current_pin": pin(CASHIER), "new_pin": "704158"})
    assert r.status_code == 200 and r.json() == {"ok": True, "signed_out": True}
    with env.raw():
        assert env.get("/api/auth/me", headers={"Cookie": f"axomkart_session={env.token_for(CASHIER)}"}).status_code == 401
    assert raw_login(env, "Cashier", pin(CASHIER)).status_code == 401
    assert raw_login(env, "Cashier", "704158").status_code == 200


def test_changing_a_pin_needs_the_right_current_pin_and_a_good_new_one(env):
    assert call(env, MANAGER, "POST", "/api/auth/pin", json={"current_pin": "482916", "new_pin": "704158"}).status_code == 403
    assert call(env, MANAGER, "POST", "/api/auth/pin", json={"current_pin": pin(MANAGER), "new_pin": "123456"}).status_code == 422
    assert raw_login(env, "Manager", pin(MANAGER)).status_code == 200


@pytest.mark.parametrize("user", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_create_deactivate_reset_or_unlock_users_or_sign_everyone_out(env, user):
    before = ids(env)
    for method, url, body in (("POST", "/api/users", {"name": "New", "role": "cashier", "pin": "704158"}),
                              ("POST", f"/api/users/{CASHIER}/deactivate", None), ("POST", f"/api/users/{CASHIER}/pin", {"pin": "704158"}),
                              ("POST", f"/api/users/{CASHIER}/unlock", None), ("POST", "/api/auth/sign-out-all", None)):
        r = call(env, user, method, url, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, (user, url, r.text)
    assert ids(env) == before
    assert call(env, CASHIER, "GET", "/api/auth/me").status_code == 200              # nothing was revoked


def test_users_can_be_listed_by_anyone_logged_in_and_never_show_pin_data(env):
    for user in (OWNER, CASHIER, VIEWER):
        r = call(env, user, "GET", "/api/users")
        assert r.status_code == 200 and "pin" not in r.text.lower()
        assert call(env, user, "GET", f"/api/users/{CASHIER}").json() == {"id": CASHIER, "name": "Cashier", "role": "cashier", "active": 1}


def test_owner_creates_a_user_with_a_pin_who_can_then_log_in(env):
    r = call(env, OWNER, "POST", "/api/users", json={"name": "Helper", "role": "cashier", "pin": "704158"})
    assert r.status_code == 201 and r.json() == {"id": 6, "name": "Helper", "role": "cashier", "active": 1}
    assert "704158" not in r.text and "pin_hash" not in r.text
    assert raw_login(env, "Helper", "704158").status_code == 200
    assert call(env, OWNER, "POST", "/api/users", json={"name": "Weak", "role": "cashier", "pin": "111111"}).status_code == 422
    assert call(env, OWNER, "POST", "/api/users", json={"name": "Helper", "role": "cashier"}).status_code == 409
    assert ids(env) == [1, 2, 3, 4, 5, 6]


def test_owner_deactivation_ends_that_users_session_at_once(env):
    token = env.token_for(CASHIER)
    assert call(env, OWNER, "POST", f"/api/users/{CASHIER}/deactivate").json()["active"] == 0
    with env.raw():
        assert env.get("/api/auth/me", headers={"Cookie": f"axomkart_session={token}"}).status_code == 401
    assert raw_login(env, "Cashier", pin(CASHIER)).status_code == 401


def test_the_last_active_owner_cannot_be_deactivated(env):
    r = call(env, OWNER, "POST", f"/api/users/{OWNER}/deactivate")
    assert r.status_code == 409 and "last active owner" in r.text
    assert call(env, OWNER, "GET", "/api/auth/me").status_code == 200                # nothing changed, the session is intact
    second = env.seed_user("Second", "owner")
    assert call(env, OWNER, "POST", f"/api/users/{OWNER}/deactivate").json()["active"] == 0   # another active owner remains
    assert call(env, second, "POST", f"/api/users/{second}/deactivate").status_code == 409
    assert env._query("SELECT active FROM users WHERE id = ?", (second,)) == [(1,)]


def test_owner_reset_and_unlock(env, monkeypatch):
    for _ in range(5):
        raw_login(env, "Manager", "482916")
    assert raw_login(env, "Manager", pin(MANAGER)).status_code == 429
    assert call(env, OWNER, "POST", f"/api/users/{MANAGER}/unlock").status_code == 200
    assert raw_login(env, "Manager", pin(MANAGER)).status_code == 200
    assert call(env, OWNER, "POST", f"/api/users/{MANAGER}/pin", json={"pin": "704158"}).status_code == 200
    assert raw_login(env, "Manager", pin(MANAGER)).status_code == 401 and raw_login(env, "Manager", "704158").status_code == 200
    assert call(env, OWNER, "POST", "/api/users/99/pin", json={"pin": "704158"}).status_code == 404
    assert call(env, OWNER, "POST", f"/api/users/{MANAGER}/pin", json={"pin": "000000"}).status_code == 422


def test_owner_can_sign_everyone_out(env):
    tokens = {u: env.token_for(u) for u in (OWNER, MANAGER, CASHIER)}
    assert call(env, OWNER, "POST", "/api/auth/sign-out-all").json()["revoked"] >= 3
    with env.raw():
        for token in tokens.values():
            assert env.get("/api/auth/me", headers={"Cookie": f"axomkart_session={token}"}).status_code == 401


# ---------- caller-supplied identities are refused ----------
FORGED = [
    ("/api/bills", "cashier_id"), ("/api/bills/preview", "cashier_id"), ("/api/bills/1/void", "voided_by"),
    ("/api/returns", "cashier_id"), ("/api/returns/preview", "cashier_id"), ("/api/customer-receipts", "cashier_id"),
    ("/api/customer-receipts/1/allocations", "user_id"), ("/api/purchases/1/review", "user_id"), ("/api/purchases/1/post", "user_id"),
    ("/api/purchase-returns", "cashier_id"), ("/api/supplier-payments", "cashier_id"), ("/api/supplier-payments/1/allocations", "user_id"),
    ("/api/stock-adjustments", "user_id"), ("/api/opening", "user_id"), ("/api/migration/import", "user_id"),
    ("/api/day-close", "closed_by"), ("/api/cash-movements", "user_id"), ("/api/period-lock/advance", "user_id"),
    ("/api/gst/setoffs", "user_id"), ("/api/gst/setoffs/2026-11-30/corrections", "user_id"), ("/api/gst/payments", "user_id"),
    ("/api/fy-close", "user_id"),
]


@pytest.mark.parametrize(("url", "field"), FORGED)
def test_a_caller_supplied_identity_is_rejected_with_422(env, url, field):
    r = call(env, OWNER, "POST", url, json={field: MANAGER})
    assert r.status_code == 422, (url, r.status_code, r.text)
    assert any(e["loc"][-1] == field and e["type"] == "extra_forbidden" for e in r.json()["detail"]), r.text


def test_nothing_is_written_when_an_identity_field_is_forged(env):
    before = env._query("SELECT COUNT(*) FROM journal_entries")[0][0], env._query("SELECT COUNT(*) FROM stock_movements")[0][0]
    assert call(env, MANAGER, "POST", "/api/opening", json={"as_of": "2026-11-01", "user_id": OWNER, "cash": 100}).status_code == 422
    after = env._query("SELECT COUNT(*) FROM journal_entries")[0][0], env._query("SELECT COUNT(*) FROM stock_movements")[0][0]
    assert before == after


# ---------- the actor is the logged-in user ----------
def test_opening_is_recorded_against_the_logged_in_user(env):
    r = call(env, MANAGER, "POST", "/api/opening", json={"as_of": "2026-11-01", "cash": 100})
    assert r.status_code == 201, r.text
    assert env._query("SELECT posted_by FROM journal_entries WHERE source_type = 'opening'") == [(MANAGER,)]


def test_the_viewer_role_rules_still_apply_to_the_logged_in_user(env):
    r = call(env, VIEWER, "POST", "/api/bills", json={"lines": [{"item_id": 1, "qty_milli": 1000}]},
             headers={"Idempotency-Key": "viewer-bill-forbidden"})
    assert r.status_code == 400 and "viewer" in r.text.lower()                       # the old role rule, now about the real user


# ---------- approvals by another person ----------
BILL = {"lines": [{"item_id": 1, "qty_milli": 1000}]}
RETURN = {"bill_id": 1, "refund_mode": "cash", "lines": [{"bill_line_id": 1, "qty_milli": 1000}]}
VOID = {"refund_mode": "cash", "reason": "test"}
CLOSE = {"business_date": "2026-11-01", "counted_cash": 0}
APPROVALS = [("/api/bills", BILL, "override_by"), ("/api/returns", RETURN, "approved_by"),
             ("/api/bills/1/void", VOID, "approved_by"), ("/api/day-close", CLOSE, "approved_by")]


@pytest.mark.parametrize(("url", "base", "field"), APPROVALS)
def test_another_approver_needs_their_own_pin(env, url, base, field):
    if url == "/api/returns" or url.endswith("/void"):
        # This M3 fixture has no bills. Revision 7 requires a 404 for a missing bill before approver PIN checks;
        # existing-bill approval behaviour is covered by the sales-return service tests.
        response = call(env, CASHIER, "POST", url, json={**base, field: MANAGER, "approver_pin": "wrong"})
        assert response.status_code == 404, (url, response.status_code, response.text)
        return
    bill_key = {"Idempotency-Key": f"bill-approval-{field}"} if url == "/api/bills" else {}
    missing = call(env, CASHIER, "POST", url, json={**base, field: MANAGER}, headers=bill_key)
    assert missing.status_code == 403 and "pin" in missing.text.lower()
    wrong = call(env, CASHIER, "POST", url, json={**base, field: MANAGER, "approver_pin": "482916"}, headers=bill_key)
    assert wrong.status_code == 403
    someone_elses = call(env, CASHIER, "POST", url, json={**base, field: MANAGER, "approver_pin": pin(OWNER)}, headers=bill_key)
    assert someone_elses.status_code == 403
    right = call(env, CASHIER, "POST", url, json={**base, field: MANAGER, "approver_pin": pin(MANAGER)})
    assert right.status_code not in (401, 403) or "pin" not in right.text.lower()   # the PIN step passed; the business rules answer


@pytest.mark.parametrize(("url", "base", "field"), APPROVALS)
def test_approving_as_yourself_needs_no_second_pin_and_an_inactive_approver_gets_the_business_rule_error(env, url, base, field):
    own = call(env, MANAGER, "POST", url, json={**base, field: MANAGER})
    assert "approver_pin" not in own.text and "own pin" not in own.text.lower()
    gone = call(env, CASHIER, "POST", url, json={**base, field: GONE})
    assert gone.status_code not in (401,) and "own pin" not in gone.text.lower()


def test_wrong_approver_pins_lock_that_approver_for_everything(env):
    codes = [call(env, CASHIER, "POST", "/api/day-close", json={**CLOSE, "approved_by": MANAGER, "approver_pin": "482916"}).status_code
             for _ in range(5)]
    assert codes == [403, 403, 403, 403, 429]
    assert raw_login(env, "Manager", pin(MANAGER)).status_code == 429
    assert call(env, MANAGER, "GET", "/api/auth/me").status_code == 200              # the manager's existing session still works


def test_approver_pin_is_ignored_for_the_logged_in_user_and_never_stored(env):
    r = call(env, MANAGER, "POST", "/api/day-close", json={**CLOSE, "approved_by": MANAGER, "approver_pin": pin(MANAGER)})
    assert pin(MANAGER) not in r.text
    dump = "".join(str(row) for row in env._query("SELECT details FROM audit_log"))
    assert pin(MANAGER) not in dump and "approver_pin" not in dump
