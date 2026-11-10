"""Thin wrapper over a SQLAlchemy connection so services can use plain SQL with :named parameters."""
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError


class Db:
    integrity_errors = (IntegrityError,)
    operational_errors = (OperationalError,)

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

    def begin_immediate(self) -> None:
        """Acquire SQLite's write lock before read-modify-write business logic."""
        if self._conn.dialect.name == "sqlite":
            self._conn.exec_driver_sql("BEGIN IMMEDIATE")

    @staticmethod
    def error_text(exc: IntegrityError) -> str:
        return str(exc.orig)
