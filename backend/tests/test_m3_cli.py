"""M3: the local administration tool (first-owner setup, emergency reset, unlock, status). No HTTP route can do any of this."""
import contextlib
import os
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "tools"))

import m3_auth_admin as cli  # noqa: E402
from app.services import auth  # noqa: E402
from test_m3_auth_service import CASHIER_PIN, MANAGER_PIN, OTHER_PIN, OWNER_PIN, db_env, env, fail_logins, settings_rows  # noqa: E402,F401


def run(env_tuple, *argv, pins=()):
    """Run the tool against the test database; returns (exit code, printed lines)."""
    db = env_tuple[0]
    lines, queue = [], list(pins)

    @contextlib.contextmanager
    def factory():
        yield db

    code = cli.main(list(argv), pin_reader=lambda _prompt: queue.pop(0), db_factory=factory, out=lines.append)
    return code, "\n".join(lines)


def test_setup_owner_creates_the_first_owner_and_says_to_back_up_the_key(env):
    code, text = run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OWNER_PIN])
    assert code == 0 and "back up" in text.lower() and str(env[2]) in text
    assert OWNER_PIN not in text
    assert auth.login(env[0], "Owner", OWNER_PIN)["user"]["role"] == "owner"


def test_setup_owner_needs_the_pin_typed_twice_the_same(env):
    code, text = run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OTHER_PIN])
    assert code == 1 and "do not match" in text.lower()
    assert env[0].one("SELECT COUNT(*) AS n FROM users")["n"] == 0


def test_setup_owner_is_refused_once_pins_exist(env):
    run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OWNER_PIN])
    code, text = run(env, "setup-owner", "--name", "Second", pins=[OTHER_PIN, OTHER_PIN])
    assert code == 1 and "closed" in text.lower()
    assert env[0].one("SELECT COUNT(*) AS n FROM users")["n"] == 1


def test_a_weak_pin_is_refused_with_the_reason(env):
    code, text = run(env, "setup-owner", "--name", "Owner", pins=["123456", "123456"])
    assert code == 1 and "too easy" in text.lower()


def test_emergency_reset_sets_a_new_owner_pin_and_ends_sessions(env):
    db = env[0]
    run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OWNER_PIN])
    token = auth.login(db, "Owner", OWNER_PIN)["token"]
    fail_logins(db, "Owner", "482916", 5)                                             # locked out
    code, text = run(env, "emergency-reset", "--name", "Owner", pins=[OTHER_PIN, OTHER_PIN])
    assert code == 0 and "new key" not in text.lower()
    with pytest.raises(Exception):
        auth.authenticate_session(db, token)
    assert auth.login(db, "Owner", OTHER_PIN)["user"]["id"] == 1


def test_emergency_reset_with_a_lost_key_refuses_unless_asked_to_start_over(env):
    db, _, key, _ = env
    run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OWNER_PIN])
    auth.create_user(db, "Cashier", "cashier", CASHIER_PIN, actor_id=1)
    key.unlink()
    code, text = run(env, "emergency-reset", "--name", "Owner", pins=[OTHER_PIN, OTHER_PIN])
    assert code == 1 and "--new-key" in text
    assert db.one("SELECT COUNT(*) AS n FROM users WHERE pin_hash IS NOT NULL")["n"] == 2          # nothing was discarded
    code, text = run(env, "emergency-reset", "--name", "Owner", "--new-key", pins=[OTHER_PIN, OTHER_PIN])
    assert code == 0 and "every other user" in text.lower()
    assert auth.login(db, "Owner", OTHER_PIN)["user"]["role"] == "owner"
    assert db.one("SELECT pin_hash FROM users WHERE name = 'Cashier'")["pin_hash"] is None          # must be set again by the owner
    assert auth.auth_state(db) == "ready"


def test_emergency_reset_refuses_a_non_owner(env):
    db = env[0]
    run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OWNER_PIN])
    auth.create_user(db, "Manager", "manager", MANAGER_PIN, actor_id=1)
    code, text = run(env, "emergency-reset", "--name", "Manager", pins=[OTHER_PIN, OTHER_PIN])
    assert code == 1 and "not an active owner" in text
    assert auth.login(db, "Manager", MANAGER_PIN)                                       # unchanged


def test_unlock_clears_a_lock_by_name(env):
    db = env[0]
    run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OWNER_PIN])
    auth.create_user(db, "Cashier", "cashier", CASHIER_PIN, actor_id=1)
    fail_logins(db, "Cashier", "482916", 5)
    code, _ = run(env, "unlock", "--name", "Cashier")
    assert code == 0 and auth.login(db, "Cashier", CASHIER_PIN)
    assert run(env, "unlock", "--name", "Nobody")[0] == 1


def test_status_reports_the_state_and_never_prints_secrets(env):
    code, text = run(env, "status")
    assert code == 0 and "not_configured" in text
    run(env, "setup-owner", "--name", "Owner", pins=[OWNER_PIN, OWNER_PIN])
    code, text = run(env, "status")
    assert "ready" in text and str(env[2].read_text().strip()) not in text and "pbkdf2" not in text
    env[2].unlink()
    assert "key_missing" in run(env, "status")[1]


def test_unknown_commands_and_missing_names_are_usage_errors(env):
    assert run(env, "nonsense")[0] == 2
    assert run(env, "setup-owner")[0] == 2
