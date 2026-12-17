import psycopg
import pytest
from conftest import ADMIN, fx


def join(owner, guest, role="accountant", client=None):
    r = owner.http.post(f"/api/firms/{owner.firm}/invites", json={"email": guest.email, "role": role, "client_id": client})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def test_signup_never_joins_an_existing_firm(person):
    a, b = person("Same Name LLP"), person("Same Name LLP")
    assert a.firm != b.firm
    assert b.http.get(f"/api/firms/{a.firm}/members").status_code == 404


def test_client_links_denied_to_unassigned_member_and_other_firm(person, drain):
    a, b, member = person("A"), person("B"), person()
    c1, c2 = a.client("One"), a.client("Two")
    assert member.http.post("/api/invites/accept", json={"token": join(a, member, client=c1)}).status_code == 200
    d = a.upload(c2, fx("01_text_invoice.pdf"))[0]["documentId"]
    drain()
    for p in ("documents", f"documents/{d}", f"documents/{d}/file", f"documents/{d}/pages/1/image", f"documents/{d}/export.json", "chats"):
        assert a.http.get(f"/api/clients/{c2}/{p}").status_code == 200
        assert member.http.get(f"/api/clients/{c2}/{p}").status_code == 404
        assert b.http.get(f"/api/clients/{c2}/{p}").status_code == 404
    assert member.http.get(f"/api/clients/{c1}/documents/{d}").status_code == 404        # right client, wrong document
    assert member.http.post(f"/api/clients/{c1}/ask", json={"question": "Who supplied tags?", "document_id": d}).status_code == 404
    assert [c["id"] for f in member.http.get("/api/me").json()["firms"] for c in f["clients"]] == [c1]


def test_removed_member_loses_access_even_to_cached_answers(person, drain):
    a, m = person("A"), person()
    c = a.client("One")
    m.http.post("/api/invites/accept", json={"token": join(a, m, client=c)})
    a.upload(c, fx("01_text_invoice.pdf"))
    drain()
    m.ask(c, "Who supplied the cable trays?")
    assert m.ask(c, "Who supplied the cable trays?")["retrieval"]["cache"] == "hit"
    assert a.http.delete(f"/api/firms/{a.firm}/members/{m.id}").status_code == 204
    assert m.http.post(f"/api/clients/{c}/ask", json={"question": "Who supplied the cable trays?"}).status_code == 404


def test_client_user_is_limited_to_own_workspace(person):
    a, u = person("A"), person()
    c1, c2 = a.client("One"), a.client("Two")
    u.http.post("/api/invites/accept", json={"token": join(a, u, "client", c1)})
    d = u.upload(c1, fx("01_text_invoice.pdf"))[0]["documentId"]
    assert u.http.get(f"/api/clients/{c2}/documents").status_code == 404
    assert u.http.delete(f"/api/clients/{c1}/documents/{d}").status_code == 403
    assert u.http.post(f"/api/firms/{a.firm}/clients", json={"name": "X"}).status_code == 403
    assert u.http.get(f"/api/firms/{a.firm}/members").status_code == 403


def test_invites_single_use_expiring_revocable_and_bound_to_email(person, admin_db):
    a, m, other = person("A"), person(), person()
    accept = lambda p, t: p.http.post("/api/invites/accept", json={"token": t}).status_code
    t = join(a, m)
    assert accept(other, t) == 409
    assert accept(m, t) == 200
    assert accept(m, t) == 409
    t = join(a, other)
    admin_db.execute("UPDATE invites SET expires_at = now() - interval '1 second' WHERE email=%s", (other.email,))
    assert accept(other, t) == 409
    t = join(a, other)
    i = a.http.get(f"/api/firms/{a.firm}/members").json()["pendingInvites"][0]["id"]
    assert a.http.delete(f"/api/firms/{a.firm}/invites/{i}").status_code == 204
    assert accept(other, t) == 409


def test_invite_cannot_change_an_existing_role(person):
    a = person("A")
    t = join(a, a, "accountant")
    assert a.http.post("/api/invites/accept", json={"token": t}).json()["role"] == "owner"


def test_chats_are_private_and_bound_to_one_client(person):
    a, admin2 = person("A"), person()
    c1, c2 = a.client("One"), a.client("Two")
    admin2.http.post("/api/invites/accept", json={"token": join(a, admin2, "admin")})
    chat = a.ask(c1, "Who supplied steel?")["chatId"]
    assert a.http.get(f"/api/clients/{c1}/chats/{chat}").status_code == 200
    assert a.http.get(f"/api/clients/{c2}/chats/{chat}").status_code == 404
    assert a.http.post(f"/api/clients/{c2}/ask", json={"question": "and who made it?", "chat_id": chat}).status_code == 404
    assert admin2.http.get(f"/api/clients/{c1}/chats/{chat}").status_code == 404


def test_mutations_need_the_request_header(person):
    a = person("A")
    r = a.http.post(f"/api/firms/{a.firm}/clients", json={"name": "X"}, headers={"X-Practice-Desk": ""})
    assert r.status_code == 403


# ---- the database enforces the same limits if application code forgets ----
def test_rls_without_context_returns_nothing(person, drain):
    from app import config
    from app.db import pool, tenant_tx
    a, b = person("A"), person("B")
    c = a.client("One")
    a.upload(c, fx("01_text_invoice.pdf"))
    drain()
    for url in (config.DATABASE_URL, config.WORKER_DATABASE_URL):
        with pool(url).connection() as conn:
            assert conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"] == 0
            assert conn.execute("SELECT count(*) AS n FROM documents").fetchone()["n"] == 0
    count = "SELECT count(*) AS n FROM chunks"
    with tenant_tx(config.DATABASE_URL, a.id, a.firm, c) as conn:
        assert conn.execute(count).fetchone()["n"] > 0
    with tenant_tx(config.DATABASE_URL, b.id, a.firm, c) as conn:      # wrong user with the right IDs
        assert conn.execute(count).fetchone()["n"] == 0
    with pool(config.DATABASE_URL).connection() as conn:               # context did not survive the transaction
        assert conn.execute("SELECT ctx_user() AS u").fetchone()["u"] is None


def test_rls_blocks_writes_into_another_tenant(person):
    from app import config
    from app.db import tenant_tx
    a, b = person("A"), person("B")
    c = a.client("One")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with tenant_tx(config.DATABASE_URL, b.id, b.firm, c) as conn:
            conn.execute("INSERT INTO chats (firm_id, client_id, user_id, title) VALUES (%s,%s,%s,'x')", (a.firm, c, b.id))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):          # cannot add yourself to an existing firm
        with tenant_tx(config.DATABASE_URL, b.id, a.firm) as conn:
            conn.execute("INSERT INTO firm_members (firm_id, user_id, role) VALUES (%s,%s,'owner')", (a.firm, b.id))


def test_app_refuses_a_role_that_can_bypass_rls():
    from app.db import pool
    with pytest.raises(RuntimeError, match="bypass row-level security"):
        pool(ADMIN)
