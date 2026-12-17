from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from pydantic import BaseModel, Field
from .. import config
from ..security import FirmCtx, firm_ctx, new_token

router = APIRouter(prefix="/api/firms/{firm_id}", tags=["firm"])


class ClientIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class InviteIn(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    role: str = Field(pattern="^(admin|accountant|client)$")
    client_id: UUID | None = None


class AssignIn(BaseModel):
    user_id: UUID


@router.post("/clients", status_code=201)
def create_client(body: ClientIn, ctx: FirmCtx = Depends(firm_ctx)):
    ctx.need_admin()
    try:
        with ctx.tx() as c:
            # No RETURNING: the new row becomes visible to RLS only after the insert completes.
            c.execute("INSERT INTO clients (firm_id, name) VALUES (%s, %s)", (ctx.firm_id, body.name.strip()))
            r = c.execute("SELECT id, name FROM clients WHERE name = %s", (body.name.strip(),)).fetchone()
            return r
    except UniqueViolation:
        raise HTTPException(409, "A client with this name already exists")


@router.get("/members")
def members(ctx: FirmCtx = Depends(firm_ctx)):
    ctx.need_admin()
    with ctx.tx() as c:
        rows = c.execute("""SELECT m.user_id, u.name, u.email, m.role,
            coalesce((SELECT json_agg(cm.client_id) FROM client_members cm WHERE cm.user_id = m.user_id), '[]') AS client_ids
            FROM firm_members m JOIN users u ON u.id = m.user_id WHERE m.firm_id = %s ORDER BY u.name""", (ctx.firm_id,)).fetchall()
        inv = c.execute("""SELECT id, email, role, client_id, expires_at, used_at, revoked_at FROM invites
            WHERE used_at IS NULL AND revoked_at IS NULL AND expires_at > now() ORDER BY created_at DESC""").fetchall()
    return {"members": rows, "pendingInvites": inv}


@router.delete("/members/{user_id}", status_code=204)
def remove_member(user_id: UUID, ctx: FirmCtx = Depends(firm_ctx)):
    ctx.need_admin()
    with ctx.tx() as c:
        if not c.execute("DELETE FROM firm_members WHERE firm_id=%s AND user_id=%s", (ctx.firm_id, user_id)).rowcount:
            raise HTTPException(404, "Not found")


@router.post("/clients/{client_id}/members", status_code=201)
def assign(client_id: UUID, body: AssignIn, ctx: FirmCtx = Depends(firm_ctx)):
    ctx.need_admin()
    try:
        with ctx.tx() as c:
            c.execute("INSERT INTO client_members (firm_id, client_id, user_id) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                      (ctx.firm_id, client_id, body.user_id))
    except ForeignKeyViolation:   # client or user is not part of this firm
        raise HTTPException(404, "Not found")
    return {"ok": True}


@router.delete("/clients/{client_id}/members/{user_id}", status_code=204)
def unassign(client_id: UUID, user_id: UUID, ctx: FirmCtx = Depends(firm_ctx)):
    ctx.need_admin()
    with ctx.tx() as c:
        c.execute("DELETE FROM client_members WHERE client_id=%s AND user_id=%s", (client_id, user_id))


@router.post("/invites", status_code=201)
def invite(body: InviteIn, ctx: FirmCtx = Depends(firm_ctx)):
    ctx.need_admin()
    if body.role == "client" and not body.client_id:
        raise HTTPException(422, "Choose a client workspace for a client user")
    token, h = new_token()
    exp = datetime.now(timezone.utc) + timedelta(hours=config.INVITE_HOURS)
    try:
        with ctx.tx() as c:
            c.execute("INSERT INTO invites (firm_id, client_id, email, role, token_hash, created_by, expires_at) "
                      "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                      (ctx.firm_id, body.client_id, body.email.lower(), body.role, h, ctx.user.id, exp))
    except ForeignKeyViolation:
        raise HTTPException(404, "Not found")
    # The raw token is shown once and lives in the URL fragment, so it is not sent to servers or logs.
    return {"token": token, "path": f"/#/invite/{token}", "expiresAt": exp}


@router.delete("/invites/{invite_id}", status_code=204)
def revoke(invite_id: UUID, ctx: FirmCtx = Depends(firm_ctx)):
    ctx.need_admin()
    with ctx.tx() as c:
        if not c.execute("UPDATE invites SET revoked_at = now() WHERE id=%s AND used_at IS NULL", (invite_id,)).rowcount:
            raise HTTPException(404, "Not found")
