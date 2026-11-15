"""M3: PIN hashing, key file, sessions, lockout, approvals and user administration (service level, dummy PINs only).

The PINs below are throw-away test values, never real ones. Time is controlled with a fake clock (auth.now).
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services import auth  # noqa: E402
from app.services.errors import ServiceError  # noqa: E402

SCHEMA = ROOT / "schema.sql"
OWNER_PIN, MANAGER_PIN, CASHIER_PIN, OTHER_PIN = "482915", "571306", "639421", "704158"
T0 = 1_800_000_000.0


# ---------- fixtures and helpers ----------
@pytest.fixture()
def db_env(tmp_path):
    from app.db.engine import build_engine
    from app.services.db import Db

    path = tmp_path / "m3.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{path.as_posix()}")
    with engine.connect() as conn:
        yield Db(conn), path
    engine.dispose()


@pytest.fixture()
def env(db_env, tmp_path, monkeypatch):
    """(db, db_path, key_path, clock). Fake clock; key file in tmp; cheap hashing allowed only through the test variable."""
    db, path = db_env
    key = tmp_path / "auth.key"
    saved = {k: os.environ.get(k) for k in ("AXOMKART_AUTH_KEY_FILE",)}
    os.environ["AXOMKART_AUTH_KEY_FILE"] = str(key)
    monkeypatch.setattr(auth, "_test_iterations", 1000)                              # cheap hashing: in-process, test runs only
    clock = {"t": T0}
    monkeypatch.setattr(auth, "now", lambda: clock["t"])
    yield db, path, key, clock
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def add_user(db, name, role, active=1):
    uid = db.execute("INSERT INTO users(name, role, active) VALUES (:n, :r, :a)", {"n": name, "r": role, "a": active}).lastrowid
    db.commit()
    return uid


def setup(env):
    """First owner through the same function the local tool uses, plus a manager and a cashier with PINs."""
    db, _, _, _ = env
    owner = auth.setup_owner(db, "Owner", OWNER_PIN)["user_id"]
    manager = auth.create_user(db, "Manager", "manager", MANAGER_PIN, actor_id=owner)["id"]
    cashier = auth.create_user(db, "Cashier", "cashier", CASHIER_PIN, actor_id=owner)["id"]
    return owner, manager, cashier


def code(exc_info):
    return exc_info.value.status_code


def settings_rows(path, like="auth:%"):
    con = sqlite3.connect(path)
    rows = con.execute("SELECT key, value FROM settings WHERE key LIKE ?", (like,)).fetchall()
    con.close()
    return rows


def audit_actions(path):
    con = sqlite3.connect(path)
    rows = [r[0] for r in con.execute("SELECT action FROM audit_log ORDER BY id")]
    con.close()
    return rows


def fail_logins(db, name, pin, count):
    codes = []
    for _ in range(count):
        with pytest.raises(ServiceError) as exc:
            auth.login(db, name, pin)
        codes.append(exc.value.status_code)
    return codes


# ---------- PIN policy ----------
@pytest.mark.parametrize("pin", ["482915", "100203", "908070", "590314"])
def test_acceptable_pins_pass(pin):
    auth.validate_pin(pin)


@pytest.mark.parametrize("pin", ["", None, "12345", "1234567", "48291a", " 482915", "４８２９１５", "000000", "111111", "999999",
                                 "123456", "234567", "012345", "654321", "987654", "543210", "121212", "123123", "482482", "909090"])
def test_obvious_pins_are_refused(pin):
    with pytest.raises(ServiceError) as exc:
        auth.validate_pin(pin)
    assert exc.value.status_code == 422


# ---------- hashing ----------
def test_hash_is_versioned_salted_peppered_and_verifies(env):
    pepper = b"p" * 32
    first, second = auth.hash_pin(OWNER_PIN, pepper), auth.hash_pin(OWNER_PIN, pepper)
    assert first.startswith("pbkdf2_sha256$v1$1000$") and first != second          # fresh salt every time
    assert OWNER_PIN not in first
    assert auth.verify_pin(OWNER_PIN, first, pepper) and auth.verify_pin(OWNER_PIN, second, pepper)
    assert not auth.verify_pin("482916", first, pepper)
    assert not auth.verify_pin(OWNER_PIN, first, b"q" * 32)                          # same database, different key file


@pytest.mark.parametrize("stored", [None, "", "secret-hash", "pbkdf2_sha256$v9$1000$aa$bb", "pbkdf2_sha256$v1$x$aa$bb",
                                    "pbkdf2_sha256$v1$1000$aa", "md5$v1$1000$aa$bb"])
def test_malformed_or_unknown_hashes_never_verify(stored):
    assert auth.verify_pin(OWNER_PIN, stored, b"p" * 32) is False


def test_the_iteration_floor_is_600000_in_a_normal_run(env, monkeypatch):
    monkeypatch.setattr(auth, "_test_iterations", None)                              # no test override: this is a normal run
    assert auth.iterations() == 600_000
    stored = auth.hash_pin(OWNER_PIN, b"p" * 32)
    assert stored.startswith("pbkdf2_sha256$v1$600000$")
    assert auth.verify_pin(OWNER_PIN, stored, b"p" * 32)


@pytest.mark.parametrize("value", ["1000", "1", "999999999", "", "abc"])
def test_no_environment_variable_can_lower_the_iteration_count(env, monkeypatch, value):
    monkeypatch.setattr(auth, "_test_iterations", None)
    for name in ("AXOMKART_TEST_PIN_ITERATIONS", "AXOMKART_PIN_ITERATIONS", "PIN_ITERATIONS"):
        os.environ[name] = value
    try:
        assert auth.iterations() == 600_000
        assert auth.hash_pin(OWNER_PIN, b"p" * 32).startswith("pbkdf2_sha256$v1$600000$")
    finally:
        for name in ("AXOMKART_TEST_PIN_ITERATIONS", "AXOMKART_PIN_ITERATIONS", "PIN_ITERATIONS"):
            os.environ.pop(name, None)


def test_the_in_process_override_is_ignored_unless_pytest_is_loaded(env, monkeypatch):
    assert auth.iterations() == 1000                                                 # honoured inside the test suite
    monkeypatch.delitem(sys.modules, "pytest")                                       # as in a normal app run
    assert auth.iterations() == 600_000


def test_an_override_below_the_minimum_is_ignored(env, monkeypatch):
    monkeypatch.setattr(auth, "_test_iterations", 10)
    assert auth.iterations() == 600_000


def test_a_weaker_hash_never_verifies_in_a_normal_run(env, monkeypatch):
    weak = auth.hash_pin(OWNER_PIN, b"p" * 32)                                      # made under the test override: 1,000 rounds
    assert weak.startswith("pbkdf2_sha256$v1$1000$") and auth.verify_pin(OWNER_PIN, weak, b"p" * 32)
    monkeypatch.setattr(auth, "_test_iterations", None)
    assert auth.verify_pin(OWNER_PIN, weak, b"p" * 32) is False                      # the floor applies to stored hashes too


def test_login_with_a_weak_stored_hash_fails_in_a_normal_run(env, monkeypatch):
    db, _, _, _ = env
    setup(env)
    monkeypatch.setattr(auth, "_test_iterations", None)
    with pytest.raises(ServiceError) as exc:
        auth.login(db, "Owner", OWNER_PIN)
    assert exc.value.status_code == 401


# ---------- key file ----------
def test_key_file_is_created_once_and_never_overwritten(env):
    _, _, key, _ = env
    assert auth.load_pepper() is None
    auth.create_key_file(key)
    pepper = auth.load_pepper()
    assert len(pepper) == 32 and len(key.read_text().strip()) == 64
    if os.name == "posix":
        assert (key.stat().st_mode & 0o077) == 0                                     # owner-only permissions
    with pytest.raises(FileExistsError):
        auth.create_key_file(key)
    assert auth.load_pepper() == pepper


def test_key_check_value_depends_on_the_key():
    assert auth.key_check_value(b"a" * 32) == auth.key_check_value(b"a" * 32)
    assert auth.key_check_value(b"a" * 32) != auth.key_check_value(b"b" * 32)


# ---------- state and first-owner setup ----------
def test_state_moves_from_not_configured_to_ready_and_detects_a_missing_or_wrong_key(env):
    db, _, key, _ = env
    assert auth.auth_state(db) == "not_configured"
    auth.setup_owner(db, "Owner", OWNER_PIN)
    assert auth.auth_state(db) == "ready"
    saved = key.read_text()
    key.unlink()
    assert auth.auth_state(db) == "key_missing"
    key.write_text("ab" * 32)
    assert auth.auth_state(db) == "key_mismatch"
    key.write_text(saved)
    assert auth.auth_state(db) == "ready"


def test_nothing_authenticates_when_the_key_is_missing_so_a_restore_without_it_is_visibly_broken(env):
    db, _, key, _ = env
    setup(env)
    token = auth.login(db, "Owner", OWNER_PIN)["token"]
    key.unlink()
    for call in (lambda: auth.login(db, "Owner", OWNER_PIN), lambda: auth.authenticate_session(db, token)):
        with pytest.raises(ServiceError) as exc:
            call()
        assert exc.value.status_code == 503 and "key" in exc.value.detail.lower()


def test_first_owner_is_created_on_an_empty_users_table(env):
    db, path, key, _ = env
    result = auth.setup_owner(db, "Owner", OWNER_PIN)
    row = db.one("SELECT id, name, role, active, pin_hash FROM users WHERE id = :i", {"i": result["user_id"]})
    assert (row["name"], row["role"], row["active"]) == ("Owner", "owner", 1) and row["pin_hash"].startswith("pbkdf2_sha256$v1$")
    assert key.exists() and settings_rows(path, "auth:key_check")
    assert "owner_setup" in audit_actions(path)


def test_setup_sets_the_pin_of_an_existing_owner_when_nobody_has_a_pin(env):
    db, _, _, _ = env
    owner = add_user(db, "Owner", "owner")
    add_user(db, "Till", "cashier")
    assert auth.setup_owner(db, "Owner", OWNER_PIN)["user_id"] == owner
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 2
    assert auth.login(db, "Owner", OWNER_PIN)["user"]["role"] == "owner"


@pytest.mark.parametrize(("name", "role", "active"), [("Till", "cashier", 1), ("Owner", "owner", 0)])
def test_setup_refuses_a_non_owner_or_inactive_target(env, name, role, active):
    db, path, key, _ = env
    add_user(db, name, role, active)
    with pytest.raises(ServiceError) as exc:
        auth.setup_owner(db, name, OWNER_PIN)
    assert exc.value.status_code == 409
    assert db.one("SELECT COUNT(*) AS n FROM users WHERE pin_hash IS NOT NULL")["n"] == 0


def test_setup_is_closed_once_any_user_has_a_pin(env):
    db, path, _, _ = env
    setup(env)
    before = db.one("SELECT COUNT(*) AS n FROM users")["n"]
    for name in ("Owner", "Another"):
        with pytest.raises(ServiceError) as exc:
            auth.setup_owner(db, name, OTHER_PIN)
        assert exc.value.status_code == 409
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == before
    assert auth.login(db, "Owner", OWNER_PIN)                                       # the original PIN still works


def test_setup_with_a_bad_pin_changes_nothing(env):
    db, path, key, _ = env
    with pytest.raises(ServiceError) as exc:
        auth.setup_owner(db, "Owner", "123456")
    assert exc.value.status_code == 422
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 0 and not settings_rows(path)


# ---------- login ----------
def test_login_returns_a_token_and_stores_only_its_hash(env):
    db, path, _, _ = env
    setup(env)
    result = auth.login(db, "Owner", OWNER_PIN)
    token = result["token"]
    assert len(token) >= 43 and result["user"] == {"id": 1, "name": "Owner", "role": "owner"}
    assert "login_ok" in audit_actions(path)
    rows = settings_rows(path, "auth:session:%")
    assert len(rows) == 1 and token not in rows[0][0] and token not in rows[0][1]
    con = sqlite3.connect(path)
    dump = "".join(str(r) for t in ("settings", "audit_log", "users") for r in con.execute(f"SELECT * FROM {t}"))
    con.close()
    assert token not in dump and OWNER_PIN not in dump and MANAGER_PIN not in dump and CASHIER_PIN not in dump


def test_every_login_failure_looks_the_same_to_the_caller(env):
    db, _, _, _ = env
    setup(env)
    add_user(db, "Gone", "cashier", active=0)
    add_user(db, "NoPin", "cashier")
    details = set()
    for name, pin in (("Owner", "482916"), ("Nobody", OWNER_PIN), ("Gone", OWNER_PIN), ("NoPin", OWNER_PIN)):
        with pytest.raises(ServiceError) as exc:
            auth.login(db, name, pin)
        assert exc.value.status_code == 401
        details.add(exc.value.detail)
    assert len(details) == 1


def test_inactive_user_cannot_log_in_even_with_the_right_pin(env):
    db, _, _, _ = env
    owner, _, cashier = setup(env)
    db.execute("UPDATE users SET active = 0 WHERE id = :i", {"i": cashier})
    db.commit()
    with pytest.raises(ServiceError) as exc:
        auth.login(db, "Cashier", CASHIER_PIN)
    assert exc.value.status_code == 401


def test_names_list_has_only_active_users_that_can_log_in_and_no_ids_or_roles(env):
    db, _, _, _ = env
    setup(env)
    add_user(db, "NoPin", "cashier")
    gone = auth.create_user(db, "Gone", "cashier", OTHER_PIN, actor_id=1)["id"]
    auth.deactivate_user(db, gone, actor_id=1)
    result = auth.login_names(db)
    assert result == {"state": "ready", "names": ["Cashier", "Manager", "Owner"]}


# ---------- lockout ----------
def test_five_consecutive_failures_lock_the_user_for_fifteen_minutes(env):
    db, path, _, clock = env
    setup(env)
    assert fail_logins(db, "Cashier", "482916", 4) == [401, 401, 401, 401]
    assert fail_logins(db, "Cashier", "482916", 1) == [429]                          # the fifth failure locks
    assert fail_logins(db, "Cashier", CASHIER_PIN, 1) == [429]                        # even the right PIN is refused while locked
    clock["t"] += 14 * 60 + 59
    assert fail_logins(db, "Cashier", CASHIER_PIN, 1) == [429]
    clock["t"] += 2                                                                  # past 15 minutes
    assert auth.login(db, "Cashier", CASHIER_PIN)["user"]["name"] == "Cashier"       # recovery without any reset
    assert fail_logins(db, "Cashier", "482916", 4) == [401] * 4                       # counter was reset by the success


def test_failures_must_be_consecutive_to_lock(env):
    db, _, _, _ = env
    setup(env)
    fail_logins(db, "Cashier", "482916", 3)
    auth.login(db, "Cashier", CASHIER_PIN)
    assert fail_logins(db, "Cashier", "482916", 4) == [401] * 4


def test_a_lock_is_per_user_persisted_and_does_not_end_existing_sessions(env):
    db, path, _, _ = env
    owner, manager, cashier = setup(env)
    token = auth.login(db, "Cashier", CASHIER_PIN)["token"]
    fail_logins(db, "Cashier", "482916", 5)
    assert auth.login(db, "Manager", MANAGER_PIN)                                    # another user is unaffected
    assert auth.authenticate_session(db, token)["id"] == cashier                      # the session keeps working
    rows = settings_rows(path, "auth:lock:%")
    assert len(rows) == 1 and json.loads(rows[0][1])["until"] > T0                    # the lock is a stored row, not memory


def test_lockout_is_recorded_once_and_failed_attempts_do_not_flood_the_audit_log(env):
    db, path, _, _ = env
    setup(env)
    before = len(audit_actions(path))
    fail_logins(db, "Cashier", "482916", 40)                                         # one lock, then refused attempts
    new = audit_actions(path)[before:]
    assert new == ["login_locked"]
    assert "login_failed" not in audit_actions(path)


def test_unknown_names_leave_no_state_behind(env):
    db, path, _, _ = env
    setup(env)
    before = len(settings_rows(path))
    for n in range(30):
        with pytest.raises(ServiceError):
            auth.login(db, f"Nobody{n}", OWNER_PIN)
    assert len(settings_rows(path)) == before


# ---------- sessions ----------
def test_session_authenticates_and_idle_time_ends_it(env):
    db, path, _, clock = env
    setup(env)
    token = auth.login(db, "Owner", OWNER_PIN)["token"]
    assert auth.authenticate_session(db, token) == {"id": 1, "name": "Owner", "role": "owner", "session": auth.token_hash(token)}
    clock["t"] += 29 * 60
    assert auth.authenticate_session(db, token)["id"] == 1                            # 29 minutes: still alive, and now refreshed
    clock["t"] += 29 * 60
    assert auth.authenticate_session(db, token)["id"] == 1                            # idle clock restarted by the last use
    clock["t"] += 30 * 60 + 1
    with pytest.raises(ServiceError) as exc:
        auth.authenticate_session(db, token)
    assert exc.value.status_code == 401
    assert not settings_rows(path, "auth:session:%")                                  # the expired session row is gone


def test_last_seen_is_written_at_most_once_a_minute(env):
    db, path, _, clock = env
    setup(env)
    token = auth.login(db, "Owner", OWNER_PIN)["token"]
    seen = lambda: json.loads(settings_rows(path, "auth:session:%")[0][1])["l"]       # noqa: E731
    clock["t"] += 30
    auth.authenticate_session(db, token)
    assert seen() == T0
    clock["t"] += 31
    auth.authenticate_session(db, token)
    assert seen() == T0 + 61


def test_absolute_twelve_hours_ends_a_busy_session(env):
    db, _, _, clock = env
    setup(env)
    token = auth.login(db, "Owner", OWNER_PIN)["token"]
    for _ in range(24):                                                              # busy: used every 29 minutes for 11 h 36 m
        clock["t"] += 29 * 60
        assert auth.authenticate_session(db, token)["id"] == 1
    clock["t"] = T0 + 12 * 3600 - 1
    assert auth.authenticate_session(db, token)["id"] == 1
    clock["t"] = T0 + 12 * 3600 + 1
    with pytest.raises(ServiceError) as exc:
        auth.authenticate_session(db, token)
    assert exc.value.status_code == 401


@pytest.mark.parametrize("token", [None, "", "not-a-real-token", "x" * 43])
def test_missing_or_unknown_tokens_are_401(env, token):
    db, _, _, _ = env
    setup(env)
    with pytest.raises(ServiceError) as exc:
        auth.authenticate_session(db, token)
    assert exc.value.status_code == 401


def test_logout_revokes_only_that_session(env):
    db, path, _, _ = env
    setup(env)
    first, second = auth.login(db, "Owner", OWNER_PIN)["token"], auth.login(db, "Owner", OWNER_PIN)["token"]
    auth.logout(db, first)
    with pytest.raises(ServiceError):
        auth.authenticate_session(db, first)
    assert auth.authenticate_session(db, second)["id"] == 1
    auth.logout(db, first)                                                           # a second logout is harmless
    assert "logout" in audit_actions(path)


def test_a_user_deactivated_directly_in_the_database_is_refused_at_once(env):
    db, _, _, _ = env
    _, _, cashier = setup(env)
    token = auth.login(db, "Cashier", CASHIER_PIN)["token"]
    db.execute("UPDATE users SET active = 0 WHERE id = :i", {"i": cashier})
    db.commit()
    with pytest.raises(ServiceError) as exc:
        auth.authenticate_session(db, token)
    assert exc.value.status_code == 401


def test_the_last_active_owner_cannot_be_deactivated(env):
    db, path, _, _ = env
    owner, manager, cashier = setup(env)
    token = auth.login(db, "Owner", OWNER_PIN)["token"]
    before = audit_actions(path)
    with pytest.raises(ServiceError) as exc:
        auth.deactivate_user(db, owner, actor_id=owner)                              # the owner deactivating themselves
    assert exc.value.status_code == 409 and "last active owner" in exc.value.detail
    with pytest.raises(ServiceError) as exc:
        auth.deactivate_user(db, owner, actor_id=manager)                            # or anyone else doing it
    assert exc.value.status_code == 409
    assert db.one("SELECT active FROM users WHERE id = :i", {"i": owner})["active"] == 1
    assert auth.authenticate_session(db, token)["id"] == owner                        # nothing was revoked
    assert audit_actions(path) == before and auth.login(db, "Owner", OWNER_PIN)


def test_an_owner_can_be_deactivated_while_another_active_owner_remains_and_then_the_last_is_protected(env):
    db, _, _, _ = env
    owner, manager, cashier = setup(env)
    second = auth.create_user(db, "Second", "owner", OTHER_PIN, actor_id=owner)["id"]
    assert auth.deactivate_user(db, owner, actor_id=second)["active"] == 0
    with pytest.raises(ServiceError) as exc:
        auth.deactivate_user(db, second, actor_id=second)
    assert exc.value.status_code == 409
    assert auth.deactivate_user(db, manager, actor_id=second)["active"] == 0          # non-owners are unaffected
    assert auth.deactivate_user(db, owner, actor_id=second)["active"] == 0            # an already inactive owner: no error, no change


def test_an_inactive_second_owner_does_not_count_and_the_emergency_reset_still_works_for_the_last_owner(env):
    db, _, _, _ = env
    owner, _, _ = setup(env)
    other = auth.create_user(db, "Other", "owner", OTHER_PIN, actor_id=owner)["id"]
    auth.deactivate_user(db, other, actor_id=owner)
    with pytest.raises(ServiceError) as exc:
        auth.deactivate_user(db, owner, actor_id=owner)                              # the only ACTIVE owner
    assert exc.value.status_code == 409
    auth.emergency_reset_owner_pin(db, "Owner", "639421")                            # recovery stays available
    assert auth.login(db, "Owner", "639421")["user"]["id"] == owner


def test_deactivation_revokes_sessions_and_is_audited(env):
    db, path, _, _ = env
    owner, _, cashier = setup(env)
    token = auth.login(db, "Cashier", CASHIER_PIN)["token"]
    auth.deactivate_user(db, cashier, actor_id=owner)
    with pytest.raises(ServiceError):
        auth.authenticate_session(db, token)
    assert not settings_rows(path, "auth:session:%")
    assert "user_deactivated" in audit_actions(path)
    with pytest.raises(ServiceError) as exc:
        auth.deactivate_user(db, 999, actor_id=owner)
    assert exc.value.status_code == 404


def test_sign_everyone_out_ends_every_session(env):
    db, path, _, _ = env
    owner, _, _ = setup(env)
    tokens = [auth.login(db, n, p)["token"] for n, p in (("Owner", OWNER_PIN), ("Manager", MANAGER_PIN), ("Cashier", CASHIER_PIN))]
    assert auth.revoke_all_sessions(db, actor_id=owner) == 3
    for t in tokens:
        with pytest.raises(ServiceError):
            auth.authenticate_session(db, t)
    assert "sessions_revoked_all" in audit_actions(path)


def test_expired_sessions_are_purged_at_login(env):
    db, path, _, clock = env
    setup(env)
    for _ in range(3):
        auth.login(db, "Owner", OWNER_PIN)
    clock["t"] += 13 * 3600
    auth.login(db, "Manager", MANAGER_PIN)
    assert len(settings_rows(path, "auth:session:%")) == 1


# ---------- PIN change, reset, unlock ----------
def test_changing_own_pin_needs_the_current_pin_and_ends_all_that_users_sessions(env):
    db, path, _, _ = env
    owner, manager, cashier = setup(env)
    mine = auth.login(db, "Cashier", CASHIER_PIN)["token"]
    theirs = auth.login(db, "Manager", MANAGER_PIN)["token"]
    with pytest.raises(ServiceError) as exc:
        auth.change_own_pin(db, cashier, "482916", OTHER_PIN)
    assert exc.value.status_code == 403
    with pytest.raises(ServiceError) as exc:
        auth.change_own_pin(db, cashier, CASHIER_PIN, "111111")
    assert exc.value.status_code == 422
    auth.change_own_pin(db, cashier, CASHIER_PIN, OTHER_PIN)
    with pytest.raises(ServiceError):
        auth.authenticate_session(db, mine)
    assert auth.authenticate_session(db, theirs)["id"] == manager
    with pytest.raises(ServiceError):
        auth.login(db, "Cashier", CASHIER_PIN)
    assert auth.login(db, "Cashier", OTHER_PIN)
    assert "pin_changed" in audit_actions(path)


def test_wrong_current_pin_counts_towards_the_lockout(env):
    db, _, _, _ = env
    _, _, cashier = setup(env)
    for _ in range(4):
        with pytest.raises(ServiceError):
            auth.change_own_pin(db, cashier, "482916", OTHER_PIN)
    with pytest.raises(ServiceError) as exc:
        auth.change_own_pin(db, cashier, "482916", OTHER_PIN)
    assert exc.value.status_code == 429


def test_owner_reset_replaces_the_pin_clears_the_lock_and_ends_sessions(env):
    db, path, _, _ = env
    owner, _, cashier = setup(env)
    token = auth.login(db, "Cashier", CASHIER_PIN)["token"]
    fail_logins(db, "Cashier", "482916", 5)
    auth.set_pin(db, cashier, OTHER_PIN, actor_id=owner)
    with pytest.raises(ServiceError):
        auth.authenticate_session(db, token)
    assert auth.login(db, "Cashier", OTHER_PIN)["user"]["id"] == cashier              # lock cleared, new PIN works
    assert "pin_reset" in audit_actions(path)
    with pytest.raises(ServiceError) as exc:
        auth.set_pin(db, 999, OTHER_PIN, actor_id=owner)
    assert exc.value.status_code == 404
    with pytest.raises(ServiceError) as exc:
        auth.set_pin(db, cashier, "000000", actor_id=owner)
    assert exc.value.status_code == 422


def test_unlock_clears_the_lock_only(env):
    db, path, _, _ = env
    owner, _, cashier = setup(env)
    fail_logins(db, "Cashier", "482916", 5)
    auth.unlock_user(db, cashier, actor_id=owner)
    assert auth.login(db, "Cashier", CASHIER_PIN)
    assert "user_unlocked" in audit_actions(path)


# ---------- creating users ----------
def test_create_user_with_and_without_a_pin(env):
    db, path, _, _ = env
    owner, _, _ = setup(env)
    with_pin = auth.create_user(db, "Helper", "cashier", OTHER_PIN, actor_id=owner)
    no_pin = auth.create_user(db, "Viewer", "viewer", None, actor_id=owner)
    assert with_pin == {"id": with_pin["id"], "name": "Helper", "role": "cashier", "active": 1}
    assert "pin_hash" not in with_pin and "pin_hash" not in no_pin
    assert auth.login(db, "Helper", OTHER_PIN)
    with pytest.raises(ServiceError):
        auth.login(db, "Viewer", OTHER_PIN)                                          # no PIN yet: cannot log in


def test_create_user_rejects_duplicates_bad_roles_and_bad_pins_without_leaving_a_row(env):
    db, _, _, _ = env
    owner, _, _ = setup(env)
    before = db.one("SELECT COUNT(*) AS n FROM users")["n"]
    for name, role, pin, status in (("Owner", "cashier", None, 409), ("New", "boss", None, 422), ("New", "cashier", "123456", 422)):
        with pytest.raises(ServiceError) as exc:
            auth.create_user(db, name, role, pin, actor_id=owner)
        assert exc.value.status_code == status
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == before


# ---------- approvals by another user ----------
def test_approving_as_yourself_needs_no_second_pin(env):
    db, _, _, _ = env
    owner, manager, _ = setup(env)
    auth.verify_approver(db, principal_id=manager, approver_id=manager, pin=None)


def test_another_approver_must_prove_themselves_with_their_own_pin(env):
    db, _, _, _ = env
    owner, manager, cashier = setup(env)
    auth.verify_approver(db, principal_id=cashier, approver_id=manager, pin=MANAGER_PIN)
    for pin in (None, "", "482916", OWNER_PIN):                                      # missing, empty, wrong, someone else's PIN
        with pytest.raises(ServiceError) as exc:
            auth.verify_approver(db, principal_id=cashier, approver_id=manager, pin=pin)
        assert exc.value.status_code == 403


def test_wrong_approver_pins_lock_that_approver_and_the_lock_is_shared_with_login(env):
    db, _, _, _ = env
    owner, manager, cashier = setup(env)
    codes = []
    for _ in range(5):
        with pytest.raises(ServiceError) as exc:
            auth.verify_approver(db, principal_id=cashier, approver_id=manager, pin="482916")
        codes.append(exc.value.status_code)
    assert codes == [403, 403, 403, 403, 429]
    with pytest.raises(ServiceError) as exc:
        auth.verify_approver(db, principal_id=cashier, approver_id=manager, pin=MANAGER_PIN)
    assert exc.value.status_code == 429
    assert fail_logins(db, "Manager", MANAGER_PIN, 1) == [429]


def test_approver_check_refuses_unknown_inactive_or_pinless_users_and_a_broken_key(env):
    db, _, key, _ = env
    owner, manager, cashier = setup(env)
    nopin = add_user(db, "NoPin", "manager")
    gone = auth.create_user(db, "Gone", "manager", OTHER_PIN, actor_id=owner)["id"]
    auth.deactivate_user(db, gone, actor_id=owner)
    for approver in (999, nopin, gone):
        with pytest.raises(ServiceError) as exc:
            auth.verify_approver(db, principal_id=cashier, approver_id=approver, pin=OTHER_PIN)
        assert exc.value.status_code == 403
    key.unlink()
    with pytest.raises(ServiceError) as exc:
        auth.verify_approver(db, principal_id=cashier, approver_id=manager, pin=MANAGER_PIN)
    assert exc.value.status_code == 503


# ---------- storage rules ----------
def test_every_row_auth_adds_to_settings_is_namespaced_and_no_pin_reaches_the_audit_log(env):
    db, path, _, _ = env
    con = sqlite3.connect(path)
    default_keys = {r[0] for r in con.execute("SELECT key FROM settings")}              # the schema's own defaults
    con.close()
    owner, manager, cashier = setup(env)
    auth.login(db, "Owner", OWNER_PIN)
    fail_logins(db, "Cashier", "482916", 5)
    auth.change_own_pin(db, manager, MANAGER_PIN, OTHER_PIN)
    auth.set_pin(db, cashier, "590314", actor_id=owner)
    con = sqlite3.connect(path)
    keys = {r[0] for r in con.execute("SELECT key FROM settings")}
    assert keys - default_keys and all(k.startswith("auth:") for k in keys - default_keys)
    assert default_keys <= keys                                                      # no default setting was touched
    audit = "".join(str(r) for r in con.execute("SELECT user_id, action, reference, details FROM audit_log"))
    con.close()
    for pin in (OWNER_PIN, MANAGER_PIN, CASHIER_PIN, OTHER_PIN, "590314", "482916"):
        assert pin not in audit
    assert "pbkdf2" not in audit
