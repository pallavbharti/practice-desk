"""Background worker.  python -m app.worker --lanes light   |   --lanes ocr

Queue rules:
- claim: FOR UPDATE SKIP LOCKED under a short per-lane lock, so per-firm limits hold with many workers
- lease: each claim gets a new token; every write re-checks it, so a stale worker cannot overwrite newer results
- retry: bounded attempts per stage with backoff; a crashed worker's attempt also counts
- resume: finished pages are saved, so a retry continues from the next page
- publish: index rows are written under a new version and become visible in the same transaction as 'ready'"""
import argparse
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
import pdfplumber
from psycopg import OperationalError
from . import config, storage
from .db import pool, tenant_tx
from .extraction import fields
from .extraction.model import PermanentError, TransientError
from .extraction.pages import digital_page, load_image, ocr_page, open_pdf

log = logging.getLogger("worker")
URL = lambda: config.WORKER_DATABASE_URL


class LeaseLost(Exception):
    pass


CLAIM = """
WITH next AS (
  SELECT j.id FROM jobs j
  WHERE j.lane = %(lane)s
    AND ((j.status = 'queued' AND j.run_after <= now()) OR (j.status = 'running' AND j.lease_until < now()))
    AND (SELECT count(*) FROM jobs r WHERE r.firm_id = j.firm_id AND r.lane = j.lane AND r.status = 'running'
           AND r.lease_until >= now()) < %(per_firm)s
  ORDER BY (SELECT max(r.started_at) FROM jobs r WHERE r.firm_id = j.firm_id AND r.lane = j.lane) NULLS FIRST, j.created_at
  LIMIT 1 FOR UPDATE SKIP LOCKED)
UPDATE jobs SET status = 'running', attempts = attempts + 1, lease_token = gen_random_uuid(),
  lease_until = now() + make_interval(secs => %(lease)s), started_at = now(), updated_at = now()
FROM next WHERE jobs.id = next.id RETURNING jobs.*"""


def claim(lane):
    per = config.OCR_PER_FIRM if lane == "ocr" else config.LIGHT_PER_FIRM
    with pool(URL()).connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtext('claim:' || %s))", (lane,))
        return c.execute(CLAIM, {"lane": lane, "per_firm": per, "lease": config.LEASE_SECONDS}).fetchone()


