"""Small shared helpers for master-data endpoints.

Table and column names passed in here always come from this code base
(the Pydantic models and constants), never from request data. Business rules
stay in schema.sql; this layer only turns database errors into HTTP errors.
"""
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.services.db import Db
from app.services.master_data import audit_master_change


def db_error(exc: IntegrityError) -> HTTPException:
    message = str(exc.orig)
    status = 409 if "UNIQUE constraint failed" in message else 400
    return HTTPException(status_code=status, detail=message)


def fetch_one(conn, table: str, row_id: int, label: str, columns: str = "*") -> dict:
    row = conn.execute(
        text(f"SELECT {columns} FROM {table} WHERE id = :id"), {"id": row_id}
    ).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"{label} not found")
    return dict(row)


def fetch_all(conn, table: str, active: int | None, columns: str = "*") -> list[dict]:
    sql = f"SELECT {columns} FROM {table}"
    params: dict = {}
    if active is not None:
        sql += " WHERE active = :active"
        params["active"] = active
    sql += " ORDER BY id"
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def insert_row(conn, table: str, data: dict, label: str, columns: str = "*") -> dict:
    cols = list(data)
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join(':' + c for c in cols)})"
    )
    try:
        result = conn.execute(text(sql), data)
        new_id = result.lastrowid
        conn.commit()
    except IntegrityError as exc:
        conn.rollback()
        raise db_error(exc) from exc
    return fetch_one(conn, table, new_id, label, columns)


def update_row(conn, table: str, row_id: int, data: dict, label: str) -> dict:
    current = fetch_one(conn, table, row_id, label)  # 404 if missing
    if not data:
        return current
    assignments = ", ".join(f"{c} = :{c}" for c in data)
    try:
        conn.execute(
            text(f"UPDATE {table} SET {assignments} WHERE id = :_id"),
            {**data, "_id": row_id},
        )
        conn.commit()
    except IntegrityError as exc:
        conn.rollback()
        raise db_error(exc) from exc
    return fetch_one(conn, table, row_id, label)


def deactivate_row(conn, table: str, row_id: int, label: str, columns: str = "*", actor_id: int | None = None) -> dict:
    current = fetch_one(conn, table, row_id, label)  # 404 if missing
    conn.execute(text(f"UPDATE {table} SET active = 0 WHERE id = :id"), {"id": row_id})
    if actor_id is not None and current["active"]:
        audit_master_change(Db(conn), actor_id=actor_id, table=table, row_id=row_id, action="master_deactivated")
    conn.commit()
    return fetch_one(conn, table, row_id, label, columns)


def reactivate_row(conn, table: str, row_id: int, label: str, columns: str = "*", actor_id: int | None = None) -> dict:
    """Set active = 1 on one row and change nothing else. Mirror of deactivate_row; already active is a no-change."""
    current = fetch_one(conn, table, row_id, label)  # 404 if missing
    conn.execute(text(f"UPDATE {table} SET active = 1 WHERE id = :id AND active = 0"), {"id": row_id})
    if actor_id is not None and not current["active"]:
        audit_master_change(Db(conn), actor_id=actor_id, table=table, row_id=row_id, action="master_reactivated")
    conn.commit()
    return fetch_one(conn, table, row_id, label, columns)
