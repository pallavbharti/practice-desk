"""All settings come from the environment; see .env.example."""
import os
from pathlib import Path


def _int(name, default):
    return int(os.getenv(name, default))


DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://pd_api:dev@localhost:5432/practicedesk")
WORKER_DATABASE_URL = os.getenv("WORKER_DATABASE_URL", "postgresql://pd_worker:dev@localhost:5432/practicedesk")
STORAGE_DIR = Path(os.getenv("STORAGE_DIR", "./data/files"))
STATIC_DIR = Path(os.getenv("STATIC_DIR", Path(__file__).resolve().parents[2] / "frontend" / "dist"))
MODEL_DIR = Path(os.getenv("MODEL_DIR", Path(__file__).resolve().parents[1] / "models"))

COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
DEMO_MODE = os.getenv("DEMO_MODE", "false").lower() == "true"
OPS_TOKEN = os.getenv("OPS_TOKEN", "")
SESSION_DAYS = 7
INVITE_HOURS = _int("INVITE_HOURS", 48)

MAX_FILE_MB = _int("MAX_FILE_MB", 20)
MAX_PAGES = _int("MAX_PAGES", 100)
MAX_PIXELS = _int("MAX_PIXELS", 40_000_000)
MAX_PDFS = _int("MAX_PDFS_PER_CLIENT", 50)        # required by the brief
MAX_IMAGES = _int("MAX_IMAGES_PER_CLIENT", 50)    # our own separate quota
MAX_BATCH = _int("MAX_BATCH", 20)

LEASE_SECONDS = _int("LEASE_SECONDS", 120)
STALL_SECONDS = _int("STALL_SECONDS", 300)        # no progress for this long => worker exits, lease expires
RETRY_DELAYS = [float(x) for x in os.getenv("RETRY_DELAYS", "10,40").split(",")]
OCR_PER_FIRM = _int("OCR_PER_FIRM", 1)
LIGHT_PER_FIRM = _int("LIGHT_PER_FIRM", 2)
OCR_DPI = _int("OCR_DPI", 200)

CACHE_MAX = _int("CACHE_MAX", 500)
CACHE_MAX_PER_CLIENT = _int("CACHE_MAX_PER_CLIENT", 50)
CACHE_TTL = _int("CACHE_TTL_SECONDS", 900)
SEARCH_CONFIG = "hybrid-v1"                       # bump when ranking or chunking changes

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "12"))
