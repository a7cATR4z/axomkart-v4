import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine


DEFAULT_DATABASE_URL = "sqlite:///./backend/data/axomkart.db"


def configured_database_url() -> str:
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def _database_url() -> str:
    return configured_database_url()


def _busy_timeout_ms() -> int:
    return int(os.getenv("SQLITE_BUSY_TIMEOUT_MS", "5000"))


def build_engine(database_url: str | None = None) -> Engine:
    url = database_url or _database_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, future=True)

    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _configure_sqlite(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute(f"PRAGMA busy_timeout={_busy_timeout_ms()}")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


engine = build_engine()
