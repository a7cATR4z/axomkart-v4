"""Company profile settings are authenticated and owner-managed without schema changes."""
import sqlite3
import json
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def profile_env(tmp_path):
    from authkit import authed_client, stamp_revision

    db_path = tmp_path / "company-profile.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript("INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier');")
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
            yield client, db_path
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_company_profile_reads_seeded_identity_and_owner_can_update_it(profile_env):
    client, db_path = profile_env
    before = client.get("/api/company-profile")
    assert before.status_code == 200
    assert before.json()["shop_name"] == "AxomKart"
    assert before.json()["shop_gst_state_code"] == "18"
    con = sqlite3.connect(db_path)
    try:
        auth_rows_before = dict(con.execute("SELECT key, value FROM settings WHERE key LIKE 'auth:%'").fetchall())
    finally:
        con.close()

    body = {
        "shop_name": "AxomKart Retail", "shop_address": "Main Road, Tezpur",
        "shop_gstin": "18ABCDE1234F1Z5", "shop_gst_state_code": "18",
        "shop_phone": "9876500005", "shop_email": "owner@example.com",
        "shop_tagline": "Everyday essentials", "shop_fssai": "",
    }
    saved = client.put("/api/company-profile", json=body)
    assert saved.status_code == 200, saved.text
    assert {key: saved.json()[key] for key in body} == body
    assert saved.json()["updated_by"] == "Owner"
    bank = dict.fromkeys(("shop_bank_name", "shop_account_name", "shop_account_number", "shop_ifsc", "shop_bank_branch"), "")
    expected = {**body, "shop_trade_name": "", **bank}
    assert client.get("/api/company-profile").json() == expected

    con = sqlite3.connect(db_path)
    try:
        assert con.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0] == 0
        setting_keys = {row[0] for row in con.execute("SELECT key FROM settings")}
        assert set(body) <= setting_keys
        assert not (set(body) & {"alert_email", "whatsapp_country_code", "currency"})
        auth_rows = dict(con.execute("SELECT key, value FROM settings WHERE key LIKE 'auth:%'").fetchall())
        assert auth_rows
        audit_rows = con.execute(
            "SELECT user_id, action, reference, details FROM audit_log WHERE action = 'company_profile_updated'"
        ).fetchall()
        assert len(audit_rows) == 1
        user_id, action, reference, details = audit_rows[0]
        assert user_id == 1
        assert action == "company_profile_updated"
        assert reference == "company-profile"
        assert json.loads(details) == {"updated_keys": sorted(expected)}
        assert dict(con.execute("SELECT key, value FROM settings WHERE key LIKE 'auth:%'").fetchall()) == auth_rows_before
    finally:
        con.close()


def test_company_profile_is_visible_to_logged_in_staff_but_only_owner_can_change(profile_env):
    client, _ = profile_env
    with client.acting_as(2):
        assert client.get("/api/company-profile").status_code == 200
        denied = client.put("/api/company-profile", json={"shop_name": "Not allowed"})
    assert denied.status_code == 403


def test_company_profile_allows_blank_optional_identity_fields_and_rejects_other_settings(profile_env):
    client, db_path = profile_env
    body = {
        "shop_name": "AxomKart", "shop_address": "", "shop_gstin": "",
        "shop_gst_state_code": "18", "shop_phone": "", "shop_email": "",
        "shop_tagline": "", "shop_fssai": "",
    }
    saved = client.put("/api/company-profile", json=body)
    assert saved.status_code == 200, saved.text
    assert {key: saved.json()[key] for key in body} == body

    forbidden = client.put("/api/company-profile", json={**body, "currency": "USD"})
    assert forbidden.status_code == 422
    con = sqlite3.connect(db_path)
    try:
        assert con.execute("SELECT value FROM settings WHERE key = 'currency'").fetchone()[0] == "INR"
        assert con.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'company_profile_updated'").fetchone()[0] == 1
    finally:
        con.close()


def test_company_profile_browser_put_declares_json_content_type():
    source = (ROOT / "frontend" / "company.js").read_text(encoding="utf-8")
    start = source.index('fetch("/api/company-profile", { method: "PUT"')
    end = source.index("});", start)
    request = source[start:end]
    assert re.search(r'headers:\s*\{\s*"Content-Type":\s*"application/json"\s*\}', request)


def test_company_profile_rejects_browser_default_text_plain_content_type(profile_env):
    client, _ = profile_env
    body = {
        "shop_name": "AxomKart", "shop_address": "", "shop_gstin": "",
        "shop_gst_state_code": "18", "shop_phone": "", "shop_email": "",
        "shop_tagline": "", "shop_fssai": "",
    }
    response = client.put(
        "/api/company-profile", content=json.dumps(body),
        headers={"Content-Type": "text/plain;charset=UTF-8"},
    )
    assert response.status_code == 422


@pytest.mark.parametrize("body", [
    {"shop_name": "Shop", "shop_gst_state_code": "A1"},
    {"shop_name": "Shop", "shop_gstin": "not-a-gstin", "shop_gst_state_code": "18"},
    {"shop_name": "Shop", "shop_gstin": "29ABCDE1234F1Z5", "shop_gst_state_code": "18"},
    {"shop_name": "Shop", "shop_email": "not-an-email"},
    {"shop_name": "   "},
])
def test_invalid_company_profile_is_rejected_without_partial_settings_write(profile_env, body):
    client, db_path = profile_env
    before = client.get("/api/company-profile").json()
    response = client.put("/api/company-profile", json=body)
    assert response.status_code == 422
    assert client.get("/api/company-profile").json() == before
    con = sqlite3.connect(db_path)
    try:
        assert con.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'company_profile_updated'").fetchone()[0] == 0
    finally:
        con.close()


def test_company_profile_requires_login(profile_env):
    client, _ = profile_env
    with client.anonymous():
        assert client.get("/api/company-profile").status_code == 401
