from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.security import COOKIE_NAME, Principal, require_owner, require_user
from app.db.deps import get_db
from app.services import auth

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginIn(Strict):
    name: str = Field(min_length=1, max_length=100)
    pin: str = Field(min_length=1, max_length=32)


class ChangePinIn(Strict):
    current_pin: str = Field(min_length=1, max_length=32)
    new_pin: str = Field(min_length=1, max_length=32)


def _expire_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="strict")


@router.get("/names")
def names(db=Depends(get_db)):
    """Public: the login screen's name list. Names of active users who can log in; no ids, no roles."""
    return auth.login_names(db)


@router.post("/login")
def login(body: LoginIn, response: Response, db=Depends(get_db)):
    result = auth.login(db, body.name, body.pin)
    # Session cookie: HttpOnly, SameSite=Strict, no Secure flag because the app is plain http on 127.0.0.1 only.
    response.set_cookie(COOKIE_NAME, result["token"], httponly=True, samesite="strict", path="/")
    return {"user": result["user"], "idle_minutes": auth.IDLE_SECONDS // 60, "absolute_hours": auth.ABSOLUTE_SECONDS // 3600}


@router.post("/logout")
def logout(request: Request, response: Response, db=Depends(get_db)):
    auth.logout(db, request.cookies.get(COOKIE_NAME))
    _expire_cookie(response)
    return {"ok": True}


@router.get("/me")
def me(user: Principal = Depends(require_user)):
    return {"id": user.id, "name": user.name, "role": user.role}


@router.post("/pin")
def change_pin(body: ChangePinIn, response: Response, user: Principal = Depends(require_user), db=Depends(get_db)):
    """Change your own PIN. Needs the current PIN; ends all of your sessions, so you log in again with the new one."""
    auth.change_own_pin(db, user.id, body.current_pin, body.new_pin)
    _expire_cookie(response)
    return {"ok": True, "signed_out": True}


@router.post("/sign-out-all")
def sign_out_all(response: Response, user: Principal = Depends(require_owner), db=Depends(get_db)):
    """Owner only: end every session, including the owner's own."""
    count = auth.revoke_all_sessions(db, actor_id=user.id)
    _expire_cookie(response)
    return {"revoked": count}
