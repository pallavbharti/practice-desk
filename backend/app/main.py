import hmac
import logging
import threading
import time
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from . import config
from .db import close_pools, pool
from .routes import auth, chat, documents, firms
from .search.cache import cache
from .security import csrf

log = logging.getLogger("uvicorn.error")
latencies: list[float] = []


def _warm():
    """Load the embedding model before the first question instead of during it."""
    try:
        from .search.embed import embed
        embed(["warm up"])
    except Exception as e:
        log.warning("embedding model unavailable (%s); keyword search only", type(e).__name__)


@asynccontextmanager
async def lifespan(_):
    pool(config.DATABASE_URL)      # fails fast if the role could bypass row-level security
    threading.Thread(target=_warm, daemon=True).start()
    yield
    close_pools()


app = FastAPI(title="Practice Desk API", version="1.0", lifespan=lifespan, dependencies=[Depends(csrf)], docs_url="/api/docs", openapi_url="/api/openapi.json")
for r in (auth.router, firms.router, documents.router, chat.router):
    app.include_router(r)


@app.middleware("http")
async def headers(request: Request, call_next):
    t = time.perf_counter()
    limit = (config.MAX_FILE_MB * config.MAX_BATCH + 5) << 20
    if int(request.headers.get("content-length") or 0) > limit:
        return JSONResponse({"detail": "Upload is too large"}, 413)
    resp = await call_next(request)
    if request.url.path.endswith("/ask"):
        latencies.append((time.perf_counter() - t) * 1000)
        del latencies[:-500]
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith("/api/docs"):
        resp.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@app.get("/api/health")
def health():
    with pool(config.DATABASE_URL).connection() as c:
        c.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/ops/metrics")
def metrics(x_ops_token: str = Header(default="")):
    """Backlog and query signals. Counts only, no tenant data."""
    if not config.OPS_TOKEN or not hmac.compare_digest(x_ops_token, config.OPS_TOKEN):
        raise HTTPException(404, "Not found")
    with pool(config.DATABASE_URL).connection() as c:
        lanes = c.execute("SELECT * FROM queue_metrics()").fetchall()
    s = sorted(latencies)
    return {"queue": lanes, "ask": {"samples": len(s), "p50Ms": round(s[len(s) // 2], 1) if s else None, "p95Ms": round(s[int(len(s) * .95)], 1) if s else None},
            "cache": {"entries": len(cache.d), "hits": cache.hits, "misses": cache.misses}}


if config.STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=config.STATIC_DIR / "assets"), name="assets")

    @app.get("/")
    def index():
        return FileResponse(config.STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
