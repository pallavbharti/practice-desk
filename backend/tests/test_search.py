import json
import pytest
from conftest import fx
from app.search import answer, llm
from app.search.cache import EvidenceCache


@pytest.fixture(scope="module")
def cedar(app):
    from conftest import Person
    from app.worker import run_once
    a = Person(app, "A")
    c = a.client("Cedar")
    a.upload(c, fx("02_vendor_agreement_24_pages.pdf"), fx("01_cold_chain_service_notice.pdf"))
    while run_once():
        pass
    return a, c


def test_question_splitting():
    s = answer.split_parts
    assert s("Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer? Cite the bill separately.") == \
        ["Who supplied our steel", "who manufactured it", "what GSTIN belongs to the manufacturer"]
    assert s("How many days do we have to file?") == ["How many days do we have to file"]


def test_buried_clause_with_source_lines_and_override(cedar):
    a, c = cedar
    r = a.ask(c, "What is the claim deadline for a delayed temperature-controlled shipment?")
    top = r["citations"][0]
    assert r["status"] == "answered" and top["page"] == 13 and "14 calendar days" in top["quote"]
    assert len(top["bboxes"]) == 2 and top["context"]
    assert any(d["citation"]["page"] == 1 and "30 calendar days" in d["citation"]["quote"] and d["resolved"] for d in r["distinctions"])


def test_one_document_filter(cedar):
    a, c = cedar
    notice = next(d["id"] for d in a.http.get(f"/api/clients/{c}/documents").json()["documents"] if d["doc_type"] == "notice")
    assert a.ask(c, "How long do we have to dispute an invoice?", document_id=notice)["status"] == "not_found"


def test_cache_key_changes_with_every_scope_input():
    k = lambda **o: EvidenceCache.key(*{"firm": "f", "client": "c", "doc": None, "q": "Who?", "v": 1, **o}.values())
    base = k()
    assert k(q="  WHO? ") == base
    assert len({base, k(firm="g"), k(client="d"), k(doc="x"), k(q="What?"), k(v=2)}) == 6


def test_cache_limits(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "CACHE_MAX_PER_CLIENT", 2)
    c = EvidenceCache()
    for i in range(4):
        c.put(("client", str(i)), i)
    assert c.get(("client", "0")) is None and c.get(("client", "3"))["value"] == 3
    monkeypatch.setattr(config, "CACHE_TTL", -1)
    assert c.get(("client", "3")) is None


def test_new_document_retires_cached_evidence(person, drain):
    a = person("A")
    c = a.client("One")
    a.upload(c, fx("01_text_invoice.pdf"))
    drain()
    q = "Who supplied our steel?"
    assert a.ask(c, q)["status"] == "not_found" and a.ask(c, q)["retrieval"]["cache"] == "hit"
    a.upload(c, fx("01_steel_tax_invoice.pdf"))
    assert a.ask(c, q)["retrieval"]["cache"] == "hit"            # still uploading: nothing searchable has changed
    drain()
    r = a.ask(c, q)
    assert r["retrieval"]["cache"] == "miss" and "Northforge" in r["answer"]


P = {"E1": "A remedy request must be received within 14 calendar days after the scheduled delivery date."}


@pytest.mark.parametrize("out,reason", [
    ({"supported": True, "answer": "Within 14 calendar days.", "evidence": [{"id": "E1", "quote": "within 14 calendar days"}]}, None),
    ({"supported": False, "answer": "", "evidence": []}, None),
    ({"supported": True, "answer": "Within 14 days.", "evidence": [{"id": "E9", "quote": "within 14 calendar days"}]}, "unknown_evidence_id"),
    ({"supported": True, "answer": "Within 14 days.", "evidence": [{"id": "E1", "quote": "within fourteen days"}]}, "quote_not_in_source"),
    ({"supported": True, "answer": "Within 30 days.", "evidence": [{"id": "E1", "quote": "within 14 calendar days"}]}, "unsupported_figure"),
    ({"supported": True, "answer": "GSTIN 05DEMOX0441J1ZX.", "evidence": [{"id": "E1", "quote": "within 14 calendar days"}]}, "unsupported_figure"),
    ({"supported": True, "answer": "Yes.", "evidence": []}, "no_evidence"),
    ("text", "bad_format")])
def test_llm_output_is_verified(out, reason):
    assert llm.verify(out, P) == reason


def test_llm_paths(cedar, monkeypatch):
    """The provider is stubbed: these check our handling, not a live model."""
    import httpx
    a, c = cedar
    q = "How long must manifest records be kept?"
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", "k")
    seen = []
    def good(prompt):
        seen.append(prompt)
        return json.dumps({"supported": True, "answer": "Records must be kept for 18 months after closing the case.",
                           "evidence": [{"id": next(l.split("=")[1].rstrip(">") for l in prompt.split("\n") if l.startswith("<passage") and "remain available for 18 months" in prompt.split(l)[1].split("</passage>")[0]),
                                         "quote": "must remain available for 18 months"}]})
    monkeypatch.setattr(llm, "_gemini", good)
    r = a.ask(c, q)
    assert r["answer"].startswith("Records must be kept") and r["citations"][0]["page"] == 10 and r["parts"][0]["wording"] == "gemini"
    assert len(seen[0]) < 12000                                  # top passages only; the agreement is about 58,000 characters
    monkeypatch.setattr(llm, "_gemini", lambda p: json.dumps({"supported": True, "answer": "Keep them for 99 months.", "evidence": [{"id": "E1", "quote": "x"}]}))
    r = a.ask(c, q)
    assert "99" not in r["answer"] and "18 months" in r["answer"] and "rejected" in r["parts"][0]["wording"]
    def down(p): raise httpx.ConnectTimeout("slow")
    monkeypatch.setattr(llm, "_gemini", down)
    r = a.ask(c, q)
    assert "18 months" in r["answer"] and "gemini_failed" in r["parts"][0]["wording"]


def test_keyword_search_still_works_when_embeddings_fail(cedar, monkeypatch):
    from app.search import retrieve
    a, c = cedar
    def broken(*_): raise RuntimeError("model missing")
    monkeypatch.setattr(retrieve, "embed", broken)
    r = a.ask(c, "How long do we have to log invoice disputes?")
    assert r["retrieval"]["degraded"] and "20 business days" in r["answer"]
