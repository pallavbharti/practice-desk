"""Files live at <root>/<firm>/<client>/<document>/original. Paths are built from database UUIDs, never from filenames."""
import shutil
import time
from pathlib import Path
from uuid import UUID
from . import config


def doc_dir(firm, client, doc) -> Path:
    return config.STORAGE_DIR / str(UUID(str(firm))) / str(UUID(str(client))) / str(UUID(str(doc)))


def original(firm, client, doc) -> Path:
    return doc_dir(firm, client, doc) / "original"


def remove(firm, client, doc):
    shutil.rmtree(doc_dir(firm, client, doc), ignore_errors=True)


def tmp_dir() -> Path:
    d = config.STORAGE_DIR / "_incoming"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sweep_orphans(known: set[str], older_than=3600) -> int:
    """A crash between 'file saved' and 'row committed' leaves a file with no document. Remove it later."""
    n, cut = 0, time.time() - older_than
    for d in config.STORAGE_DIR.glob("*/*/*"):
        if d.is_dir() and d.name not in known and d.stat().st_mtime < cut:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    for f in tmp_dir().iterdir():
        if f.stat().st_mtime < cut:
            f.unlink(missing_ok=True)
            n += 1
    return n
