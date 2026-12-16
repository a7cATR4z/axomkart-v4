"""Priority 1 / group 1: master-record deactivation and reactivation are restricted to Owner and Manager. Written before the code.

Policy: Owner and Manager may deactivate and reactivate items, customers and suppliers. Cashier and Viewer are refused with 403,
by the server (the screen only hides the buttons). Before this change any signed-in user could. Each real change writes one
audit_log row naming the actor; a refusal, a no-change repeat and a 404 write nothing.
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
INSERT INTO items(id,sku,name,unit,sell_price) VALUES (1,'RICE','Rice','Bag',65000),(2,'DAL','Dal','Bag',9000);
INSERT INTO items(id,sku,name,unit,sell_price,active) VALUES (3,'OLD','Old item','Bag',100,0);
INSERT INTO customers(id,code,name) VALUES (1,'C001','Walk-in khata');
INSERT INTO customers(id,code,name,active) VALUES (2,'C002','Old customer',0);
INSERT INTO suppliers(id,code,name,credit_days) VALUES (1,'SUP001','Distributor',15);
INSERT INTO suppliers(id,code,name,credit_days,active) VALUES (2,'SUP002','Old supplier',15,0);
"""
KINDS = {  # kind -> (table, url root, active id, inactive id, audit label)
    "items": ("items", "/api/items", 1, 3),
    "customers": ("customers", "/api/customers", 1, 2),
    "suppliers": ("suppliers", "/api/suppliers", 1, 2),
}


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision
    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "p1g1-masters.db"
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


def audit_rows(db_path, *actions):
    marks = ",".join("?" * len(actions))
    return [{"user": u, "action": a, "ref": r, "details": json.loads(d or "{}")}
            for u, a, r, d in q(db_path, f"SELECT user_id, action, reference, details FROM audit_log WHERE action IN ({marks}) ORDER BY id", actions)]


def act(client, uid, url):
    with client.acting_as(uid):
        return client.post(url)


def active(db_path, table, row_id):
    return q(db_path, f"SELECT active FROM {table} WHERE id=?", (row_id,))[0][0]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("uid", [OWNER, MANAGER])
def test_owner_and_manager_can_deactivate_and_reactivate(env, kind, uid):
    client, db = env
    table, root, live, _dead = KINDS[kind]
    r = act(client, uid, f"{root}/{live}/deactivate")
    assert r.status_code == 200, r.text
    assert active(db, table, live) == 0
    r = act(client, uid, f"{root}/{live}/reactivate")
    assert r.status_code == 200, r.text
    assert active(db, table, live) == 1
    rows = audit_rows(db, "master_deactivated", "master_reactivated")
    assert [(x["action"], x["user"], x["ref"]) for x in rows] == [
        ("master_deactivated", uid, f"{table}:{live}"), ("master_reactivated", uid, f"{table}:{live}")]
    assert all(x["details"] == {"by": uid, "table": table, "id": live} for x in rows)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("uid", [CASHIER, VIEWER])
@pytest.mark.parametrize("verb", ["deactivate", "reactivate"])
def test_cashier_and_viewer_are_refused_server_side_and_nothing_changes(env, kind, uid, verb):
    client, db = env
    table, root, live, dead = KINDS[kind]
    target = live if verb == "deactivate" else dead
    before_active = active(db, table, target)
    before_audit = q(db, "SELECT COUNT(*) FROM audit_log")[0][0]
    r = act(client, uid, f"{root}/{target}/{verb}")
    assert r.status_code == 403, r.text
    assert "owner or a manager" in r.json()["detail"].lower()
    assert active(db, table, target) == before_active
    assert q(db, "SELECT COUNT(*) FROM audit_log")[0][0] == before_audit


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("verb", ["deactivate", "reactivate"])
def test_anonymous_requests_are_still_refused(env, kind, verb):
    client, db = env
    _table, root, live, _dead = KINDS[kind]
    with client.anonymous():
        assert client.post(f"{root}/{live}/{verb}").status_code == 401


@pytest.mark.parametrize("kind", KINDS)
def test_the_role_check_comes_before_the_lookup(env, kind):
    client, db = env
    _table, root, _live, _dead = KINDS[kind]
    assert act(client, CASHIER, f"{root}/999/deactivate").status_code == 403
    assert act(client, MANAGER, f"{root}/999/deactivate").status_code == 404
    assert act(client, MANAGER, f"{root}/999/reactivate").status_code == 404
    assert audit_rows(db, "master_deactivated", "master_reactivated") == []


@pytest.mark.parametrize("kind", KINDS)
def test_repeating_a_change_that_is_already_in_place_writes_no_audit_row(env, kind):
    client, db = env
    table, root, live, dead = KINDS[kind]
    assert act(client, MANAGER, f"{root}/{live}/reactivate").status_code == 200        # already active
    assert act(client, MANAGER, f"{root}/{dead}/deactivate").status_code == 200        # already inactive
    assert audit_rows(db, "master_deactivated", "master_reactivated") == []
    assert active(db, table, live) == 1 and active(db, table, dead) == 0


@pytest.mark.parametrize("kind", KINDS)
def test_a_refused_business_rule_writes_no_audit_row(env, kind):
    """The existing business refusals (draft purchase, pack base, ...) stay as they were and are not logged as changes."""
    client, db = env
    table, root, live, _dead = KINDS[kind]
    if kind == "items":
        with client.acting_as(OWNER):
            pack = client.post("/api/items", json={"sku": "RICE-5", "name": "Rice 5", "unit": "Pack", "sell_price": 100,
                                                   "cost_price": 50, "base_item_id": 1, "base_units_milli": 5000})
        assert pack.status_code == 201, pack.text
        assert act(client, MANAGER, "/api/items/1/deactivate").status_code == 409
        assert active(db, "items", 1) == 1
    elif kind == "suppliers":
        con = sqlite3.connect(db)
        con.execute("INSERT INTO purchases(id,supplier_id,bill_no,bill_date,supply_type,payment_mode,status) VALUES (1,1,'D1','2026-12-01','intra','cash','draft')")
        con.commit()
        con.close()
        assert act(client, MANAGER, "/api/suppliers/1/deactivate").status_code == 409
        assert active(db, "suppliers", 1) == 1
    else:
        pytest.skip("customers have no business refusal on deactivate")
    assert audit_rows(db, "master_deactivated") == []


def test_a_role_change_moves_the_permission_with_it(env):
    client, db = env
    assert act(client, CASHIER, "/api/items/1/deactivate").status_code == 403
    with client.acting_as(OWNER):
        assert client.post(f"/api/users/{CASHIER}/role", json={"role": "manager"}).status_code == 200
    assert act(client, CASHIER, "/api/items/1/deactivate").status_code == 200
    with client.acting_as(OWNER):
        assert client.post(f"/api/users/{CASHIER}/role", json={"role": "viewer"}).status_code == 200
    assert act(client, CASHIER, "/api/items/1/reactivate").status_code == 403


def test_other_master_routes_are_unchanged(env):
    """Reading and editing masters keep their existing rules; only deactivate and reactivate gained a role check."""
    client, db = env
    for uid in (OWNER, MANAGER, CASHIER, VIEWER):
        with client.acting_as(uid):
            assert client.get("/api/items?active=0").status_code == 200
            assert client.get("/api/customers?active=0").status_code == 200
            assert client.get("/api/suppliers?active=0").status_code == 200
