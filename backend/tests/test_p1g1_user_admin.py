"""Priority 1 / group 1: owner user administration. Written before the code: RED until the changes exist.

Role policy under test: only the Owner administers users. Manager, Cashier and Viewer are refused on every user-admin route,
including the owner-only user list that shows PIN and lock state.

What already existed and is pinned here, not changed: create / deactivate / PIN reset / unlock routes (owner only), the
last-active-owner guard, PIN policy (6 digits, no easy patterns), PBKDF2 hashes, sessions ended on PIN reset or deactivation.
What is new: GET /api/users/admin (owner only: has_pin and locked, never a hash), POST /api/users/{id}/role, a user_created
audit row, a clear 409 for a duplicate name, and an audit row for every administrative action that carries no PIN.
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

OWNER, MANAGER, CASHIER, VIEWER = 1, 2, 3, 4
SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Manager','manager'),(3,'Cashier','cashier'),(4,'Viewer','viewer');
"""
NEW_PIN = "739205"          # a throw-away test PIN; the tests prove it is never stored or logged
OTHER_PIN = "482916"


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "p1g1-users.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(SEED)
    con.commit()
    con.close()
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def audit(db_path, action):
    return [{"user": u, "ref": r, "details": json.loads(d or "{}")}
            for u, r, d in q(db_path, "SELECT user_id, reference, details FROM audit_log WHERE action=? ORDER BY id", (action,))]


def dump_database(db_path) -> str:
    """Every cell of every table as text, so a test can prove a PIN string is nowhere in the database."""
    con = sqlite3.connect(db_path)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return "\n".join(str(row) for t in tables for row in con.execute(f"SELECT * FROM {t}"))
    finally:
        con.close()


def login(client, name, pin):
    with client.raw():
        return client.post("/api/auth/login", json={"name": name, "pin": pin}, headers={"X-AxomKart-Request": "1"})


def as_user(client, uid, method, url, **kwargs):
    with client.acting_as(uid):
        return client.request(method, url, **kwargs)


# ---------- the owner-only list ----------
def test_admin_list_is_owner_only_and_never_shows_a_hash(env):
    client, db = env
    response = as_user(client, OWNER, "GET", "/api/users/admin")
    assert response.status_code == 200, response.text
    rows = {r["name"]: r for r in response.json()}
    assert set(rows) == {"Owner", "Manager", "Cashier", "Viewer"}
    assert set(rows["Cashier"]) == {"id", "name", "role", "active", "has_pin", "locked"}
    assert rows["Cashier"]["has_pin"] is True and rows["Cashier"]["locked"] is False
    assert "pbkdf2" not in response.text and "pin_hash" not in response.text
    for uid in (MANAGER, CASHIER, VIEWER):
        refused = as_user(client, uid, "GET", "/api/users/admin")
        assert refused.status_code == 403, (uid, refused.text)
    with client.anonymous():
        assert client.get("/api/users/admin").status_code == 401


def test_admin_list_flags_a_user_without_a_pin(env):
    client, db = env
    created = as_user(client, OWNER, "POST", "/api/users", json={"name": "Asha", "role": "cashier"})
    assert created.status_code == 201, created.text
    rows = {r["name"]: r for r in as_user(client, OWNER, "GET", "/api/users/admin").json()}
    assert rows["Asha"]["has_pin"] is False and rows["Asha"]["active"] == 1


def test_the_plain_user_list_keeps_its_shape_for_the_checkout_approver_list(env):
    client, db = env
    rows = as_user(client, CASHIER, "GET", "/api/users?active=1").json()
    assert all(set(r) == {"id", "name", "role", "active"} for r in rows)


# ---------- create ----------
def test_owner_creates_a_user_with_every_role_and_it_is_audited_without_a_pin(env):
    client, db = env
    for number, role in enumerate(("owner", "manager", "cashier", "viewer")):
        r = as_user(client, OWNER, "POST", "/api/users", json={"name": f"New {role}", "role": role})
        assert r.status_code == 201, r.text
        assert r.json()["role"] == role and r.json()["active"] == 1
    made = audit(db, "user_created")
    assert [m["details"]["role"] for m in made] == ["owner", "manager", "cashier", "viewer"]
    assert all(m["user"] == OWNER and m["details"]["by"] == OWNER and m["ref"].startswith("user:") for m in made)


