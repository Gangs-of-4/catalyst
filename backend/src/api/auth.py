"""Login, logout and "who am I" for business owners (contracts.md §6)."""

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from .. import accounts, analytics
from ..core import db, tenancy
from ..core import settings as cs
from .deps import cookie_secure, current_session, get_user_conn, require_csrf_header
from .errors import ApiError

router = APIRouter(prefix="/api", dependencies=[Depends(require_csrf_header)])
LOCKED = "Too many wrong passwords. Please wait 15 minutes and try again."


def set_session_cookie(response: Response, request: Request, value: str) -> None:
    response.set_cookie(
        accounts.COOKIE,
        value,
        max_age=accounts.SESSION_DAYS * 86400,
        httponly=True,
        secure=cookie_secure(request),
        samesite="lax",
        path="/",
    )


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict:
    conn = db.connect_unchecked()  # the email tells us which business; nothing is scoped yet
    try:
        cookie, uid, tid = accounts.login(conn, body.email, body.password)
        accounts.logout(conn, request.cookies.get(accounts.COOKIE))  # the session this one replaces
        analytics.record(conn.for_tenant(tid), "login", uid)
        business = tenancy.get(conn, tid)
    except accounts.Locked:
        raise ApiError(429, "LOCKED", LOCKED) from None
    except accounts.BadLogin:
        raise ApiError(401, "UNAUTHENTICATED", "That email or password is wrong.") from None
    finally:
        conn.close()
    set_session_cookie(response, request, cookie)
    return {"public_id": business["public_id"], "template": business["template"]}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    conn = db.connect_unchecked()
    try:
        accounts.logout(conn, request.cookies.get(accounts.COOKIE))
    finally:
        conn.close()
    response.delete_cookie(accounts.COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(
    session: accounts.Session = Depends(current_session),
    conn: db.Conn = Depends(get_user_conn),
) -> dict:
    accounts.touch(conn, session.user_id)
    business = tenancy.get(conn, session.tenant_id)
    s = cs.load(conn)
    return {
        "user": {"name": session.name, "email": session.email},
        "business": {
            "name": business["name"],
            "template": business["template"],
            "public_id": business["public_id"],
            "labels": s.get("labels", {}),
        },
    }


class ProfileUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    current_password: str | None = Field(default=None, max_length=accounts.MAX_PASSWORD)
    new_password: str | None = None  # accounts.password_problem checks it, length included


def refused(field: str, message: str) -> ApiError:
    return ApiError(422, "VALIDATION", message, {field: message})


def confirm_failed(e: Exception, field: str, message: str) -> ApiError:
    """The answer when a logged-in owner's password check failed: wrong, or locked."""
    if isinstance(e, accounts.Locked):
        return ApiError(429, "LOCKED", LOCKED)
    return ApiError(401, "UNAUTHENTICATED", message, {field: message})


@router.patch("/me")
def update_profile(
    body: ProfileUpdateIn,
    request: Request,
    session: accounts.Session = Depends(current_session),
    conn: db.Conn = Depends(get_user_conn),
) -> dict:
    # Check everything before saving anything, so one wrong field never leaves the other half saved.
    if body.name is not None:
        try:
            accounts.clean_name(body.name)
        except ValueError as e:
            raise refused("name", str(e)) from None
    if body.new_password is not None:
        if not body.current_password:
            raise refused("current_password", "Enter your current password.")
        try:
            accounts.change_password(
                conn,
                session.user_id,
                body.current_password,
                body.new_password,
                request.cookies.get(accounts.COOKIE),
            )
        except accounts.BadPassword as e:
            raise refused("new_password", str(e)) from None
        except (accounts.WrongPassword, accounts.Locked) as e:
            raise confirm_failed(e, "current_password", "Current password is incorrect.") from None
    if body.name is not None:
        accounts.update_name(conn, session.user_id, body.name)

    accounts.touch(conn, session.user_id)
    row = conn.execute(
        "SELECT name, email FROM users WHERE tenant_id = ? AND id = ?",
        (conn.tid, session.user_id),
    ).fetchone()
    analytics.record(conn, "profile_updated", session.user_id)
    return {"user": {"name": row["name"], "email": row["email"]}}
