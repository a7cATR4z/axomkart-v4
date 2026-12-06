"""M3 authentication: salted PIN hashes, login sessions, lockout, approver PIN checks and user administration.

Storage inside the frozen schema (no table or column was added):
- users.pin_hash        "pbkdf2_sha256$v1$<iterations>$<salt>$<hash>" (PBKDF2-HMAC-SHA256 over HMAC(pepper, PIN)).
- settings rows         namespaced "auth:": sessions ("auth:session:<sha256 of the token>"), lockouts ("auth:lock:<user id>")
                        and a key check ("auth:key_check"). Only the SHA-256 of a session token is stored, never the token.
- audit_log             successful logins, lockouts, logouts, PIN changes and resets, and owner administration. Failed attempts
                        are NOT logged one by one, so they cannot flood the append-only log.
The pepper (a random key) lives in a file outside the database (backend/data/auth.key, gitignored). A database restored
without that key cannot authenticate anything and says so; the key must travel with every backup of the database.

Nothing in this module returns, logs or audits a PIN or a hash.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from pathlib import Path

from app.services import c6_support
from app.services.errors import ServiceError
from app.services.ledger import atomic

HASH_PREFIX, HASH_VERSION = "pbkdf2_sha256", "v1"
PRODUCTION_ITERATIONS = 600_000
MIN_ITERATIONS = 1_000
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
IDLE_SECONDS = 30 * 60
ABSOLUTE_SECONDS = 12 * 3600
TOUCH_SECONDS = 60
ROLES = ("owner", "manager", "cashier", "viewer")
KEY_ENV = "AXOMKART_AUTH_KEY_FILE"
_test_iterations = None     # set in-process by the test suite only (see iterations()); no environment variable or setting reaches it
DEFAULT_KEY_FILE = Path(__file__).resolve().parents[2] / "data" / "auth.key"
GENERIC_LOGIN_ERROR = "Wrong name or PIN"
LOCKED_MESSAGE = "Too many wrong PINs for this user. Try again in 15 minutes, or ask the owner to unlock."
KEY_MESSAGES = {
    "key_missing": "The authentication key file is missing, so nobody can sign in. Restore the key file that was backed up with this "
                   "database (see README), or ask the owner to run the emergency reset.",
    "key_mismatch": "The authentication key file does not match this database, so nobody can sign in. Restore the key file that was "
                    "backed up with this database (see README), or ask the owner to run the emergency reset.",
}


def now() -> float:
    return time.time()


# ---------- PIN policy and hashing ----------
def validate_pin(pin) -> None:
    """Six ASCII digits, not all the same, not a run (123456, 654321), not a repeated block (121212, 123123)."""
    if not isinstance(pin, str) or len(pin) != 6 or not pin.isascii() or not pin.isdigit():
        raise ServiceError(422, "The PIN must be exactly 6 digits.")
    digits = [int(c) for c in pin]
    steps = {digits[i + 1] - digits[i] for i in range(5)}
    if len(set(digits)) == 1 or steps == {1} or steps == {-1} or pin[:2] * 3 == pin or pin[:3] * 2 == pin:
        raise ServiceError(422, "That PIN is too easy to guess (repeated digits, a run such as 123456, or a repeated block). Choose another.")


def _test_override() -> int | None:
    """A lower iteration count for the test suite. It can only be set by code running in the same process (the tests assign
    auth._test_iterations) and is honoured only while pytest is imported, so a normal app run, whatever its environment or
    configuration, always uses the 600,000 floor."""
    if _test_iterations is not None and "pytest" in sys.modules and int(_test_iterations) >= MIN_ITERATIONS:
        return int(_test_iterations)
    return None


def iterations() -> int:
    """Iterations for every new hash: always 600,000 outside the test suite."""
    return _test_override() or PRODUCTION_ITERATIONS


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _derive(pin: str, pepper: bytes, salt: bytes, rounds: int) -> bytes:
    material = hmac.new(pepper, pin.encode("ascii", "ignore"), hashlib.sha256).digest()
    return hashlib.pbkdf2_hmac("sha256", material, salt, rounds, dklen=32)


def hash_pin(pin: str, pepper: bytes) -> str:
    rounds = iterations()
    salt = secrets.token_bytes(16)
    return "$".join([HASH_PREFIX, HASH_VERSION, str(rounds), _b64(salt), _b64(_derive(pin, pepper, salt, rounds))])


def verify_pin(pin, stored, pepper: bytes) -> bool:
    if not isinstance(pin, str) or not isinstance(stored, str) or not pin.isascii():
        return False
    parts = stored.split("$")
    if len(parts) != 5 or parts[0] != HASH_PREFIX or parts[1] != HASH_VERSION or not parts[2].isdigit():
        return False
    rounds = int(parts[2])
    if not iterations() <= rounds <= 10_000_000:          # the floor is enforced on stored hashes too: a weaker hash never verifies
        return False
    try:
        salt, expected = _unb64(parts[3]), _unb64(parts[4])
    except ValueError:
        return False
    return hmac.compare_digest(_derive(pin, pepper, salt, rounds), expected)


def _burn_time(pin) -> None:
    """Spend the same time as a real check so unknown or inactive names are not distinguishable by speed."""
    _derive(pin if isinstance(pin, str) and pin.isascii() else "", b"\0" * 32, b"\0" * 16, iterations())


# ---------- key file ----------
def key_path() -> Path:
    return Path(os.environ.get(KEY_ENV) or DEFAULT_KEY_FILE)


def create_key_file(path: Path) -> None:
    """New random key, owner-only permissions where the OS supports them. Never overwrites (raises FileExistsError)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(secrets.token_hex(32) + "\n")


