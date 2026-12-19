"""Request security for M3: the authenticated principal, owner-only guard, approver step-up and CSRF/host protection.

Every /api route except /api/system/health and the login routes sits behind require_user (applied when the routers are
included in main.py). Handlers take the actor from the Principal and never from the request body.
"""
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.db.deps import get_db
from app.services import auth
from app.services.errors import ServiceError

COOKIE_NAME = "axomkart_session"
CSRF_HEADER = "x-axomkart-request"
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]          # loopback only: the app is not served to the LAN
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@dataclass(frozen=True)
class Principal:
    id: int
    name: str
    role: str
    session: str


def require_user(request: Request, db=Depends(get_db)) -> Principal:
    found = auth.authenticate_session(db, request.cookies.get(COOKIE_NAME))
    return Principal(found["id"], found["name"], found["role"], found["session"])


def require_owner(user: Principal = Depends(require_user)) -> Principal:
    if user.role != "owner":
        raise ServiceError(403, "Only the owner can do this.")
    return user


def require_master_admin(user: Principal = Depends(require_user)) -> Principal:
    """Deactivating or reactivating a product, customer or supplier: Owner or Manager only (a Cashier or Viewer gets 403)."""
    if user.role not in ("owner", "manager"):
        raise ServiceError(403, "Only the owner or a manager can deactivate or reactivate records.")
    return user


def check_approver(db, user: Principal, approver_id: int | None, approver_pin: str | None) -> None:
    """A second person approving (approved_by / override_by) must prove it with their own PIN; the logged-in user may approve
    as themselves. An id that is missing or inactive is left for the business rule, which refuses it with its usual error."""
    if approver_id is None or approver_id == user.id:
        return
    row = db.one("SELECT active FROM users WHERE id = :i", {"i": approver_id})
    if row is None or not row["active"]:
        return
    auth.verify_approver(db, principal_id=user.id, approver_id=approver_id, pin=approver_pin)


def with_actor(data: dict, user: Principal, *fields: str) -> dict:
    """Put the authenticated user into the persisted-actor fields of a request dict."""
    for field in fields:
        data[field] = user.id
    return data


def install_security(app: FastAPI) -> None:
    @app.middleware("http")
    async def csrf_guard(request: Request, call_next):
        if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/"):
            if request.headers.get(CSRF_HEADER) != "1":
                return JSONResponse(status_code=403, content={"detail": "Missing X-AxomKart-Request header"})
            origin = request.headers.get("origin")
            if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse(status_code=403, content={"detail": "Cross-origin request refused"})
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)      # added last = outermost: checked first
