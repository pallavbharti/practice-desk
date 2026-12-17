"""Tiny HTTP client for the evaluation and seed scripts. Uses only the public API."""
import time
import httpx


class Session:
    def __init__(self, base):
        self.h = httpx.Client(base_url=base.rstrip("/"), headers={"X-Practice-Desk": "1"}, timeout=120, follow_redirects=True)

    def req(self, method, path, ok=(200, 201, 202, 204), **kw):
        r = self.h.request(method, "/api" + path, **kw)
        if ok and r.status_code not in ok:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r if ok is None else (r.json() if r.content and r.status_code != 204 else None)

    def get(self, p, **k): return self.req("GET", p, **k)
    def post(self, p, json=None, **k): return self.req("POST", p, json=json, **k)

    def signup(self, email, password, name, firm=None):
        return self.post("/signup", {"email": email, "password": password, "name": name, "firm_name": firm})

    def upload(self, client, paths, names=None, **form):
        files = [("files", ((names or {}).get(str(p), p.name), p.read_bytes())) for p in paths]
        return self.req("POST", f"/clients/{client}/documents", files=files, data=form)["results"]

    def docs(self, client):
        return {d["id"]: d for d in self.get(f"/clients/{client}/documents")["documents"]}

    def wait(self, client, ids=None, timeout=420):
        end = time.time() + timeout
        while time.time() < end:
            d = self.docs(client)
            pick = [d[i] for i in (ids or d)]
            if all(x["status"] in ("ready", "failed") for x in pick):
                return d
            time.sleep(1)
        raise TimeoutError("documents still processing")

    def ask(self, client, q, **k):
        return self.post(f"/clients/{client}/ask", {"question": q, **k})