def load_pepper() -> bytes | None:
    try:
        text = key_path().read_text(encoding="ascii").strip()
        raw = bytes.fromhex(text)
    except (OSError, ValueError):
        return None
    return raw if len(raw) == 32 else None


def key_check_value(pepper: bytes) -> str:
    return hmac.new(pepper, b"axomkart-auth-key-check-v1", hashlib.sha256).hexdigest()


def auth_state(db) -> str:
    """not_configured (no PIN anywhere) | ready | key_missing | key_mismatch."""
    if db.one("SELECT 1 AS x FROM users WHERE pin_hash IS NOT NULL LIMIT 1") is None:
        return "not_configured"
    pepper = load_pepper()
    if pepper is None:
        return "key_missing"
    row = db.one("SELECT value FROM settings WHERE key = :k", {"k": "auth:key_check"})
    if row is None or not hmac.compare_digest(str(row["value"]), key_check_value(pepper)):
        return "key_mismatch"
    return "ready"


def _require_ready(db, *, for_session: bool = False) -> bytes:
    state = auth_state(db)
    if state == "ready":
        return load_pepper()
    if state == "not_configured":
        if for_session:
            raise ServiceError(401, "Login required")
        raise ServiceError(503, "No PIN has been set up yet. Run the local setup tool: tools\\m3_auth_admin.py setup-owner")
    raise ServiceError(503, KEY_MESSAGES[state])


# ---------- settings-row helpers ----------
def _put(db, key: str, value) -> None:
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (:k, :v)", {"k": key, "v": value})


def _audit(db, user_id, action: str, reference: str, details: dict | None = None) -> None:
    c6_support.audit(db, user_id=user_id, action=action, reference=reference, details=details or {})


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _sessions(db):
    for row in db.all("SELECT key, value FROM settings WHERE key LIKE :p", {"p": "auth:session:%"}):
        try:
            data = json.loads(row["value"])
            yield row["key"], data
        except (TypeError, ValueError):
            yield row["key"], None


def _expired(data, t: float) -> bool:
    return data is None or t - data["c"] > ABSOLUTE_SECONDS or t - data["l"] > IDLE_SECONDS


def _purge_expired(db) -> None:
    t = now()
    for key, data in list(_sessions(db)):
        if _expired(data, t):
            db.execute("DELETE FROM settings WHERE key = :k", {"k": key})


def _revoke_user(db, user_id: int) -> int:
    count = 0
    for key, data in list(_sessions(db)):
        if data is None or data["u"] == user_id:
            db.execute("DELETE FROM settings WHERE key = :k", {"k": key})
            count += 1
    return count


def _read_lock(db, user_id: int) -> tuple[int, float]:
    row = db.one("SELECT value FROM settings WHERE key = :k", {"k": f"auth:lock:{user_id}"})
    if row is None:
        return 0, 0.0
    try:
        data = json.loads(row["value"])
        return int(data["fails"]), float(data["until"])
    except (TypeError, ValueError, KeyError):
        return 0, 0.0


