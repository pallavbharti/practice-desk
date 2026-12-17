"""Integration tests run against a real PostgreSQL database (default: pd_test) because RLS and locking cannot be mocked."""
import os
import sys
import tempfile
from pathlib import Path

ADMIN = os.getenv("TEST_ADMIN_DATABASE_URL", "postgresql://postgres:dev@localhost:5432/pd_test")
host = ADMIN.split("@", 1)[1]
os.environ.update(DATABASE_URL=f"postgresql://pd_api:dev@{host}", WORKER_DATABASE_URL=f"postgresql://pd_worker:dev@{host}",
                  STORAGE_DIR=tempfile.mkdtemp(prefix="pd-test-"), DEMO_MODE="true", OPS_TOKEN="test-ops", RETRY_DELAYS="0,0", MAX_PDFS_PER_CLIENT="5",
                  GEMINI_API_KEY="", GROQ_API_KEY="", ADMIN_DATABASE_URL=ADMIN, API_DB_PASSWORD="dev", WORKER_DB_PASSWORD="dev", STATIC_DIR="/nonexistent")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import psycopg
import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


@pytest.fixture(scope="session", autouse=True)
def database():
    from app.migrate import main
    main()
    with psycopg.connect(ADMIN) as c:
        c.execute("TRUNCATE users, firms CASCADE")


@pytest.fixture(scope="session")
def app(database):
    from app.main import app
    with TestClient(app) as c:
        yield app


@pytest.fixture
def admin_db():
    with psycopg.connect(ADMIN, autocommit=True, row_factory=psycopg.rows.dict_row) as c:
        yield c


class Person:
    n = 0

    def __init__(self, app, firm=None):
        from app.security import login_limit
        login_limit.hits.clear()
        Person.n += 1
        self.email = f"p{Person.n}-{os.getpid()}@example.com"
        self.http = TestClient(app, headers={"X-Practice-Desk": "1"})
        r = self.http.post("/api/signup", json={"email": self.email, "password": "correct horse", "name": f"P{Person.n}", "firm_name": firm})
        assert r.status_code == 201, r.text
        self.id, self.firm = r.json()["userId"], r.json()["firmId"]

    def client(self, name):
        return self.http.post(f"/api/firms/{self.firm}/clients", json={"name": name}).json()["id"]

    def upload(self, client, *files, **form):
        fs = [("files", (n, b)) for n, b in files]
        r = self.http.post(f"/api/clients/{client}/documents", files=fs, data=form)
        assert r.status_code == 202, r.text
        return r.json()["results"]

    def doc(self, client, id):
        return self.http.get(f"/api/clients/{client}/documents/{id}").json()

    def ask(self, client, q, **k):
        r = self.http.post(f"/api/clients/{client}/ask", json={"question": q, **k})
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def person(app):
    return lambda firm=None: Person(app, firm)


@pytest.fixture
def drain():
    from app.worker import run_once
    def go():
        n = 0
        while run_once():
            n += 1
            assert n < 100
        return n
    return go


def fx(name):
    p = next(FIXTURES.glob("*/" + name))
    return p.name, p.read_bytes()
