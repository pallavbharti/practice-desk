import json
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from ..search.answer import ask
from ..security import ClientCtx, ask_limit, client_ctx

router = APIRouter(prefix="/api/clients/{client_id}", tags=["chat"])


class Ask(BaseModel):
    question: str = Field(min_length=3, max_length=600)
    document_id: UUID | None = None
    chat_id: UUID | None = None


@router.post("/ask")
def ask_question(body: Ask, ctx: ClientCtx = Depends(client_ctx)):
    """Each question is answered on its own evidence. Earlier turns are stored for reading, not fed into later answers."""
    ask_limit.check(ctx.user.id)
    with ctx.tx() as c:       # both IDs must belong to this client; RLS hides anything else
        if body.document_id:
            d = c.execute("SELECT status FROM documents WHERE id=%s", (body.document_id,)).fetchone()
            if not d:
                raise HTTPException(404, "Not found")
            if d["status"] != "ready":
                raise HTTPException(409, "That document is not ready to search yet")
        if body.chat_id and not c.execute("SELECT 1 FROM chats WHERE id=%s", (body.chat_id,)).fetchone():
            raise HTTPException(404, "Not found")
    out = jsonable_encoder(ask(ctx, body.question, body.document_id))
    with ctx.tx() as c:
        chat = body.chat_id or c.execute("INSERT INTO chats (firm_id, client_id, user_id, title) VALUES (%s,%s,%s,%s) RETURNING id",
                                         (ctx.firm_id, ctx.client_id, ctx.user.id, body.question[:80])).fetchone()["id"]
        c.execute("INSERT INTO messages (firm_id, client_id, chat_id, question, answer) VALUES (%s,%s,%s,%s,%s)",
                  (ctx.firm_id, ctx.client_id, chat, body.question, json.dumps(out)))
    return {"chatId": chat, **out}


@router.get("/chats")
def chats(ctx: ClientCtx = Depends(client_ctx)):
    with ctx.tx() as c:
        return c.execute("SELECT id, title, created_at FROM chats ORDER BY created_at DESC LIMIT 50").fetchall()


@router.get("/chats/{chat_id}")
def chat(chat_id: UUID, ctx: ClientCtx = Depends(client_ctx)):
    with ctx.tx() as c:
        r = c.execute("SELECT id, title FROM chats WHERE id=%s", (chat_id,)).fetchone()
        if not r:
            raise HTTPException(404, "Not found")
        r["messages"] = c.execute("SELECT question, answer, created_at FROM messages WHERE chat_id=%s ORDER BY id", (chat_id,)).fetchall()
    return r
