"""Request-scoped database connection (tests override get_conn with a temporary database)."""
from fastapi import Depends

from app.db import engine as engine_module
from app.services.db import Db


def get_conn():
    with engine_module.engine.connect() as conn:
        yield conn


def get_db(conn=Depends(get_conn)):
    """Services use this wrapper; tests override get_conn and get_db follows."""
    return Db(conn)
