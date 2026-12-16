"""C7: HTTP behaviour of the atomic migration import and the reconciliation report (dummy workbook only)."""
import copy
import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "tools"))

from fastapi.testclient import TestClient  # noqa: E402

import import_v3_workbook as importer  # noqa: E402
from app.db.deps import get_conn  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.main import app  # noqa: E402

PACK = BACKEND / "tests" / "data" / "AxomKart_Test_Data_Pack.xlsx"


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    db_path = tmp_path / "c7api.db"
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
        client.seed_user("Admin", "owner")                  # someone has to be logged in to do anything
        yield client, db_path
    app.dependency_overrides.clear()
    test_engine.dispose()


def make_owner(client):
    return client.seed_user("Owner", "owner")      # users cannot be created without a logged-in owner, so seed like a first-owner setup


def snapshot(path):
    con = sqlite3.connect(path)
    out = {}
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        out[table] = hashlib.sha256(repr(con.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()).encode()).hexdigest()
    con.close()
    return out


def pack_payload(owner, equity="3000"):
    return importer.build_payload(importer.read_workbook(str(PACK), equity_account=equity), "2026-11-01", equity)


def tiny(owner):
    return {"as_of": "2026-11-01", "user_id": owner, "equity_account": "3000", "cash": 100,
            "workbook": {"accounts": [{"code": "1000", "debit": 100, "credit": 0}, {"code": "3000", "debit": 0, "credit": 100}]}}


# ---------- POST /api/migration/import ----------
def test_import_endpoint_posts_everything_in_one_call_and_ties(env):
    client, _ = env
    owner = make_owner(client)
    r = client.post("/api/migration/import", json=pack_payload(owner))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["report"]["ok"] is True and body["opening"]["equity_credit"] == 8607400
    assert body["counts"]["items"] == 40
    assert client.get("/api/stock/reconciliation").json()["ok"] is True
    assert client.get("/api/reconciliation/opening").json()["ok"] is True
    assert len(client.get("/api/items?active=0").json()) == 1
    assert client.get("/api/barcodes/890000000001").json()["item"]["sku"] == "RICE001"


def test_import_endpoint_mismatch_is_422_with_the_report_and_writes_nothing(env):
    client, path = env
    owner = make_owner(client)
    body = pack_payload(owner)
    next(a for a in body["workbook"]["accounts"] if a["code"] == "1100")["debit"] += 1
    before = snapshot(path)
    r = client.post("/api/migration/import", json=body)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert any("1100" in p for p in detail["problems"]) and detail["report"]["ok"] is False
    assert snapshot(path) == before
    assert client.get("/api/items").json() == [] and client.get("/api/opening").json()["can_post"] is True


def test_import_endpoint_refuses_a_second_import(env):
    client, path = env
    owner = make_owner(client)
    assert client.post("/api/migration/import", json=pack_payload(owner)).status_code == 201
    before = snapshot(path)
    assert client.post("/api/migration/import", json=pack_payload(owner)).status_code == 409
    assert snapshot(path) == before


def test_migration_import_requires_owner_or_manager(env):
    client, path = env
    owner = make_owner(client)
    cashier = client.seed_user("Cashier", "cashier")
    before = snapshot(path)
    with client.acting_as(cashier):
        response = client.post("/api/migration/import", json=pack_payload(owner))
    assert response.status_code == 403
    assert snapshot(path) == before


def test_active_manager_can_run_migration_import(env):
    client, _path = env
    make_owner(client)
    manager = client.seed_user("Manager", "manager")
    with client.acting_as(manager):
        response = client.post("/api/migration/import", json=pack_payload(manager))
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("change", [
    lambda b: b.update(cash=-1), lambda b: b.update(cash=1.5), lambda b: b.update(equity_account="3100"),
    lambda b: b.update(as_of="not-a-date"), lambda b: b.update(surprise=1),
    lambda b: b["stock_lines"].append({"sku": "RICE001", "qty_milli": 0}),
    lambda b: b["stock_lines"].append({"sku": "RICE001", "qty_milli": 1.5}),
    lambda b: b["workbook"]["accounts"].append({"code": "1000", "debit": -1, "credit": 0}),
    lambda b: b["items"][0].update(cost_price=-5), lambda b: b["items"][0].update(gst_rate_bp=10001),
    lambda b: b["customers"][0].update(opening_balance="12"),
    lambda b: b["workbook"]["accounts"].append({"code": "1201", "debit": 100_000_000_001, "credit": 0}),
])
def test_malformed_import_body_is_422_and_writes_nothing(env, change):
    client, path = env
    owner = make_owner(client)
    body = pack_payload(owner)
    change(body)
    before = snapshot(path)
    assert client.post("/api/migration/import", json=body).status_code == 422
    assert snapshot(path) == before


