import hashlib
import os
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from .. import config, storage
from ..extraction.pages import page_image, sniff
from ..security import ClientCtx, client_ctx

router = APIRouter(prefix="/api/clients/{client_id}", tags=["documents"])
PRIVATE = {"Cache-Control": "private, no-store"}
LIST = """SELECT d.id, d.filename, d.mime, d.size_bytes, d.status, d.stage, d.error_code, d.error_message, d.page_count, d.doc_type, d.title,
  d.created_at, d.ready_at, j.id AS job_id, j.attempts, j.max_attempts, j.run_after,
  coalesce(jsonb_array_length(d.extraction->'warnings'), 0) AS warnings,
  (SELECT count(*) FROM pages p WHERE p.document_id = d.id AND p.method <> 'pending_ocr') AS pages_done
  FROM documents d JOIN jobs j ON j.document_id = d.id """
NOT_RETRYABLE = {"UNREADABLE_FILE", "PASSWORD_PROTECTED", "TOO_MANY_PAGES", "IMAGE_TOO_LARGE"}


class Rejected(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


async def _store_one(f: UploadFile, ctx: ClientCtx, fault):
    """File first, then document + job in one transaction. If the transaction fails the file is removed at once."""
    tmp, h, size, head = storage.tmp_dir() / uuid4().hex, hashlib.sha256(), 0, b""
    doc = uuid4()
    try:
        with open(tmp, "wb") as out:
            while chunk := await f.read(1 << 20):
                head = head or chunk[:1024]
                size += len(chunk)
                if size > config.MAX_FILE_MB << 20:
                    raise Rejected("FILE_TOO_LARGE", f"File is larger than {config.MAX_FILE_MB} MB")
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if not size:
            raise Rejected("EMPTY_FILE", "File is empty")
        mime = sniff(head)
        if not mime:
            raise Rejected("UNSUPPORTED_TYPE", "Only PDF, PNG and JPEG files are supported")
        name = os.path.basename((f.filename or "document").replace("\\", "/")).replace("\x00", "")[:200] or "document"
        dest = storage.original(ctx.firm_id, ctx.client_id, doc)
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dest)
        with ctx.tx() as c:
            c.execute("SELECT 1 FROM clients WHERE id=%s FOR UPDATE", (ctx.client_id,))      # serialises quota and duplicate checks
            old = c.execute("SELECT d.id, d.status, d.filename, j.id AS job_id FROM documents d JOIN jobs j ON j.document_id=d.id WHERE d.sha256=%s",
                            (h.hexdigest(),)).fetchone()
            if old:
                storage.remove(ctx.firm_id, ctx.client_id, doc)
                return {"filename": name, "documentId": old["id"], "jobId": old["job_id"], "status": old["status"], "duplicate": True,
                        "message": f"Same file as '{old['filename']}'; no second copy was created"}
            pdf = mime == "application/pdf"
            n = c.execute("SELECT count(*) AS n FROM documents WHERE (mime='application/pdf') = %s", (pdf,)).fetchone()["n"]
            if n >= (config.MAX_PDFS if pdf else config.MAX_IMAGES):
                raise Rejected("QUOTA_REACHED", f"This workspace already has {n} {'PDFs' if pdf else 'images'}, which is the limit")
            c.execute("""INSERT INTO documents (id, firm_id, client_id, sha256, filename, mime, size_bytes, uploaded_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (doc, ctx.firm_id, ctx.client_id, h.hexdigest(), name, mime, size, ctx.user.id))
            job = uuid4()
            c.execute("INSERT INTO jobs (id, firm_id, client_id, document_id, fault) VALUES (%s,%s,%s,%s,%s)",
                      (job, ctx.firm_id, ctx.client_id, doc, fault))
        return {"filename": name, "documentId": doc, "jobId": job, "status": "queued", "duplicate": False}
    except Rejected as e:
        storage.remove(ctx.firm_id, ctx.client_id, doc)
        return {"filename": f.filename, "documentId": None, "status": "rejected", "code": e.code, "message": str(e)}
    except Exception:
        storage.remove(ctx.firm_id, ctx.client_id, doc)
        raise
    finally:
        tmp.unlink(missing_ok=True)


@router.post("/documents", status_code=202)
async def upload(files: list[UploadFile] = File(...), fault: str | None = Form(default=None), ctx: ClientCtx = Depends(client_ctx)):
    if len(files) > config.MAX_BATCH:
        raise HTTPException(413, f"Upload at most {config.MAX_BATCH} files at a time")
    if fault:
        if not config.DEMO_MODE or ctx.role not in ("owner", "admin"):
            raise HTTPException(403, "Failure simulation is only available to admins in demo mode")
        if fault not in ("extraction_once", "indexing_once"):
            raise HTTPException(422, "Unknown simulated failure")
    return {"results": [await _store_one(f, ctx, fault) for f in files]}


@router.get("/documents")
def list_documents(ctx: ClientCtx = Depends(client_ctx)):
    with ctx.tx() as c:
        rows = c.execute(LIST + "ORDER BY d.created_at DESC").fetchall()
        v = c.execute("SELECT index_version FROM clients WHERE id=%s", (ctx.client_id,)).fetchone()
    for r in rows:
        r["retryable"] = r["status"] == "failed" and r["error_code"] not in NOT_RETRYABLE
    return {"documents": rows, "indexVersion": v["index_version"],
            "limits": {"pdfs": config.MAX_PDFS, "images": config.MAX_IMAGES, "fileMb": config.MAX_FILE_MB, "pages": config.MAX_PAGES, "batch": config.MAX_BATCH}}


def _doc(c, doc_id):
    r = c.execute("SELECT * FROM documents WHERE id=%s", (doc_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Not found")
    return r


@router.get("/documents/{doc_id}")
def get_document(doc_id: UUID, ctx: ClientCtx = Depends(client_ctx)):
    with ctx.tx() as c:
        d = c.execute(LIST + "WHERE d.id=%s", (doc_id,)).fetchone()
        if not d:
            raise HTTPException(404, "Not found")
        d["retryable"] = d["status"] == "failed" and d["error_code"] not in NOT_RETRYABLE
        d["extraction"] = c.execute("SELECT extraction FROM documents WHERE id=%s", (doc_id,)).fetchone()["extraction"]
        d["pages"] = [r["data"] for r in c.execute("SELECT data FROM pages WHERE document_id=%s ORDER BY page", (doc_id,)).fetchall()]
        d["events"] = c.execute("SELECT at, stage, attempt, event, detail FROM job_events WHERE document_id=%s ORDER BY id", (doc_id,)).fetchall()
    return d


@router.get("/documents/{doc_id}/export.json")
def export(doc_id: UUID, ctx: ClientCtx = Depends(client_ctx)):
    """Documented output contract: see LLD/api-contracts.md."""
    with ctx.tx() as c:
        d = _doc(c, doc_id)
        if not d["extraction"]:
            raise HTTPException(409, "Extraction has not finished for this document")
        pages = [r["data"] for r in c.execute("SELECT data FROM pages WHERE document_id=%s ORDER BY page", (doc_id,)).fetchall()]
    body = {"schemaVersion": "1.0", "document": {"documentId": str(d["id"]), "filename": d["filename"], "mime": d["mime"], "sha256": d["sha256"],
                                                 "pageCount": d["page_count"], "status": d["status"], "type": d["doc_type"], "title": d["title"]},
            "transcription": [{"page": p["page"], "method": p["method"], "width": p["width"], "height": p["height"], "rotation": p["rotation"],
                               "text": p["text"], "blocks": p["blocks"]} for p in pages], **{k: v for k, v in d["extraction"].items() if k in ("invoice", "parties", "warnings")}}
    return JSONResponse(body, headers={**PRIVATE, "Content-Disposition": f'attachment; filename="{d["id"]}.json"'})


@router.get("/documents/{doc_id}/pages/{page}/image")
def image(doc_id: UUID, page: int, ctx: ClientCtx = Depends(client_ctx)):
    with ctx.tx() as c:
        d = _doc(c, doc_id)
    if not d["page_count"] or not 1 <= page <= d["page_count"]:
        raise HTTPException(404, "Not found")
    data = page_image(storage.original(ctx.firm_id, ctx.client_id, doc_id), d["mime"], page, storage.doc_dir(ctx.firm_id, ctx.client_id, doc_id))
    return Response(data, media_type="image/jpeg", headers=PRIVATE)


@router.get("/documents/{doc_id}/file")
def original_file(doc_id: UUID, ctx: ClientCtx = Depends(client_ctx)):
    with ctx.tx() as c:
        d = _doc(c, doc_id)
    p = storage.original(ctx.firm_id, ctx.client_id, doc_id)
    if not p.exists():
        raise HTTPException(410, "The stored file is unavailable")
    return FileResponse(p, media_type=d["mime"], filename=d["filename"], headers={**PRIVATE, "X-Content-Type-Options": "nosniff"})


@router.post("/documents/{doc_id}/retry", status_code=202)
def retry(doc_id: UUID, ctx: ClientCtx = Depends(client_ctx)):
    """Continues from the failed stage. Finished pages are reused and indexing replaces, never appends."""
    with ctx.tx() as c:
        d = _doc(c, doc_id)
        if d["status"] != "failed":
            raise HTTPException(409, "Only failed documents can be retried")
        if d["error_code"] in NOT_RETRYABLE:
            raise HTTPException(409, "This file itself cannot be read. Upload a corrected copy instead.")
        j = c.execute("UPDATE jobs SET status='queued', attempts=0, run_after=now(), lease_token=NULL, lease_until=NULL, updated_at=now() "
                      "WHERE document_id=%s AND status='failed' RETURNING id, stage", (doc_id,)).fetchone()
        c.execute("UPDATE documents SET status='queued', error_code=NULL, error_message=NULL WHERE id=%s", (doc_id,))
        c.execute("INSERT INTO job_events (firm_id, client_id, document_id, stage, attempt, event, detail) VALUES (%s,%s,%s,%s,0,'manual_retry',%s)",
                  (ctx.firm_id, ctx.client_id, doc_id, j["stage"], f"requested by {ctx.user.name}"))
    return {"jobId": j["id"], "status": "queued"}


@router.delete("/documents/{doc_id}", status_code=204)
def delete(doc_id: UUID, ctx: ClientCtx = Depends(client_ctx)):
    if ctx.role == "client":
        raise HTTPException(403, "Ask your accountant to remove documents")
    with ctx.tx() as c:
        _doc(c, doc_id)
        c.execute("DELETE FROM documents WHERE id=%s", (doc_id,))
        c.execute("UPDATE clients SET index_version = index_version + 1 WHERE id=%s", (ctx.client_id,))
    storage.remove(ctx.firm_id, ctx.client_id, doc_id)
