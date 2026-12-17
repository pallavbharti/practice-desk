"""Database access. Every tenant query runs inside `tenant_tx`, which sets the
RLS context with SET LOCAL semantics: it disappears at commit/rollback, so a
pooled connection can never carry one request's tenant into the next."""
from contextlib import contextmanager
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pools: dict[str, ConnectionPool] = {}


def pool(url: str, size: int = 10) -> ConnectionPool:
    if url not in _pools:
        p = ConnectionPool(url, min_size=1, max_size=size, kwargs={"row_factory": dict_row}, open=True)
        with p.connection() as c:
            _assert_safe_role(c)
        _pools[url] = p
    return _pools[url]


def close_pools():
    for p in _pools.values():
        p.close()
    _pools.clear()


def _assert_safe_role(conn):
    """Refuse to start if the runtime role could ignore RLS."""
    r = conn.execute("""SELECT rolname, rolsuper, rolbypassrls,
        EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relkind='r' AND c.relowner=r.oid) AS owns
        FROM pg_roles r WHERE rolname = current_user""").fetchone()
    if r["rolsuper"] or r["rolbypassrls"] or r["owns"]:
        raise RuntimeError(f"Unsafe database role {r['rolname']}: it can bypass row-level security")


@contextmanager
def tenant_tx(url: str, user=None, firm=None, client=None, snapshot=False):
    with pool(url).connection() as conn:
        with conn.transaction():
            if snapshot:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.firm_id', %s, true), "
                         "set_config('app.client_id', %s, true)",
                         (str(user or ""), str(firm or ""), str(client or "")))
            yield conn
