"""Request-scoped database connection (tests override get_conn with a temporary database)."""
from app.db import engine as engine_module


def get_conn():
    with engine_module.engine.connect() as conn:
        yield conn