def test_failure_inside_the_transaction_leaves_nothing_behind_over_http(env, monkeypatch):
    client, path = env
    owner = make_owner(client)
    from app.services import opening

    def boom(_db, _body):
        raise ValueError("simulated failure after the masters were written")

    monkeypatch.setattr(opening, "_post_locked", boom)
    before = snapshot(path)
    with pytest.raises(ValueError):
        client.post("/api/migration/import", json=pack_payload(owner))
    assert snapshot(path) == before


# ---------- reconciliation endpoints ----------
def test_report_endpoints_are_read_only_and_say_so_when_nothing_is_posted(env):
    client, path = env
    owner = make_owner(client)
    before = snapshot(path)
    r = client.get("/api/reconciliation/opening")
    assert r.status_code == 200 and r.json()["opening"]["posted"] is False and r.json()["ok"] is False
    r = client.post("/api/reconciliation/opening", json={"equity_account": "3000", "accounts": []})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert snapshot(path) == before


def test_post_report_compares_workbook_figures_after_the_import(env):
    client, path = env
    owner = make_owner(client)
    body = pack_payload(owner)
    assert client.post("/api/migration/import", json=body).status_code == 201
    figures = {"equity_account": "3000", "accounts": copy.deepcopy(body["workbook"]["accounts"])}
    before = snapshot(path)
    ok = client.post("/api/reconciliation/opening", json=figures).json()
    assert ok["ok"] is True and ok["compared"] is True
    next(a for a in figures["accounts"] if a["code"] == "1010")["debit"] -= 100
    bad = client.post("/api/reconciliation/opening", json=figures).json()
    assert bad["ok"] is False and [r["account"] for r in bad["accounts"] if r["ok"] is False] == ["1010"]
    assert snapshot(path) == before


@pytest.mark.parametrize("figures", [
    {"equity_account": "3100", "accounts": []}, {"accounts": []},
    {"equity_account": "3000", "accounts": [{"code": "1000", "debit": -1, "credit": 0}]},
    {"equity_account": "3000", "accounts": [{"code": "1000", "debit": 1.5, "credit": 0}]},
    {"equity_account": "3000", "accounts": [], "extra": 1},
])
def test_malformed_report_body_is_422(env, figures):
    client, _ = env
    assert client.post("/api/reconciliation/opening", json=figures).status_code == 422


def test_reconciliation_api_rejects_gst_amount_above_c6_cap(env):
    client, _path = env
    body = {"equity_account": "3000", "accounts": [
        {"code": "1201", "debit": 100_000_000_001, "credit": 0},
    ]}
    assert client.post("/api/reconciliation/opening", json=body).status_code == 422


def test_report_and_import_routes_expose_only_the_intended_methods():
    """Checked on the route table: the static-file mount at "/" answers unsupported methods with 404, not 405."""
    methods = {}
    for route in app.routes:
        if getattr(route, "path", None) in ("/api/migration/import", "/api/reconciliation/opening"):
            methods.setdefault(route.path, set()).update(route.methods or set())
    assert methods["/api/migration/import"] - {"HEAD"} == {"POST"}
    assert methods["/api/reconciliation/opening"] - {"HEAD"} == {"GET", "POST"}               # no PUT, PATCH or DELETE anywhere


# ---------- the tool, end to end against the app ----------
def test_tool_run_import_is_one_atomic_call_and_reproduces_the_v3_figures(env):
    client, _ = env
    owner = make_owner(client)
    parsed = importer.read_workbook(str(PACK))
    result = importer.run_import(client, parsed, "2026-11-01", log=lambda _m: None)
    assert (result["inventory"], result["receivables"], result["payables"], result["equity_credit"]) == (6237400, 170000, 300000, 8607400)
    report = importer.reconcile(client, parsed)
    assert report["ok"] is True
    lines = importer.format_report(report)
    assert any("1100" in line for line in lines) and all(isinstance(line, str) for line in lines)


def test_tool_reports_what_to_correct_and_the_database_stays_clean(env):
    client, path = env
    owner = make_owner(client)
    parsed = importer.read_workbook(str(PACK))
    parsed.sheet_accounts["1000"] = (parsed.sheet_accounts["1000"][0] + 1, 0)       # workbook says one paisa more cash than it loads
    before = snapshot(path)
    with pytest.raises(importer.ImportProblem) as exc:
        importer.run_import(client, parsed, "2026-11-01", log=lambda _m: None)
    assert "1000" in str(exc.value) and "correct" in str(exc.value).lower()
    assert snapshot(path) == before
    assert client.get("/api/items").json() == []                                    # no master data left to delete
