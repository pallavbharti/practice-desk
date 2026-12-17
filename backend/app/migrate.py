"""Applies migrations with the owner credentials, then sets runtime role passwords.
Runs as a one-shot container; the app containers never receive the owner URL."""
import os
from pathlib import Path
import psycopg
from psycopg import sql


def main():
    with psycopg.connect(os.environ["ADMIN_DATABASE_URL"]) as c:
        c.execute("CREATE TABLE IF NOT EXISTS public.schema_migrations (name text PRIMARY KEY, at timestamptz DEFAULT now())")
        done = {r[0] for r in c.execute("SELECT name FROM public.schema_migrations")}
        for f in sorted((Path(__file__).resolve().parents[1] / "migrations").glob("*.sql")):
            if f.name not in done:
                c.execute(f.read_text())
                c.execute("INSERT INTO public.schema_migrations (name) VALUES (%s)", (f.name,))
                print("applied", f.name)
        for role, var in (("pd_api", "API_DB_PASSWORD"), ("pd_worker", "WORKER_DB_PASSWORD")):
            c.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(os.environ[var])))
        c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO pd_api, pd_worker").format(sql.Identifier(c.info.dbname)))
    print("migrations up to date")


if __name__ == "__main__":
    main()
