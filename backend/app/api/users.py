from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.api.crud import deactivate_row, fetch_all, fetch_one, insert_row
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


class UserCreate(BaseModel):
    """No PIN or login yet: this only creates the person who reviews, posts and takes payments."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1)
    role: Literal["owner", "manager", "cashier", "viewer"]


@router.post("", status_code=201)
def create_user(body: UserCreate, conn=Depends(get_conn)):
    return insert_row(conn, "users", body.model_dump(), "User", COLUMNS)


@router.post("/{user_id}/deactivate")
def deactivate_user(user_id: int, conn=Depends(get_conn)):
    return deactivate_row(conn, "users", user_id, "User", COLUMNS)
