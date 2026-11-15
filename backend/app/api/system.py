from fastapi import APIRouter
from sqlalchemy import text

from app.db.engine import engine
from app.services import auth
from app.services.db import Db

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/health")
def health():
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
        try:
            state = auth.auth_state(Db(connection))      # not_configured | ready | key_missing | key_mismatch
        except Exception:                                # a database that is not migrated yet has no users table
            state = "unknown"
    return {"status": "ok", "database": "ok", "auth": state}
