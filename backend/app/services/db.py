"""Thin wrapper over a SQLAlchemy connection so services can use plain SQL with :named parameters."""
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError


class Db:
    integrity_errors = (IntegrityError,)

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql: str, params: dict | None = None):
        return self._conn.execute(text(sql), params or {})

    def one(self, sql: str, params: dict | None = None) -> dict | None:
        row = self.execute(sql, params).mappings().first()
        return dict(row) if row is not None else None

    def all(self, sql: str, params: dict | None = None) -> list[dict]:
        return [dict(r) for r in self.execute(sql, params).mappings()]

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    @staticmethod
    def error_text(exc: IntegrityError) -> str:
        return str(exc.orig)