class Job:
    def __init__(self, row):
        self.r = row
        self.id, self.doc, self.firm, self.client = row["id"], row["document_id"], row["firm_id"], row["client_id"]
        self.progress = time.monotonic()
        self.lost = False

    @contextmanager
    def tx(self):
        """Tenant-scoped transaction that first proves this worker still owns the job."""
        with tenant_tx(URL(), None, self.firm, self.client) as c:
            ok = c.execute("SELECT 1 FROM jobs WHERE id = %s AND lease_token = %s AND status = 'running' FOR UPDATE",
                           (self.id, self.r["lease_token"])).fetchone()
            if not ok:
                raise LeaseLost()
            yield c
        self.progress = time.monotonic()

    def event(self, c, event, detail=None):
        c.execute("INSERT INTO job_events (firm_id, client_id, document_id, stage, attempt, event, detail) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (self.firm, self.client, self.doc, self.r["stage"], self.r["attempts"], event, detail))

    def fault(self, name):
        """Demo-only failure injection: fires on the first attempt, so the retry shows the recovery path."""
        return config.DEMO_MODE and self.r["fault"] == name and self.r["attempts"] == 1

    @contextmanager
    def heartbeat(self):
        stop = threading.Event()

        def beat():
            while not stop.wait(config.LEASE_SECONDS / 4):
                if time.monotonic() - self.progress > config.STALL_SECONDS:
                    log.error("job %s stalled; exiting so the lease expires", self.id)
                    os._exit(70)
                try:
                    with pool(URL()).connection() as c:
                        n = c.execute("UPDATE jobs SET lease_until = now() + make_interval(secs => %s) WHERE id=%s AND lease_token=%s",
                                      (config.LEASE_SECONDS, self.id, self.r["lease_token"])).rowcount
                    if not n:
                        self.lost = True
                        return
                except OperationalError:
                    pass
        t = threading.Thread(target=beat, daemon=True)
        t.start()
        try:
            yield
        finally:
            stop.set()


# ---------------- stages ----------------
def save_page(job, page):
    with job.tx() as c:
        c.execute("""INSERT INTO pages (firm_id, client_id, document_id, page, method, data) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (document_id, page) DO UPDATE SET method = excluded.method, data = excluded.data""",
                  (job.firm, job.client, job.doc, page["page"], page["method"], json.dumps(page)))


def stored_pages(job):
    with tenant_tx(URL(), None, job.firm, job.client) as c:
        return [r["data"] for r in c.execute("SELECT data FROM pages WHERE document_id=%s ORDER BY page", (job.doc,)).fetchall()]


def next_stage(job, stage, lane):
    with job.tx() as c:
        job.event(c, "stage_done")
        c.execute("UPDATE jobs SET stage=%s, lane=%s, status='queued', attempts=0, run_after=now(), lease_token=NULL, lease_until=NULL, "
                  "last_error=NULL, updated_at=now() WHERE id=%s", (stage, lane, job.id))
        c.execute("UPDATE documents SET stage=%s WHERE id=%s", (stage, job.doc))


def finish_extraction(job):
    pages = stored_pages(job)
    data = fields.extract(str(job.doc), pages)
    with job.tx() as c:
        c.execute("UPDATE documents SET extraction=%s, doc_type=%s, title=%s WHERE id=%s",
                  (json.dumps(data), data["documentType"], data["title"], job.doc))
    next_stage(job, "indexing", "light")


def run_extraction(job, mime):
    path = storage.original(job.firm, job.client, job.doc)
    if not path.exists():
        raise TransientError("FILE_UNAVAILABLE", "The stored file could not be read")
    n = len(open_pdf(path)) if mime == "application/pdf" else (load_image(path) is not None) * 1
    with job.tx() as c:
        c.execute("UPDATE documents SET page_count=%s WHERE id=%s", (n, job.doc))
    if job.fault("extraction_once"):
        raise TransientError("SIMULATED", "Simulated temporary extraction failure")
    done = {p["page"]: p["method"] for p in stored_pages(job)}
    if mime != "application/pdf":
        if 1 not in done:
            img = load_image(path)
            save_page(job, {"page": 1, "method": "pending_ocr", "regions": [], "width": img.shape[1], "height": img.shape[0]})
        done[1] = "pending_ocr"
    else:
        try:
            with pdfplumber.open(path) as pdf:
                for i in range(1, n + 1):
                    if i not in done:
                        page = digital_page(pdf, i)
                        pdf.pages[i - 1].close()
                        save_page(job, page)
                        done[i] = page["method"]
        except (PermanentError, TransientError, LeaseLost, OperationalError):
            raise
        except Exception as e:      # parser errors on malformed content are not going to change on retry
            raise PermanentError("UNREADABLE_FILE", f"This PDF could not be parsed ({type(e).__name__}).")
    if "pending_ocr" in done.values():
        next_stage(job, "ocr", "ocr")
    else:
        finish_extraction(job)


def run_ocr(job, mime):
    path = storage.original(job.firm, job.client, job.doc)
    for p in stored_pages(job):
        if p["method"] == "pending_ocr":
            save_page(job, ocr_page(path, mime, p["page"], p["regions"], storage.doc_dir(job.firm, job.client, job.doc)))
    finish_extraction(job)


def run_indexing(job, _mime):
    from .search.chunker import chunks
    from .search.embed import MODEL_NAME, embed, to_pg
    pages = stored_pages(job)
    with tenant_tx(URL(), None, job.firm, job.client) as c:
        d = c.execute("SELECT extraction, title, active_version FROM documents WHERE id=%s", (job.doc,)).fetchone()
    version = d["active_version"] + 1
    cs = chunks(pages, d["title"] or "")
    vecs = embed([x["heading"] + ". " + x["text"] for x in cs])
    parties = fields.index_parties(fields.Doc(str(job.doc), pages), d["extraction"])
    with job.tx() as c:          # clear whatever an earlier attempt wrote for this unpublished version
        c.execute("DELETE FROM chunks WHERE document_id=%s AND index_version=%s", (job.doc, version))
        c.execute("DELETE FROM parties WHERE document_id=%s AND index_version=%s", (job.doc, version))
    for i in range(0, len(cs), 100):
        with job.tx() as c:
            with c.cursor() as cur:
                cur.executemany("""INSERT INTO chunks (firm_id, client_id, document_id, index_version, ordinal, kind, page, section, heading, text,
                    lines, method, needs_review, embedding_model, embedding) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)""",
                                [(job.firm, job.client, job.doc, version, x["ordinal"], x["kind"], x["page"], x["section"], x["heading"], x["text"],
                                  json.dumps(x["lines"]), x["method"], x["needs_review"], MODEL_NAME, to_pg(v))
                                 for x, v in zip(cs[i:i + 100], vecs[i:i + 100])])
        if job.fault("indexing_once"):
            raise TransientError("SIMULATED", "Simulated temporary indexing failure after part of the index was written")
    if job.fault("indexing_once"):
        raise TransientError("SIMULATED", "Simulated temporary indexing failure")
    with job.tx() as c:
        with c.cursor() as cur:
            cur.executemany("""INSERT INTO parties (firm_id, client_id, document_id, index_version, role, name, name_key, alias_key, name_source,
                gstin, gstin_source, needs_review) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            [(job.firm, job.client, job.doc, version, p["role"], p["name"], p["name_key"], p["alias_key"], json.dumps(p["name_source"]),
                              p["gstin"], json.dumps(p["gstin_source"]) if p["gstin_source"] else None, p["needs_review"]) for p in parties])
        # Publish: one transaction makes the whole index visible, marks Ready and retires every cached answer for this client.
        c.execute("UPDATE documents SET status='ready', stage='done', active_version=%s, ready_at=now(), error_code=NULL, error_message=NULL WHERE id=%s",
                  (version, job.doc))
        c.execute("DELETE FROM chunks WHERE document_id=%s AND index_version<>%s", (job.doc, version))
        c.execute("DELETE FROM parties WHERE document_id=%s AND index_version<>%s", (job.doc, version))
        c.execute("UPDATE clients SET index_version = index_version + 1 WHERE id=%s", (job.client,))
        c.execute("UPDATE jobs SET status='done', lease_token=NULL, lease_until=NULL, last_error=NULL, updated_at=now() WHERE id=%s", (job.id,))
        job.event(c, "ready", f"{len(cs)} passages indexed")


STAGES = {"extraction": run_extraction, "ocr": run_ocr, "indexing": run_indexing}


def fail(job, code, message, retryable):
    a, m = job.r["attempts"], job.r["max_attempts"]
    again = retryable and a < m
    with job.tx() as c:
        if again:
            delay = config.RETRY_DELAYS[min(a - 1, len(config.RETRY_DELAYS) - 1)]
            c.execute("UPDATE jobs SET status='queued', run_after=now()+make_interval(secs=>%s), lease_token=NULL, lease_until=NULL, last_error=%s, "
                      "updated_at=now() WHERE id=%s", (delay, message, job.id))
            c.execute("UPDATE documents SET status='queued', error_code=%s, error_message=%s WHERE id=%s", (code, message, job.doc))
            job.event(c, "retry_scheduled", f"{code}: {message} (next try in {delay:g}s)")
        else:
            c.execute("UPDATE jobs SET status='failed', lease_token=NULL, lease_until=NULL, last_error=%s, updated_at=now() WHERE id=%s", (message, job.id))
            c.execute("UPDATE documents SET status='failed', error_code=%s, error_message=%s WHERE id=%s", (code, message, job.doc))
            job.event(c, "failed", f"{code}: {message}")


def process(row):
    job = Job(row)
    try:
        if row["attempts"] > row["max_attempts"]:       # its last worker died without reporting back
            job.r["attempts"] = row["max_attempts"]
            return fail(job, "WORKER_LOST", "Processing stopped unexpectedly too many times", False)
        with job.heartbeat():
            with job.tx() as c:
                mime = c.execute("UPDATE documents SET status='processing', stage=%s WHERE id=%s RETURNING mime", (row["stage"], job.doc)).fetchone()["mime"]
                job.event(c, "started")
            try:
                STAGES[row["stage"]](job, mime)
            except PermanentError as e:
                fail(job, e.code, str(e), False)
            except TransientError as e:
                fail(job, e.code, str(e), True)
            except (LeaseLost, OperationalError):
                raise
            except Exception as e:
                log.exception("job %s", job.id)
                fail(job, "INTERNAL_ERROR", f"Unexpected {type(e).__name__} during {row['stage']}", True)
    except LeaseLost:
        log.warning("job %s: lease lost, discarding this worker's result", job.id)


def run_once(lanes=("light", "ocr")):
    """Processes at most one job. Used by the loop and by the tests."""
    for lane in lanes:
        row = claim(lane)
        if row:
            process(row)
            return True
    return False


def sweep():
    with pool(URL()).connection() as c:
        known = {str(r["document_id"]) for r in c.execute("SELECT document_id FROM jobs").fetchall()}
    n = storage.sweep_orphans(known)
    if n:
        log.info("removed %d orphan files", n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lanes", default="light,ocr")
    lanes = ap.parse_args().lanes.split(",")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("worker started, lanes=%s", lanes)
    last_sweep = 0.0
    while True:
        try:
            if "light" in lanes and time.monotonic() - last_sweep > 1800:
                sweep()
                last_sweep = time.monotonic()
            if not run_once(lanes):
                time.sleep(1)
        except OperationalError as e:
            log.warning("database unavailable (%s); retrying", type(e).__name__)
            time.sleep(3)


if __name__ == "__main__":
    main()
