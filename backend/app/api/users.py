from fastapi import APIRouter, Depends

from app.api.crud import fetch_all, fetch_one
from app.db.deps import get_conn

router = APIRouter(prefix="/api/users", tags=["users"])

# pin_hash is deliberately never returned.
COLUMNS = "id, name, role, active"


@router.get("")
def list_users(active: int | None = None, conn=Depends(get_conn)):
    return fetch_all(conn, "users", active, COLUMNS)


@router.get("/{user_id}")
def get_user(user_id: int, conn=Depends(get_conn)):
    return fetch_one(conn, "users", user_id, "User", COLUMNS)
