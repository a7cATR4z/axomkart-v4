"""Test helper for M3: a TestClient that logs in through the REAL login API (cookie session, CSRF header, real lockout rules).

Nothing in production code is bypassed. The helper only
  * seeds a throw-away key file and a known PIN for each seeded test user (the same data a first-owner setup would create),
  * logs each user in through POST /api/auth/login and keeps one session cookie per user,
  * and sends every request as the user the old request body named (cashier_id, user_id, closed_by, voided_by), removing that
    field from the body because the server no longer accepts caller-supplied identities.
Approvals by another person (approved_by / override_by) get that person's PIN as approver_pin, as the real flow requires.

Tests that need exact control use client.acting_as(id), client.anonymous() or client.raw().
"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.services import auth

COOKIE = "axomkart_session"
CSRF = {"X-AxomKart-Request": "1"}
ACTOR_FIELDS = ("cashier_id", "user_id", "closed_by", "voided_by")
APPROVER_FIELDS = ("approved_by", "override_by")


def pin_for(user_id: int) -> str:
    """A throw-away test PIN per user id (never a real PIN): 593801, 593802, ..."""
    return f"5938{user_id:02d}"


def ensure_pins(db_path) -> None:
    """Give every user without a real hash the PIN from pin_for(), and make sure the key check row matches the key file."""
    pepper = auth.load_pepper()
    con = sqlite3.connect(db_path)
    try:
        for uid, stored in con.execute("SELECT id, pin_hash FROM users").fetchall():
            if not (stored or "").startswith("pbkdf2_sha256$"):
                con.execute("UPDATE users SET pin_hash = ? WHERE id = ?", (auth.hash_pin(pin_for(uid), pepper), uid))
        con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('auth:key_check', ?)", (auth.key_check_value(pepper),))
        con.commit()
    finally:
        con.close()


class AuthClient(TestClient):
    def __init__(self, app, db_path, **kwargs):
        super().__init__(app, base_url="http://127.0.0.1", **kwargs)     # the app only answers loopback host names
        self.db_path = str(db_path)
        self._tokens: dict[int, str] = {}
        self._forced = None
        self._anonymous = False
        self._raw = False

    # ----- test-side data helpers -----
    def _query(self, sql, params=()):
        con = sqlite3.connect(self.db_path)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()

    def seed_user(self, name, role, active=1) -> int:
        """Create a user directly in the database (as a first-owner setup would), give them a test PIN and log them in."""
        con = sqlite3.connect(self.db_path)
        uid = con.execute("INSERT INTO users(name, role, active) VALUES (?, ?, ?)", (name, role, active)).lastrowid
        con.commit()
        con.close()
        ensure_pins(self.db_path)
        self.token_for(uid)
        return uid

    # ----- sessions -----
    def login_all(self) -> None:
        for (uid,) in self._query("SELECT id FROM users WHERE active = 1"):
            self.token_for(uid)

    def token_for(self, user_id):
        if user_id in self._tokens:
            return self._tokens[user_id]
        rows = self._query("SELECT name, active FROM users WHERE id = ?", (user_id,)) if isinstance(user_id, int) else []
        if not rows or not rows[0][1]:
            return None                                                     # unknown or inactive: nobody can log in as them
        response = super().request("POST", "/api/auth/login", json={"name": rows[0][0], "pin": pin_for(user_id)}, headers=dict(CSRF))
        token = response.cookies.get(COOKIE) if response.status_code == 200 else None
        self.cookies.clear()                                                # we send each user's cookie explicitly
        if token:
            self._tokens[user_id] = token
        return token

    def _default_actor(self):
        rows = self._query("SELECT id FROM users WHERE active = 1 ORDER BY (role = 'owner') DESC, id LIMIT 1")
        return rows[0][0] if rows else None

    @contextmanager
    def acting_as(self, user_id):
        before, self._forced = self._forced, user_id
        try:
            yield self
        finally:
            self._forced = before

    @contextmanager
    def anonymous(self):
        before, self._anonymous = self._anonymous, True
        try:
            yield self
        finally:
            self._anonymous = before

    @contextmanager
    def raw(self):
        """No help at all: the caller supplies headers and cookies."""
        before, self._raw = self._raw, True
        try:
            yield self
        finally:
            self._raw = before

    # ----- every request -----
    def request(self, method, url, **kwargs):
        if self._raw:
            return super().request(method, url, **kwargs)
        headers = {**CSRF, **dict(kwargs.pop("headers", None) or {})}
        if method.upper() == "POST" and (url == "/api/returns" or (url.startswith("/api/bills/") and url.endswith("/void"))):
            headers.setdefault("Idempotency-Key", f"test-return-void-{uuid4()}")
        actor = self._forced
        body = kwargs.get("json")
        if isinstance(body, dict):
            body = dict(body)
            if actor is None:
                actor = next((body[f] for f in ACTOR_FIELDS if f in body), None)
            for field in ACTOR_FIELDS:
                body.pop(field, None)                                       # the server takes the actor from the session
            for field in APPROVER_FIELDS:
                approver = body.get(field)
                if isinstance(approver, int) and approver != actor:
                    body["approver_pin"] = pin_for(approver)                # the approver proves it with their own PIN
            kwargs["json"] = body
        if actor is None:
            actor = self._default_actor()
        token = None if self._anonymous else self.token_for(actor)
        if token:
            headers["Cookie"] = f"{COOKIE}={token}"
        return super().request(method, url, headers=headers, **kwargs)


def stamp_revision(db_path, revision=None) -> None:
    """Mark a throwaway test database built from schema.sql with the Alembic revision it represents."""
    from app.services.backup_restore import EXPECTED_ALEMBIC_REVISION

    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS alembic_version "
                    "(version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))")
        con.execute("DELETE FROM alembic_version")
        con.execute("INSERT INTO alembic_version(version_num) VALUES (?)", (revision or EXPECTED_ALEMBIC_REVISION,))
        con.commit()
    finally:
        con.close()


@contextmanager
def authed_client(app, db_path, tmp_path):
    """A logged-in client for a freshly seeded database. Restores the environment afterwards."""
    key = Path(tmp_path) / "auth.key"
    saved_key, saved_iterations = os.environ.get(auth.KEY_ENV), auth._test_iterations
    saved_url = os.environ.get("DATABASE_URL")
    os.environ[auth.KEY_ENV] = str(key)
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(db_path).resolve().as_posix()}"
    auth._test_iterations = 1000                                            # cheap hashing: in-process, honoured only under pytest
    try:
        auth.create_key_file(key)
        ensure_pins(db_path)
        with AuthClient(app, db_path) as client:
            client.login_all()                                              # log everyone in before any test snapshot is taken
            yield client
    finally:
        auth._test_iterations = saved_iterations
        if saved_key is None:
            os.environ.pop(auth.KEY_ENV, None)
        else:
            os.environ[auth.KEY_ENV] = saved_key
        if saved_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = saved_url
