from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.api.security import require_user
from app.db.deps import get_db
from app.db.engine import engine
from app.services import auth, gst_supply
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


@router.get("/gst-mode", dependencies=[Depends(require_user)])
def gst_mode(db=Depends(get_db)):
    """Whether the GST rules are in force (the screen asks for delivery details only then) and the selectable states."""
    return {"active": gst_supply.active(db),
            "states": [{"code": code, "name": name} for code, name in gst_supply.SELECTABLE_STATES]}