def test_create_with_a_pin_lets_that_user_log_in_and_the_pin_is_stored_nowhere(env):
    client, db = env
    r = as_user(client, OWNER, "POST", "/api/users", json={"name": "Ravi", "role": "cashier", "pin": NEW_PIN})
    assert r.status_code == 201, r.text
    assert "pin" not in r.json()
    assert login(client, "Ravi", NEW_PIN).status_code == 200
    assert NEW_PIN not in dump_database(db)
    assert NEW_PIN not in json.dumps(audit(db, "user_created") + audit(db, "pin_set"))
    stored = q(db, "SELECT pin_hash FROM users WHERE name='Ravi'")[0][0]
    assert stored.startswith("pbkdf2_sha256$")


def test_a_user_created_without_a_pin_cannot_log_in_until_the_owner_sets_one(env):
    client, db = env
    as_user(client, OWNER, "POST", "/api/users", json={"name": "Asha", "role": "cashier"})
    assert login(client, "Asha", NEW_PIN).status_code == 401
    uid = q(db, "SELECT id FROM users WHERE name='Asha'")[0][0]
    assert as_user(client, OWNER, "POST", f"/api/users/{uid}/pin", json={"pin": NEW_PIN}).status_code == 200
    assert login(client, "Asha", NEW_PIN).status_code == 200


