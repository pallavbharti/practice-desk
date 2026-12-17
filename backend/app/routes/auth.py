from datetime import datetime, timedelta, timezone
from uuid import uuid4
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field
from .. import config
from ..db import pool, tenant_tx
from ..security import COOKIE, DUMMY_HASH, User, check_password, current_user, hash_password, hash_token, login_limit, new_token

router = APIRouter(prefix="/api", tags=["auth"])


class Signup(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    password: str = Field(min_length=10, max_length=200)
    name: str = Field(min_length=1, max_length=100)
    firm_name: str | None = Field(default=None, max_length=100)   # omitted when joining by invite


class Login(BaseModel):
    email: str
    password: str


class FirmIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


def _start_session(resp: Response, user_id):
    token, h = new_token()
    with pool(config.DATABASE_URL).connection() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < now()")
        c.execute("INSERT INTO sessions VALUES (%s, %s, %s)",
                  (h, user_id, datetime.now(timezone.utc) + timedelta(days=config.SESSION_DAYS)))
    resp.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=config.COOKIE_SECURE,
                    max_age=config.SESSION_DAYS * 86400)


def _create_firm(user_id, name):
    firm = uuid4()   # always a new firm: signup can never attach someone to an existing one
    with tenant_tx(config.DATABASE_URL, user_id, firm) as c:
        c.execute("INSERT INTO firms (id, name) VALUES (%s, %s)", (firm, name.strip()))
        c.execute("INSERT INTO firm_members (firm_id, user_id, role) VALUES (%s, %s, 'owner')", (firm, user_id))
    return firm


@router.post("/signup", status_code=201)
def signup(body: Signup, request: Request, resp: Response):
    login_limit.check(("signup", request.client.host))
    try:
        with pool(config.DATABASE_URL).connection() as c:
            uid = c.execute("INSERT INTO users (email, name, password_hash) VALUES (%s,%s,%s) RETURNING id",
                            (body.email.lower(), body.name.strip(), hash_password(body.password))).fetchone()["id"]
    except UniqueViolation:
        raise HTTPException(409, "An account with this email already exists")
    firm = _create_firm(uid, body.firm_name) if body.firm_name and body.firm_name.strip() else None
    _start_session(resp, uid)
    return {"userId": uid, "firmId": firm}


@router.post("/login")
def login(body: Login, request: Request, resp: Response):
    email = body.email.lower()
    login_limit.check((request.client.host, email))
    with pool(config.DATABASE_URL).connection() as c:
        r = c.execute("SELECT id, password_hash FROM users WHERE email = %s", (email,)).fetchone()
    if not check_password(body.password, r["password_hash"] if r else DUMMY_HASH) or not r:
        raise HTTPException(401, "Email or password is incorrect")
    _start_session(resp, r["id"])
    return {"ok": True}


@router.post("/logout")
def logout(resp: Response, pd_session: str | None = Cookie(default=None)):
    if pd_session:
        with pool(config.DATABASE_URL).connection() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = %s", (hash_token(pd_session),))
    resp.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user)):
    out = []
    with tenant_tx(config.DATABASE_URL, user.id) as c:
        firms = c.execute("SELECT f.id, f.name, m.role FROM firm_members m JOIN firms f ON f.id = m.firm_id "
                          "WHERE m.user_id = %s ORDER BY f.name", (user.id,)).fetchall()
    for f in firms:
        with tenant_tx(config.DATABASE_URL, user.id, f["id"]) as c:
            f["clients"] = c.execute("SELECT id, name FROM clients ORDER BY name").fetchall()
        out.append(f)
    return {"user": user, "firms": out, "demoMode": config.DEMO_MODE}


@router.post("/firms", status_code=201)
def create_firm(body: FirmIn, user: User = Depends(current_user)):
    return {"firmId": _create_firm(user.id, body.name)}


class InviteToken(BaseModel):
    token: str


@router.post("/invites/peek")
def peek(body: InviteToken):
    with pool(config.DATABASE_URL).connection() as c:
        r = c.execute("SELECT * FROM peek_invite(%s)", (hash_token(body.token),)).fetchone()
    if not r:
        raise HTTPException(404, "Invite not found")
    return r


@router.post("/invites/accept")
def accept(body: InviteToken, user: User = Depends(current_user)):
    with pool(config.DATABASE_URL).connection() as c:
        r = c.execute("SELECT * FROM accept_invite(%s, %s)", (hash_token(body.token), user.id)).fetchone()
    if not r:
        raise HTTPException(409, "This invite is expired, used, revoked, or was sent to a different email")
    return r
