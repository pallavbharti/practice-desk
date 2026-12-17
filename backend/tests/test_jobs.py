import threading
import time
import pytest
from conftest import fx
from app import config, storage, worker


def test_same_bytes_uploaded_at_the_same_moment_make_one_document(person, drain):
    a = person("A")
    c = a.client("One")
    out = []
    ts = [threading.Thread(target=lambda i=i: out.extend(a.upload(c, (f"copy{i}.pdf", fx("01_text_invoice.pdf")[1])))) for i in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len({r["documentId"] for r in out}) == 1 and sum(r["duplicate"] for r in out) == 3
    drain()
    assert len(a.http.get(f"/api/clients/{c}/documents").json()["documents"]) == 1


def test_same_bytes_in_another_client_are_separate_and_not_revealed(person):
    a, b = person("A"), person("B")
    x = a.upload(a.client("One"), fx("01_text_invoice.pdf"))[0]
    y = b.upload(b.client("One"), fx("01_text_invoice.pdf"))[0]
    assert not y["duplicate"] and x["documentId"] != y["documentId"]


def test_bad_uploads_are_rejected_one_by_one(person, monkeypatch):
    a = person("A")
    c = a.client("One")
    monkeypatch.setattr(config, "MAX_FILE_MB", 1)
    r = a.upload(c, ("x.pdf", b"MZ not a pdf"), ("empty.pdf", b""), ("big.pdf", b"%PDF-1.4" + b"0" * (1 << 20)), fx("01_text_invoice.pdf"))
    assert [x.get("code") for x in r] == ["UNSUPPORTED_TYPE", "EMPTY_FILE", "FILE_TOO_LARGE", None]
    assert not list(storage.tmp_dir().iterdir())


def test_pdf_quota_is_separate_from_images(person):
    a = person("A")
    c = a.client("One")
    base = fx("01_text_invoice.pdf")[1]
    r = a.upload(c, *[(f"{i}.pdf", base + b"\n%" + str(i).encode()) for i in range(6)])
    assert [x.get("code") for x in r].count("QUOTA_REACHED") == 1            # limit is 5 in tests
    assert a.upload(c, fx("03_scanned_invoice.png"))[0]["status"] == "queued"


def test_file_removed_when_the_database_write_fails(person, monkeypatch):
    from app.routes import documents
    a = person("A")
    c = a.client("One")
    before = set(config.STORAGE_DIR.glob("*/*/*"))
    class Boom(documents.ClientCtx):
        def tx(self, *_): raise RuntimeError("database down")
    real = documents.client_ctx
    from app.main import app
    from app.security import current_user
    app.dependency_overrides[real] = lambda client_id: Boom(type("U", (), {"id": a.id})(), a.firm, "owner", client_id, "x")
    try:
        with pytest.raises(RuntimeError):
            a.upload(c, fx("01_text_invoice.pdf"))
    finally:
        app.dependency_overrides.clear()
    assert set(config.STORAGE_DIR.glob("*/*/*")) == before


def test_orphan_sweep_keeps_known_documents(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path)
    for n in ("keep", "orphan"):
        (tmp_path / "f/c" / n).mkdir(parents=True)
    assert storage.sweep_orphans({"keep"}, older_than=-1) == 1
    assert (tmp_path / "f/c/keep").exists() and not (tmp_path / "f/c/orphan").exists()


def test_damaged_file_fails_once_and_others_finish(person, drain):
    a = person("A")
    c = a.client("One")
    bad, good = a.upload(c, fx("corrupted_invoice_expected_failure.pdf"), fx("01_text_invoice.pdf"))
    drain()
    d = a.doc(c, bad["documentId"])
    assert (d["status"], d["stage"], d["error_code"], d["attempts"], d["retryable"]) == ("failed", "extraction", "UNREADABLE_FILE", 1, False)
    assert a.http.post(f"/api/clients/{c}/documents/{bad['documentId']}/retry").status_code == 409
    assert a.doc(c, good["documentId"])["status"] == "ready"


def test_indexing_retry_after_partial_write_leaves_no_duplicates(person, drain, admin_db):
    a = person("A")
    c = a.client("One")
    d = a.upload(c, fx("02_vendor_agreement_24_pages.pdf"), fault="indexing_once")[0]["documentId"]
    worker.run_once(); worker.run_once()           # extraction, then indexing that fails after writing 100 rows
    x = a.doc(c, d)
    assert x["status"] == "queued" and x["stage"] == "indexing"
    assert admin_db.execute("SELECT count(*) AS n FROM chunks WHERE document_id=%s", (d,)).fetchone()["n"] == 100
    assert a.ask(c, "How long do we have to dispute an invoice?")["status"] == "no_documents"      # partial index stays invisible
    drain()
    r = admin_db.execute("SELECT count(*) AS n, count(DISTINCT ordinal) AS d, count(DISTINCT index_version) AS v FROM chunks WHERE document_id=%s", (d,)).fetchone()
    assert r["n"] == r["d"] > 100 and r["v"] == 1
    assert "20 business days" in a.ask(c, "How long do we have to dispute an invoice?")["answer"]


def test_attempts_are_bounded_and_manual_retry_resumes_the_failed_stage(person, drain, monkeypatch):
    from app.extraction.model import TransientError
    a = person("A")
    c = a.client("One")
    d = a.upload(c, fx("01_text_invoice.pdf"))[0]["documentId"]
    real = worker.STAGES["indexing"]
    def down(*_): raise TransientError("DEPENDENCY_DOWN", "index unavailable")
    monkeypatch.setitem(worker.STAGES, "indexing", down)
    drain()
    x = a.doc(c, d)
    assert (x["status"], x["stage"], x["attempts"]) == ("failed", "indexing", 3)
    assert x["extraction"]["invoice"]["total"]["value"] == "11890.00"       # extraction survives an indexing failure
    monkeypatch.setitem(worker.STAGES, "indexing", real)
    assert a.http.post(f"/api/clients/{c}/documents/{d}/retry").status_code == 202
    drain()
    x = a.doc(c, d)
    assert x["status"] == "ready" and [e["stage"] for e in x["events"] if e["event"] == "started"].count("extraction") == 1


def test_stale_worker_cannot_overwrite_the_new_owner(person, drain, admin_db):
    a = person("A")
    c = a.client("One")
    d = a.upload(c, fx("01_text_invoice.pdf"))[0]["documentId"]
    old = worker.Job(worker.claim("light"))
    assert worker.claim("light") is None                                     # leased: nobody else gets it
    admin_db.execute("UPDATE jobs SET lease_until = now() - interval '1 second' WHERE document_id=%s", (d,))      # old worker froze
    new = worker.claim("light")
    assert new["id"] == old.id and new["lease_token"] != old.r["lease_token"] and new["attempts"] == 2
    with pytest.raises(worker.LeaseLost):
        worker.save_page(old, {"page": 1, "method": "digital", "text": "stale"})
    worker.process(new)
    drain()
    x = a.doc(c, d)
    assert x["status"] == "ready" and "stale" not in x["pages"][0]["text"]


def test_crash_looping_job_stops(person, admin_db):
    a = person("A")
    c = a.client("One")
    d = a.upload(c, fx("01_text_invoice.pdf"))[0]["documentId"]
    for _ in range(3):
        assert worker.claim("light")["document_id"].__str__() == d           # claimed, then the process 'dies'
        admin_db.execute("UPDATE jobs SET lease_until = now() - interval '1 second' WHERE document_id=%s", (d,))
    assert worker.run_once()
    assert (a.doc(c, d)["status"], a.doc(c, d)["error_code"]) == ("failed", "WORKER_LOST")


def test_one_firm_cannot_take_every_ocr_slot(person, admin_db, drain):
    a, b = person("Busy"), person("Quiet")
    ca, cb = a.client("One"), b.client("One")
    admin_db.execute("DELETE FROM documents")
    png = fx("03_scanned_invoice.png")[1]
    for i in range(3):
        a.upload(ca, (f"{i}.png", png + bytes([i])))
    b.upload(cb, ("b.png", png + b"z"))
    while worker.run_once(("light",)):
        pass
    first, second, third = worker.claim("ocr"), worker.claim("ocr"), worker.claim("ocr")
    assert {str(first["firm_id"]), str(second["firm_id"])} == {a.firm, b.firm} and third is None
    admin_db.execute("DELETE FROM documents")


def test_finished_pages_are_not_processed_again(person, admin_db, monkeypatch, drain):
    a = person("A")
    c = a.client("One")
    d = a.upload(c, fx("02_vendor_agreement_24_pages.pdf"))[0]["documentId"]
    real, seen = worker.digital_page, []
    def flaky(pdf, n):
        seen.append(n)
        if n == 10 and seen.count(10) == 1:
            raise worker.TransientError("BLIP", "temporary")
        return real(pdf, n)
    monkeypatch.setattr(worker, "digital_page", flaky)
    drain()
    assert a.doc(c, d)["status"] == "ready" and sorted(seen) == sorted(list(range(1, 25)) + [10])