@pytest.mark.parametrize("uid", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_create_users(env, uid):
    client, db = env
    before = q(db, "SELECT COUNT(*) FROM users")[0][0]
    r = as_user(client, uid, "POST", "/api/users", json={"name": "Sneaky", "role": "owner", "pin": NEW_PIN})
    assert r.status_code == 403, r.text
    assert q(db, "SELECT COUNT(*) FROM users")[0][0] == before
    assert audit(db, "user_created") == []


def test_create_refuses_a_duplicate_name_a_blank_name_a_bad_role_and_a_weak_pin(env):
    client, db = env
    assert as_user(client, OWNER, "POST", "/api/users", json={"name": "Cashier", "role": "cashier"}).status_code == 409
    assert as_user(client, OWNER, "POST", "/api/users", json={"name": "   ", "role": "cashier"}).status_code in (422,)
    assert as_user(client, OWNER, "POST", "/api/users", json={"name": "X", "role": "admin"}).status_code == 422
    weak = as_user(client, OWNER, "POST", "/api/users", json={"name": "Weak", "role": "cashier", "pin": "123456"})
    assert weak.status_code == 422
    assert q(db, "SELECT COUNT(*) FROM users WHERE name IN ('Weak','X')")[0][0] == 0


# ---------- role assignment ----------
def test_owner_changes_a_role_it_takes_effect_at_once_and_is_audited(env):
    client, db = env
    r = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/role", json={"role": "manager"})
    assert r.status_code == 200, r.text
    assert r.json() == {"id": CASHIER, "name": "Cashier", "role": "manager", "active": 1}
    assert q(db, "SELECT role FROM users WHERE id=?", (CASHIER,)) == [("manager",)]
    assert as_user(client, CASHIER, "GET", "/api/auth/me").json()["role"] == "manager"      # same session, new role
    [entry] = audit(db, "user_role_changed")
    assert entry["user"] == OWNER and entry["ref"] == f"user:{CASHIER}"
    assert entry["details"] == {"by": OWNER, "from": "cashier", "to": "manager"}


def test_setting_the_same_role_changes_nothing_and_writes_no_audit(env):
    client, db = env
    r = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/role", json={"role": "cashier"})
    assert r.status_code == 200 and r.json()["role"] == "cashier"
    assert audit(db, "user_role_changed") == []


@pytest.mark.parametrize("uid", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_assign_roles(env, uid):
    client, db = env
    r = as_user(client, uid, "POST", f"/api/users/{uid}/role", json={"role": "owner"})
    assert r.status_code == 403, r.text
    assert q(db, "SELECT role FROM users WHERE id=?", (uid,))[0][0] != "owner"
    assert audit(db, "user_role_changed") == []


def test_role_change_refuses_unknown_roles_unknown_users_and_extra_fields(env):
    client, db = env
    assert as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/role", json={"role": "admin"}).status_code == 422
    assert as_user(client, OWNER, "POST", "/api/users/999/role", json={"role": "viewer"}).status_code == 404
    assert as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/role", json={"role": "viewer", "pin": NEW_PIN}).status_code == 422


def test_the_last_active_owner_cannot_be_demoted_but_one_of_two_can(env):
    client, db = env
    refused = as_user(client, OWNER, "POST", f"/api/users/{OWNER}/role", json={"role": "manager"})
    assert refused.status_code == 409 and "last active owner" in refused.json()["detail"].lower()
    assert q(db, "SELECT role FROM users WHERE id=?", (OWNER,)) == [("owner",)]
    assert audit(db, "user_role_changed") == []
    assert as_user(client, OWNER, "POST", f"/api/users/{MANAGER}/role", json={"role": "owner"}).status_code == 200
    assert as_user(client, OWNER, "POST", f"/api/users/{OWNER}/role", json={"role": "manager"}).status_code == 200
    assert len(audit(db, "user_role_changed")) == 2


# ---------- deactivate ----------
def test_owner_deactivates_a_user_their_session_ends_and_it_is_audited(env):
    client, db = env
    assert as_user(client, CASHIER, "GET", "/api/auth/me").status_code == 200
    r = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/deactivate")
    assert r.status_code == 200 and r.json()["active"] == 0
    assert as_user(client, CASHIER, "GET", "/api/auth/me").status_code == 401
    assert login(client, "Cashier", "593803").status_code == 401
    [entry] = audit(db, "user_deactivated")
    assert entry["user"] == OWNER and entry["details"] == {"by": OWNER} and entry["ref"] == f"user:{CASHIER}"


@pytest.mark.parametrize("uid", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_deactivate_users(env, uid):
    client, db = env
    r = as_user(client, uid, "POST", f"/api/users/{CASHIER}/deactivate")
    assert r.status_code == 403
    assert q(db, "SELECT active FROM users WHERE id=?", (CASHIER,)) == [(1,)]
    assert audit(db, "user_deactivated") == []


def test_the_last_active_owner_cannot_be_deactivated(env):
    client, db = env
    r = as_user(client, OWNER, "POST", f"/api/users/{OWNER}/deactivate")
    assert r.status_code == 409
    assert q(db, "SELECT active FROM users WHERE id=?", (OWNER,)) == [(1,)]


def test_owner_reactivates_a_deactivated_user_with_existing_pin_and_audits_only_a_real_change(env):
    client, db = env
    assert as_user(client, CASHIER, "GET", "/api/auth/me").status_code == 200  # keep a live session token
    assert as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/deactivate").status_code == 200
    assert login(client, "Cashier", "593803").status_code == 401

    restored = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/reactivate")
    assert restored.status_code == 200 and restored.json()["active"] == 1
    assert as_user(client, CASHIER, "GET", "/api/auth/me").status_code == 401  # reactivation must not revive the old session
    assert login(client, "Cashier", "593803").status_code == 200
    [entry] = audit(db, "user_reactivated")
    assert entry["user"] == OWNER and entry["details"] == {"by": OWNER} and entry["ref"] == f"user:{CASHIER}"

    repeated = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/reactivate")
    assert repeated.status_code == 200 and repeated.json()["active"] == 1
    assert len(audit(db, "user_reactivated")) == 1


@pytest.mark.parametrize("uid", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_reactivate_users(env, uid):
    client, db = env
    target = MANAGER if uid == CASHIER else CASHIER
    assert as_user(client, OWNER, "POST", f"/api/users/{target}/deactivate").status_code == 200
    refused = as_user(client, uid, "POST", f"/api/users/{target}/reactivate")
    assert refused.status_code == 403
    assert q(db, "SELECT active FROM users WHERE id=?", (target,)) == [(0,)]
    assert audit(db, "user_reactivated") == []


# ---------- PIN set / reset ----------
def test_owner_resets_a_pin_old_pin_stops_new_pin_works_sessions_end_no_pin_is_logged(env):
    client, db = env
    assert as_user(client, CASHIER, "GET", "/api/auth/me").status_code == 200
    r = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/pin", json={"pin": NEW_PIN})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert as_user(client, CASHIER, "GET", "/api/auth/me").status_code == 401           # old session ended
    assert login(client, "Cashier", "593803").status_code == 401                         # old PIN no longer works
    assert login(client, "Cashier", NEW_PIN).status_code == 200
    [entry] = audit(db, "pin_reset")
    assert entry["user"] == OWNER and entry["details"] == {"by": OWNER} and entry["ref"] == f"user:{CASHIER}"
    assert NEW_PIN not in dump_database(db)


@pytest.mark.parametrize("uid", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_reset_pins(env, uid):
    client, db = env
    before = q(db, "SELECT pin_hash FROM users WHERE id=?", (OWNER,))
    r = as_user(client, uid, "POST", f"/api/users/{OWNER}/pin", json={"pin": NEW_PIN})
    assert r.status_code == 403
    assert q(db, "SELECT pin_hash FROM users WHERE id=?", (OWNER,)) == before
    assert audit(db, "pin_reset") == []


@pytest.mark.parametrize("pin", ["12345", "1234567", "abcdef", "111111", "123456", "654321", "121212", ""])
def test_pin_reset_refuses_weak_or_malformed_pins_and_changes_nothing(env, pin):
    client, db = env
    before = q(db, "SELECT pin_hash FROM users WHERE id=?", (CASHIER,))
    r = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/pin", json={"pin": pin})
    assert r.status_code == 422
    assert q(db, "SELECT pin_hash FROM users WHERE id=?", (CASHIER,)) == before
    assert audit(db, "pin_reset") == []


# ---------- lock and unlock ----------
def test_five_wrong_pins_lock_a_user_the_owner_sees_it_and_unlocks_it(env):
    client, db = env
    codes = [login(client, "Cashier", OTHER_PIN).status_code for _ in range(5)]
    assert codes[-1] == 429
    assert login(client, "Cashier", "593803").status_code == 429                         # even the right PIN is refused while locked
    rows = {r["name"]: r for r in as_user(client, OWNER, "GET", "/api/users/admin").json()}
    assert rows["Cashier"]["locked"] is True and rows["Owner"]["locked"] is False
    r = as_user(client, OWNER, "POST", f"/api/users/{CASHIER}/unlock")
    assert r.status_code == 200
    assert login(client, "Cashier", "593803").status_code == 200
    rows = {r["name"]: r for r in as_user(client, OWNER, "GET", "/api/users/admin").json()}
    assert rows["Cashier"]["locked"] is False
    [entry] = audit(db, "user_unlocked")
    assert entry["user"] == OWNER and entry["details"] == {"by": OWNER}
    assert OTHER_PIN not in dump_database(db)


@pytest.mark.parametrize("uid", [MANAGER, CASHIER, VIEWER])
def test_only_the_owner_can_unlock(env, uid):
    client, db = env
    for _ in range(5):
        login(client, "Cashier", OTHER_PIN)
    r = as_user(client, uid, "POST", f"/api/users/{CASHIER}/unlock")
    assert r.status_code == 403
    assert login(client, "Cashier", "593803").status_code == 429
    assert audit(db, "user_unlocked") == []


def test_a_locked_approver_is_unlocked_by_the_owner_and_can_approve_again(env):
    client, db = env
    for _ in range(5):
        login(client, "Manager", OTHER_PIN)
    assert login(client, "Manager", "593802").status_code == 429
    assert as_user(client, OWNER, "POST", f"/api/users/{MANAGER}/unlock").status_code == 200
    assert login(client, "Manager", "593802").status_code == 200


# ---------- the whole administrative history in one place ----------
def test_a_full_administration_round_leaves_one_audit_row_per_action_and_no_pin_anywhere(env):
    client, db = env
    as_user(client, OWNER, "POST", "/api/users", json={"name": "Ravi", "role": "viewer", "pin": NEW_PIN})
    rid = q(db, "SELECT id FROM users WHERE name='Ravi'")[0][0]
    as_user(client, OWNER, "POST", f"/api/users/{rid}/role", json={"role": "cashier"})
    as_user(client, OWNER, "POST", f"/api/users/{rid}/pin", json={"pin": OTHER_PIN})
    as_user(client, OWNER, "POST", f"/api/users/{rid}/unlock")
    as_user(client, OWNER, "POST", f"/api/users/{rid}/deactivate")
    actions = [a for (a,) in q(db, "SELECT action FROM audit_log WHERE reference=? ORDER BY id", (f"user:{rid}",))]
    assert actions == ["user_created", "pin_set", "user_role_changed", "pin_reset", "user_unlocked", "user_deactivated"]
    everything = dump_database(db)
    assert NEW_PIN not in everything and OTHER_PIN not in everything
    with pytest.raises(sqlite3.DatabaseError):
        q(db, "UPDATE audit_log SET details='x'")                                        # the log stays append-only
