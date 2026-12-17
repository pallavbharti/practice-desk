import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from uuid import UUID
from fastapi import Cookie, Depends, HTTPException, Request
from . import config
from .db import pool, tenant_tx

COOKIE = "pd_session"


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def check_password(pw: str, stored: str) -> bool:
    salt, h = (base64.b64decode(x) for x in stored.split("$"))
    return hmac.compare_digest(h, hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1))


DUMMY_HASH = hash_password("x" * 16)   # keeps login timing similar for unknown emails


def new_token() -> tuple[str, str]:
    t = secrets.token_urlsafe(32)
    return t, hash_token(t)


def hash_token(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


class RateLimit:
    """Small in-process sliding window. One API process in the prototype; use a shared store when scaling out."""
    def __init__(self, limit, seconds):
        self.limit, self.seconds, self.hits = limit, seconds, defaultdict(deque)

    def check(self, key):
        q, now = self.hits[key], time.monotonic()
        while q and q[0] < now - self.seconds:
            q.popleft()
        if len(q) >= self.limit:
            raise HTTPException(429, "Too many requests. Please wait and try again.")
        q.append(now)


login_limit = RateLimit(10, 300)
ask_limit = RateLimit(60, 60)


def csrf(request: Request):
    """Cookies are SameSite=Lax; mutations also need a header that a cross-site form cannot set."""
    if request.method not in ("GET", "HEAD") and request.headers.get("x-practice-desk") != "1":
        raise HTTPException(403, "Missing request header")


@dataclass
class User:
    id: UUID
    email: str
    name: str


def current_user(pd_session: str | None = Cookie(default=None)) -> User:
    if pd_session:
        with pool(config.DATABASE_URL).connection() as c:
            r = c.execute("SELECT u.id, u.email, u.name FROM sessions s JOIN users u ON u.id = s.user_id "
                          "WHERE s.token_hash = %s AND s.expires_at > now()", (hash_token(pd_session),)).fetchone()
        if r:
            return User(**r)
    raise HTTPException(401, "Please sign in")


@dataclass
class FirmCtx:
    user: User
    firm_id: UUID
    role: str

    def tx(self):
        return tenant_tx(config.DATABASE_URL, self.user.id, self.firm_id)

    def need_admin(self):
        if self.role not in ("owner", "admin"):
            raise HTTPException(403, "Only a firm owner or admin can do this")


@dataclass
class ClientCtx(FirmCtx):
    client_id: UUID
    client_name: str

    def tx(self, snapshot=False):
        return tenant_tx(config.DATABASE_URL, self.user.id, self.firm_id, self.client_id, snapshot)


def firm_ctx(firm_id: UUID, user: User = Depends(current_user)) -> FirmCtx:
    with pool(config.DATABASE_URL).connection() as c:
        role = c.execute("SELECT firm_role(%s, %s) AS r", (user.id, firm_id)).fetchone()["r"]
    if not role:
        raise HTTPException(404, "Not found")
    return FirmCtx(user, firm_id, role)


def client_ctx(client_id: UUID, user: User = Depends(current_user)) -> ClientCtx:
    """404 for both 'does not exist' and 'not yours', so IDs cannot be probed."""
    with pool(config.DATABASE_URL).connection() as c:
        r = c.execute("SELECT * FROM resolve_client(%s, %s)", (user.id, client_id)).fetchone()
    if not r:
        raise HTTPException(404, "Not found")
    return ClientCtx(user, r["firm_id"], r["role"], client_id, r["client_name"])