def _write_lock(db, user_id: int, fails: int, until: float) -> None:
    _put(db, f"auth:lock:{user_id}", json.dumps({"fails": fails, "until": until}))


def _clear_lock(db, user_id: int) -> None:
    db.execute("DELETE FROM settings WHERE key = :k", {"k": f"auth:lock:{user_id}"})


def _check_pin(db, user_id: int, stored_hash: str, pin, pepper: bytes, source: str) -> str:
    """Inside an open write transaction. Returns ok | bad | locked | just_locked. Never raises, so the caller can commit the count."""
    t = now()
    fails, until = _read_lock(db, user_id)
    if until > t:
        return "locked"                                   # no hashing, no counting while locked
    if until:
        fails = 0                                         # the lock has run out: a fresh set of attempts
    if verify_pin(pin, stored_hash, pepper):
        _clear_lock(db, user_id)
        return "ok"
    fails += 1
    if fails >= MAX_FAILURES:
        _write_lock(db, user_id, 0, t + LOCK_SECONDS)
        _audit(db, user_id, "login_locked", f"user:{user_id}", {"source": source, "minutes": LOCK_SECONDS // 60})
        return "just_locked"
    _write_lock(db, user_id, fails, 0.0)
    return "bad"


def _fail(outcome: str, wrong: tuple[int, str]) -> None:
    if outcome in ("locked", "just_locked"):
        raise ServiceError(429, LOCKED_MESSAGE)
    raise ServiceError(*wrong)


# ---------- login, sessions ----------
def login(db, name, pin) -> dict:
    pepper = _require_ready(db)
    outcome, token, user = "invalid", None, None
    with atomic(db, immediate=True):
        _purge_expired(db)
        row = db.one("SELECT id, name, role, pin_hash, active FROM users WHERE name = :n", {"n": name}) if isinstance(name, str) else None
        if row is None or not row["active"] or not row["pin_hash"]:
            _burn_time(pin)
        else:
            outcome = _check_pin(db, row["id"], row["pin_hash"], pin, pepper, "login")
            if outcome == "ok":
                token, t = secrets.token_urlsafe(32), now()
                _put(db, f"auth:session:{token_hash(token)}", json.dumps({"u": row["id"], "c": t, "l": t}))
                _audit(db, row["id"], "login_ok", f"user:{row['id']}")
                user = {"id": row["id"], "name": row["name"], "role": row["role"]}
    if outcome != "ok":
        _fail(outcome, (401, GENERIC_LOGIN_ERROR))
    return {"token": token, "user": user}


def authenticate_session(db, token) -> dict:
    if not token or not isinstance(token, str):
        raise ServiceError(401, "Login required")
    _require_ready(db, for_session=True)
    key = f"auth:session:{token_hash(token)}"
    row = db.one("SELECT value FROM settings WHERE key = :k", {"k": key})
    if row is None:
        raise ServiceError(401, "Login required")
    try:
        data = json.loads(row["value"])
    except (TypeError, ValueError):
        data = None
    t = now()
    user = db.one("SELECT id, name, role, active FROM users WHERE id = :i", {"i": data["u"]}) if data else None
    if _expired(data, t) or user is None or not user["active"]:
        db.execute("DELETE FROM settings WHERE key = :k", {"k": key})
        db.commit()
        raise ServiceError(401, "Your session has ended. Please log in again.")
    if t - data["l"] >= TOUCH_SECONDS:
        data["l"] = t
        try:
            db.execute("UPDATE settings SET value = :v WHERE key = :k", {"v": json.dumps(data), "k": key})
            db.commit()
        except db.operational_errors:
            db.rollback()                                 # a busy store must not fail a read; the idle clock just is not refreshed
    return {"id": user["id"], "name": user["name"], "role": user["role"], "session": token_hash(token)}


def logout(db, token) -> None:
    if not token or not isinstance(token, str):
        return
    key = f"auth:session:{token_hash(token)}"
    with atomic(db):
        row = db.one("SELECT value FROM settings WHERE key = :k", {"k": key})
        if row is not None:
            try:
                user_id = json.loads(row["value"])["u"]
            except (TypeError, ValueError, KeyError):
                user_id = None
            db.execute("DELETE FROM settings WHERE key = :k", {"k": key})
            _audit(db, user_id, "logout", f"user:{user_id}")


def revoke_all_sessions(db, *, actor_id: int) -> int:
    with atomic(db, immediate=True):
        rows = list(_sessions(db))
        db.execute("DELETE FROM settings WHERE key LIKE :p", {"p": "auth:session:%"})
        _audit(db, actor_id, "sessions_revoked_all", "all", {"sessions": len(rows)})
    return len(rows)


def login_names(db) -> dict:
    names = [r["name"] for r in db.all("SELECT name FROM users WHERE active = 1 AND pin_hash IS NOT NULL ORDER BY name")]
    return {"state": auth_state(db), "names": names}


# ---------- approvals by another user ----------
def verify_approver(db, *, principal_id: int, approver_id: int, pin) -> None:
    """The logged-in user approving as themselves needs nothing more. Anyone else must give their own PIN."""
    if approver_id == principal_id:
        return
    pepper = _require_ready(db)
    if not isinstance(pin, str) or not pin:
        raise ServiceError(403, "Approval by another user needs that person's own PIN (approver_pin).")
    outcome = "invalid"
    with atomic(db, immediate=True):
        row = db.one("SELECT id, pin_hash, active FROM users WHERE id = :i", {"i": approver_id})
        if row is None or not row["active"] or not row["pin_hash"]:
            _burn_time(pin)
        else:
            outcome = _check_pin(db, row["id"], row["pin_hash"], pin, pepper, "approver")
    if outcome != "ok":
        _fail(outcome, (403, "The approver's PIN is not correct."))


def verify_approver_in_transaction(db, *, approver_id: int, pin) -> tuple[int, str] | None:
    """Verify another user's PIN inside a caller-owned write transaction.

    Return an HTTP error instead of raising so the caller can commit any PIN lockout updates before refusing the sale.
    """
    if not isinstance(pin, str) or not pin:
        return 403, "Approval by another user needs that person's own PIN (approver_pin)."
    pepper = _require_ready(db)
    row = db.one("SELECT id, pin_hash, active FROM users WHERE id = :i", {"i": approver_id})
    if row is None or not row["active"] or not row["pin_hash"]:
        _burn_time(pin)
        return 403, "The approver's PIN is not correct."
    outcome = _check_pin(db, row["id"], row["pin_hash"], pin, pepper, "approver")
    if outcome == "ok":
        return None
    if outcome in ("locked", "just_locked"):
        return 429, LOCKED_MESSAGE
    return 403, "The approver's PIN is not correct."


# ---------- PIN changes, unlock, users ----------
def _user_or_404(db, user_id: int) -> dict:
    row = db.one("SELECT id, name, role, active FROM users WHERE id = :i", {"i": user_id})
    if row is None:
        raise ServiceError(404, "User not found")
    return row


def _pepper_for_writes() -> bytes:
    pepper = load_pepper()
    if pepper is None:
        raise ServiceError(503, KEY_MESSAGES["key_missing"])
    return pepper


def set_pin(db, user_id: int, pin, *, actor_id: int) -> None:
    """Owner resets (or first sets) a user's PIN. Ends that user's sessions and clears their lock."""
    validate_pin(pin)
    pepper = _pepper_for_writes()
    with atomic(db, immediate=True):
        _user_or_404(db, user_id)
        db.execute("UPDATE users SET pin_hash = :h WHERE id = :i", {"h": hash_pin(pin, pepper), "i": user_id})
        _revoke_user(db, user_id)
        _clear_lock(db, user_id)
        _audit(db, actor_id, "pin_reset", f"user:{user_id}", {"by": actor_id})


def change_own_pin(db, user_id: int, current_pin, new_pin) -> None:
    validate_pin(new_pin)
    pepper = _require_ready(db)
    outcome = "invalid"
    with atomic(db, immediate=True):
        row = db.one("SELECT id, pin_hash, active FROM users WHERE id = :i", {"i": user_id})
        if row is not None and row["active"] and row["pin_hash"]:
            outcome = _check_pin(db, user_id, row["pin_hash"], current_pin, pepper, "pin_change")
            if outcome == "ok":
                db.execute("UPDATE users SET pin_hash = :h WHERE id = :i", {"h": hash_pin(new_pin, pepper), "i": user_id})
                _revoke_user(db, user_id)
                _audit(db, user_id, "pin_changed", f"user:{user_id}")
    if outcome != "ok":
        _fail(outcome, (403, "The current PIN is not correct."))


def unlock_user(db, user_id: int, *, actor_id: int) -> None:
    with atomic(db, immediate=True):
        _user_or_404(db, user_id)
        _clear_lock(db, user_id)
        _audit(db, actor_id, "user_unlocked", f"user:{user_id}", {"by": actor_id})


def deactivate_user(db, user_id: int, *, actor_id: int) -> dict:
    with atomic(db, immediate=True):
        target = _user_or_404(db, user_id)
        if target["role"] == "owner" and target["active"]:
            others = db.one("SELECT COUNT(*) AS n FROM users WHERE role = 'owner' AND active = 1 AND id <> :i", {"i": user_id})["n"]
            if others == 0:
                raise ServiceError(409, "The last active owner cannot be deactivated. Add or reactivate another owner first.")
        db.execute("UPDATE users SET active = 0 WHERE id = :i", {"i": user_id})
        _revoke_user(db, user_id)
        _clear_lock(db, user_id)
        _audit(db, actor_id, "user_deactivated", f"user:{user_id}", {"by": actor_id})
    return db.one("SELECT id, name, role, active FROM users WHERE id = :i", {"i": user_id})


def reactivate_user(db, user_id: int, *, actor_id: int) -> dict:
    """Restore a deactivated user's access. The owner must perform this; audit only a real state change."""
    with atomic(db, immediate=True):
        target = _user_or_404(db, user_id)
        if not target["active"]:
            db.execute("UPDATE users SET active = 1 WHERE id = :i", {"i": user_id})
            _audit(db, actor_id, "user_reactivated", f"user:{user_id}", {"by": actor_id})
    return db.one("SELECT id, name, role, active FROM users WHERE id = :i", {"i": user_id})


def admin_list(db) -> list[dict]:
    """Owner's user list: who exists, their role, whether a PIN is set and whether they are locked out right now."""
    t = now()
    rows = db.all("SELECT id, name, role, active, pin_hash IS NOT NULL AS has_pin FROM users ORDER BY id")
    return [{"id": r["id"], "name": r["name"], "role": r["role"], "active": r["active"], "has_pin": bool(r["has_pin"]),
             "locked": _read_lock(db, r["id"])[1] > t} for r in rows]


def set_role(db, user_id: int, role, *, actor_id: int) -> dict:
    """Owner assigns a role. The same role is a no-change. The last active owner cannot be given another role."""
    if role not in ROLES:
        raise ServiceError(422, "Role must be one of: " + ", ".join(ROLES))
    with atomic(db, immediate=True):
        target = _user_or_404(db, user_id)
        if target["role"] != role:
            if target["role"] == "owner" and target["active"]:
                others = db.one("SELECT COUNT(*) AS n FROM users WHERE role = 'owner' AND active = 1 AND id <> :i", {"i": user_id})["n"]
                if others == 0:
                    raise ServiceError(409, "The last active owner cannot be given another role. Make someone else an owner first.")
            db.execute("UPDATE users SET role = :r WHERE id = :i", {"r": role, "i": user_id})
            _audit(db, actor_id, "user_role_changed", f"user:{user_id}", {"by": actor_id, "from": target["role"], "to": role})
    return db.one("SELECT id, name, role, active FROM users WHERE id = :i", {"i": user_id})


def create_user(db, name, role, pin, *, actor_id: int) -> dict:
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        raise ServiceError(422, "A name is required.")
    if role not in ROLES:
        raise ServiceError(422, "Role must be one of: " + ", ".join(ROLES))
    pepper = None
    if pin is not None:
        validate_pin(pin)
        pepper = _pepper_for_writes()
    with atomic(db, immediate=True):
        uid = db.execute("INSERT INTO users(name, role, pin_hash) VALUES (:n, :r, :h)",
                         {"n": name, "r": role, "h": hash_pin(pin, pepper) if pin is not None else None}).lastrowid
        _audit(db, actor_id, "user_created", f"user:{uid}", {"by": actor_id, "role": role})
        if pin is not None:
            _audit(db, actor_id, "pin_set", f"user:{uid}", {"by": actor_id})
    return {"id": uid, "name": name, "role": role, "active": 1}


# ---------- local administration (used by tools/m3_auth_admin.py; no HTTP route reaches these) ----------
def _owner_target(db, name):
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        raise ServiceError(422, "A name is required.")
    return name, db.one("SELECT id, name, role, active FROM users WHERE name = :n", {"n": name})


def setup_owner(db, name, pin) -> dict:
    """First-owner setup. Allowed only while NO user has a PIN: creates the owner or sets the PIN of the named existing owner."""
    validate_pin(pin)
    name, user = _owner_target(db, name)
    with atomic(db, immediate=True):
        if db.one("SELECT 1 AS x FROM users WHERE pin_hash IS NOT NULL LIMIT 1"):
            raise ServiceError(409, "PINs already exist, so first-owner setup is closed. Use the emergency reset if the owner is locked out.")
        if user is not None and (user["role"] != "owner" or not user["active"]):
            raise ServiceError(409, f"'{name}' exists but is not an active owner; choose the owner's name.")
        pepper = load_pepper()
        if pepper is None:
            try:
                create_key_file(key_path())
            except FileExistsError as exc:
                raise ServiceError(409, f"{key_path()} exists but is not a valid key; move it away and run setup again.") from exc
            pepper = load_pepper()
        if user is None:
            uid = db.execute("INSERT INTO users(name, role, pin_hash) VALUES (:n, 'owner', :h)",
                             {"n": name, "h": hash_pin(pin, pepper)}).lastrowid
        else:
            uid = user["id"]
            db.execute("UPDATE users SET pin_hash = :h WHERE id = :i", {"h": hash_pin(pin, pepper), "i": uid})
        _put(db, "auth:key_check", key_check_value(pepper))
        _audit(db, uid, "owner_setup", f"user:{uid}", {"created": user is None})
    return {"user_id": uid, "created": user is None}


def emergency_reset_owner_pin(db, name, pin, *, new_key: bool = False) -> dict:
    """Local-machine recovery for an owner who cannot log in.

    With a working key: sets the named owner's PIN, clears the lock and ends that owner's sessions.
    With a missing or wrong key: refuses unless new_key=True, which starts a NEW key, discards EVERY user's PIN (each must be
    set again by the owner), ends every session and then sets this owner's PIN.
    """
    validate_pin(pin)
    name, user = _owner_target(db, name)
    state = auth_state(db)
    if state == "not_configured":
        raise ServiceError(409, "No PIN exists yet. Use setup-owner for the first owner.")
    if user is None or user["role"] != "owner" or not user["active"]:
        raise ServiceError(409, f"'{name}' is not an active owner.")
    if state != "ready" and not new_key:
        raise ServiceError(409, KEY_MESSAGES[state] + " Pass --new-key to discard every PIN and start a new key.")
    with atomic(db, immediate=True):
        if state != "ready":
            path = key_path()
            if path.exists():
                path.rename(path.with_name(path.name + f".old-{int(now())}"))
            create_key_file(path)
            db.execute("UPDATE users SET pin_hash = NULL")
            db.execute("DELETE FROM settings WHERE key LIKE :p", {"p": "auth:lock:%"})
            db.execute("DELETE FROM settings WHERE key LIKE :p", {"p": "auth:session:%"})
        pepper = load_pepper()
        db.execute("UPDATE users SET pin_hash = :h WHERE id = :i", {"h": hash_pin(pin, pepper), "i": user["id"]})
        _revoke_user(db, user["id"])
        _clear_lock(db, user["id"])
        _put(db, "auth:key_check", key_check_value(pepper))
        _audit(db, user["id"], "owner_pin_reset_cli", f"user:{user['id']}", {"new_key": state != "ready"})
    return {"user_id": user["id"], "new_key": state != "ready"}


def unlock_by_name(db, name) -> dict:
    name, user = _owner_target(db, name)
    if user is None:
        raise ServiceError(404, "User not found")
    unlock_user(db, user["id"], actor_id=user["id"])
    return {"user_id": user["id"]}
