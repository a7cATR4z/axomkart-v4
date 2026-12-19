from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.api.crud import fetch_all, fetch_one
from app.api.security import Principal, require_owner
from app.db.deps import get_conn, get_db
from app.services import auth

router = APIRouter(prefix="/api/users", tags=["users"])

# pin_hash is deliberately never returned.
COLUMNS = "id, name, role, active"


@router.get("")
def list_users(active: int | None = None, conn=Depends(get_conn)):
    return fetch_all(conn, "users", active, COLUMNS)


@router.get("/admin")
def list_users_admin(owner: Principal = Depends(require_owner), db=Depends(get_db)):
    """Owner only. Same people as the plain list plus has_pin and locked, so the owner can see who needs a PIN or an unlock.
    Declared before /{user_id} so that "admin" is not read as an id. No hash and no PIN is ever returned."""
    return auth.admin_list(db)


@router.get("/{user_id}")
def get_user(user_id: int, conn=Depends(get_conn)):
    return fetch_one(conn, "users", user_id, "User", COLUMNS)


class UserCreate(BaseModel):
    """Owner only. The PIN is optional here; without one the person cannot log in until the owner sets it."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1)
    role: Literal["owner", "manager", "cashier", "viewer"]
    pin: str | None = Field(default=None, min_length=1, max_length=32)


class PinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pin: str = Field(min_length=1, max_length=32)


class RoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["owner", "manager", "cashier", "viewer"]


@router.post("", status_code=201)
def create_user(body: UserCreate, owner: Principal = Depends(require_owner), db=Depends(get_db)):
    return auth.create_user(db, body.name, body.role, body.pin, actor_id=owner.id)


@router.post("/{user_id}/role")
def change_role(user_id: int, body: RoleIn, owner: Principal = Depends(require_owner), db=Depends(get_db)):
    """Owner only. Takes effect on the user's next request; the last active owner cannot be given another role."""
    return auth.set_role(db, user_id, body.role, actor_id=owner.id)


@router.post("/{user_id}/deactivate")
def deactivate_user(user_id: int, owner: Principal = Depends(require_owner), db=Depends(get_db)):
    return auth.deactivate_user(db, user_id, actor_id=owner.id)


@router.post("/{user_id}/reactivate")
def reactivate_user(user_id: int, owner: Principal = Depends(require_owner), db=Depends(get_db)):
    return auth.reactivate_user(db, user_id, actor_id=owner.id)


@router.post("/{user_id}/pin")
def reset_pin(user_id: int, body: PinIn, owner: Principal = Depends(require_owner), db=Depends(get_db)):
    """Owner sets or resets a user's PIN. Ends that user's sessions and clears their lockout."""
    auth.set_pin(db, user_id, body.pin, actor_id=owner.id)
    return {"ok": True}


@router.post("/{user_id}/unlock")
def unlock_user(user_id: int, owner: Principal = Depends(require_owner), db=Depends(get_db)):
    auth.unlock_user(db, user_id, actor_id=owner.id)
    return {"ok": True}
