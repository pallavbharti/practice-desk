"""Question -> evidence (cacheable) -> answer. Without an LLM the answer quotes the exact source sentence."""
import re
import time
from datetime import datetime, timezone
from . import facts, llm
from .cache import cache
from .embed import embed
from .retrieve import follow_references, search

NOT_FOUND = "Not found in the indexed documents."
DURATION = re.compile(r"\b(?:\d+|one|two|three|seven|ten|fifteen|thirty|sixty|ninety)[- ](?:(?:calendar|business|working)[- ])?(?:hours?|days?|weeks?|months?|years?)\b", re.I)
PERCENT = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|per ?cent)", re.I)
MONEY = re.compile(r"(?:INR|Rs\.?|₹|\$|€|£)\s*-?[\d,]+(?:\.\d+)?|\b\d[\d,]*\.\d{2}\b")
WHEN = re.compile(r"\b\d{1,2}[ /-](?:[A-Za-z]{3,9}|\d{1,2})[ /-]\d{4}\b")
DOC_WORDS = [("credit_note", r"credit note"), ("gst_registration", r"registration"), ("register", r"\bregister\b"),
             ("agreement", r"agreement|contract"), ("notice", r"\bnotice\b"), ("invoice", r"\binvoices?\b|\bbills?\b")]
CODES = r"\b(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{4,}\b"       # identifiers such as TC-7713
SIM_OK, SIM_STRONG = 0.45, 0.60       # measured on the evaluation questions; see EVALUATION.md


def split_parts(q):
    parts = []
    for s in re.split(r"[?;\n]+|(?<=[a-z])\.\s+", q):
        for p in re.split(r"(?:,\s*(?:and|or)?|\s(?:and|or))\s+(?=(?:who|what|which|when|how|whose|does|do|is there)\b)", s, flags=re.I):
            p = p.strip(" ,.")
            p = re.sub(r"^(and|or)\s+", "", p, flags=re.I)
            if len(re.findall(r"\w+", p)) >= 2 and not re.match(r"(please )?(cite|show|include|quote|list your|give (the )?(citation|source)|with (citations|sources))\b", p, re.I):
                parts.append(p)
    return parts[:6] or [q.strip()]


def answer_shape(q):
    """What the answer must contain. A passage without it cannot answer the question."""
    if re.search(r"\b(how long|how many (days|hours|months|weeks)|deadline|time limit|within what|notice period|how much (notice|time)|retention)\b", q, re.I):
        return DURATION
    if re.search(r"\b(percent\w*|interest rate|rate of|tax rate|penalty rate)\b|%", q, re.I):
        return PERCENT
    if re.search(r"\b(how much|amount|what (is|was) the (cost|price|fee))\b", q, re.I):
        return MONEY
    if re.search(r"^(on )?(when|what date|which date)\b", q, re.I):
        return re.compile(f"{WHEN.pattern}|{DURATION.pattern}", re.I)
    return None


SAYS = r"(?:state|say|mention|give|specify|list|show|contain|include|supply|set|define|provide|name|require)s?"


def doc_filter(part, available):
    """'Does the notice state...' or 'according to the agreement' looks only at that kind of document."""
    types = []
    for name, pat in DOC_WORDS:
        src = rf"\b(?:the|this|our|that)\s+(?:[\w-]+\s+)?(?:{pat})\s+(?:itself\s+)?{SAYS}\b|\b(?:in|according to|under|per|from)\s+(?:the|this|our)\s+(?:[\w-]+\s+)?(?:{pat})"
        if name in available and re.search(src, part, re.I):
            types.append(name)
    return types or None


def sentences(chunk):
    if chunk["kind"] == "row":
        return [chunk["text"]]
    lines = [l["text"] for l in chunk["lines"]]
    if sum(":" in l for l in lines) >= 0.5 * len(lines):          # a box of "label: value" lines
        return lines
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"])", chunk["text"]) if len(s) > 15] or [chunk["text"]]


def source_lines(chunk, quote):
    """Boxes of exactly the lines the quote covers."""
    pos, out = 0, []
    start = chunk["text"].find(quote)
    end = start + len(quote)
    for ln in chunk["lines"]:
        a, b = pos, pos + len(ln["text"])
        if start < 0 or (a < end and b > start):
            out.append({"page": ln["page"], "bbox": ln["bbox"]})
        pos = b + 1
    return out


def build_evidence(conn, ctx, question, doc):
    """Everything that needs the database or the embedding model."""
    available = {r["doc_type"] for r in conn.execute("SELECT DISTINCT doc_type FROM documents WHERE status='ready'").fetchall()}
    n = conn.execute("SELECT count(*) AS n FROM documents WHERE status='ready' AND (%s::uuid IS NULL OR id=%s::uuid)", (doc, doc)).fetchone()["n"]
    parts, carry, degraded, topic = [], {}, False, ""
    for part in split_parts(question) if n else []:
        f = facts.answer(conn, part, doc, carry) or facts.invoice_field(conn, part, doc)
        if f:
            parts.append({"question": part, "kind": "facts", "fact": f})
            continue
        refers_back = bool(re.search(r"\b(it|that|this|they|those|them)\b|\bdifferent\b", part, re.I)) and topic
        query = f"{topic} {part}" if refers_back else part
        types = doc_filter(part, available)
        hits, deg = search(conn, ctx, query, doc, types, limit=12)
        degraded |= deg
        hits += follow_references(conn, hits)
        for h in hits:
            ss = sentences(h)
            if not deg:
                v = embed([h["parent"] + ". " + s for s in ss] + [query])
                sims = [float(x) for x in v[:-1] @ v[-1]]
            else:
                want = facts.toks(query) - facts.STOP
                sims = [len(want & facts.toks(s)) / max(len(want), 1) for s in ss]
            # Standard wording repeated across the document is rarely the answer.
            rep = {r["s"]: r["n"] for r in conn.execute("""SELECT s, (SELECT count(*) FROM chunks c WHERE c.document_id=%s AND c.index_version=%s
                AND strpos(c.text, s) > 0) AS n FROM unnest(%s::text[]) AS s""", (h["document_id"], h["index_version"], ss)).fetchall()} if h["kind"] != "row" else {}
            h["sentences"] = [{"text": s, "similarity": round(x, 3), "repeated": rep.get(s, 1) >= 3} for s, x in zip(ss, sims)]
            h["best"] = max(h["similarity"], max(sims)) if not deg else max(sims)
        parts.append({"question": part, "kind": "passages", "query": query, "types": types, "hits": hits})
        topic = topic or part
    return {"ready": n, "parts": parts, "degraded": degraded}


def passage_citation(h, quote, label=None):
    return {"documentId": h["document_id"], "filename": h["filename"], "page": h["page"], "bboxes": source_lines(h, quote),
            "quote": quote, "section": h["section"] or h["heading"], "label": label or h["heading"], "context": h["context"],
            "needsReview": h["needs_review"], "role": None}


def compose_passages(p, degraded):
    """Pick the passage that both matches the question and contains the kind of fact asked for."""
    shape = answer_shape(p["question"] if not p["types"] else "") or (answer_shape(p["query"]) if not p["types"] else None)
    asked = facts.toks(p["question"])
    want = asked - {facts.stem(w) for w in facts.STOP} - GENERIC
    ids = re.findall(CODES, p["question"])
    ranked = []
    for h in p["hits"]:
        for s in h["sentences"]:
            ok = not shape or bool(shape.search(s["text"]))
            base = 0.5 * s["similarity"] + 0.5 * h["best"]
            ranked.append((ok, base + _bonus(want, ids, asked, h, s), h, s, base))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top = ranked[0] if ranked else None
    closest = [passage_citation(h, h["sentences"][max(range(len(h["sentences"])), key=lambda i: h["sentences"][i]["similarity"])]["text"])
               for h in p["hits"][:3]]

    if llm.enabled() and p["hits"]:
        ev = {f"E{i + 1}": h for i, h in enumerate(p["hits"][:6])}         # never the whole document
        out, note = llm.ask(p["query"], {k: f"{h['title']} > {h['section']}\n{h['text']}" for k, h in ev.items()})
        if out and out["supported"]:
            cites = []
            for e in out["evidence"]:
                h = ev[e["id"]]
                m = re.search(r"\s+".join(map(re.escape, e["quote"].split())), h["text"], re.I)
                cites.append(passage_citation(h, m[0] if m else h["text"]))
            return {"status": "answered", "text": out["answer"], "citations": cites, "distinctions": _others(ranked, top, shape), "wording": note}
        if out:
            return {"status": "not_found", "text": NOT_FOUND, "citations": [], "closest": closest, "wording": note}
        wording = f"source_quote ({note})"
    else:
        wording = "source_quote"

    if not top or not _supported(p, top, shape, degraded):
        return {"status": "not_found", "text": NOT_FOUND, "citations": [], "closest": closest, "wording": wording}
    _, _, h, quote, _ = top
    quote = quote["text"]
    where = f"{h['title'] or h['filename']}" + (f", {h['section']}" if h["section"] else "") + f" (page {h['page']})"
    note = " This text is an unverified reading of a scan or handwriting; check the original." if h["needs_review"] else ""
    return {"status": "answered", "text": f"{where} states: “{quote}”{note}", "citations": [passage_citation(h, quote)],
            "distinctions": _others(ranked, top, shape), "wording": wording}


def _bonus(want, ids, asked, h, s):
    """Ranking only. Whether the result counts as an answer is decided by _supported()."""
    words = facts.toks(s["text"])
    b = 0.3 * len(want & words) / len(want) if want else 0.0
    if s["repeated"]:
        b -= 0.2
    if ids and not all(i.lower() in h["text"].lower() for i in ids):
        b -= 0.3
    label = s["text"].split(":")[0] if ":" in s["text"] else ""
    if len(label.split()) >= 2 and facts.toks(label) <= asked:        # "Trade name: ..." for "what is the trade name"
        b += 0.3
    return b


def _supported(p, top, shape, degraded):
    """Similarity alone is not proof. A question that names no measurable fact also needs its own words in the passage."""
    ok, _, h, _, score = top
    ids = re.findall(CODES, p["question"])
    if not ok:
        return False
    want = facts.toks(p["question"]) - {facts.stem(w) for w in facts.STOP} - GENERIC
    have = facts.toks(h["heading"] + " " + h["text"])
    coverage = len(want & have) / len(want) if want else 0.0
    if degraded:
        return coverage >= 0.6
    if shape:
        return score >= (SIM_OK - 0.05 if ids and all(i.lower() in h["text"].lower() for i in ids) else SIM_OK)
    return score >= SIM_STRONG or (score >= SIM_OK and coverage >= 0.6)


GENERIC = {facts.stem(w) for w in "must should can could may need needs required say says state states mention happen happens under if long many much keep get".split()}
OVERRIDE = re.compile(r"overrid\w+|supersed\w+|takes? precedence|prevails?|notwithstanding|in place of|amend(s|ed)\b", re.I)


def _others(ranked, top, shape):
    """Other clauses that give a different value for the same kind of question. Shown, never merged."""
    if not shape or not top or not top[0] or top[2]["kind"] in ("row", "block"):
        return []
    values = lambda text: {re.sub(r"[\s-]+", " ", m.lower()).rstrip("s"): m for m in shape.findall(text) if isinstance(m, str)}
    mine, governs = values(top[3]["text"]), OVERRIDE.search(top[2]["text"])
    out, seen = [], {top[2]["id"]}
    for ok, _, h, s, _ in sorted(ranked, key=lambda r: not r[2].get("referenced")):      # clauses named in the cited text come first
        if not ok or h["id"] in seen or h["kind"] in ("row", "block") or (s["similarity"] < max(0.45, top[3]["similarity"] - 0.3) and not h.get("referenced")):
            continue
        new = {k: v for k, v in values(s["text"]).items() if k not in mine}
        if not new:
            continue
        theirs = OVERRIDE.search(h["text"])
        if not (governs or theirs) and s["similarity"] < top[3]["similarity"] - 0.1:
            continue                            # a different topic, not a disagreement
        seen.add(h["id"])
        why = ("The cited clause says it overrides or takes precedence over the general rule." if governs else
               "This clause says it overrides the general rule for the case it covers, so check which case applies." if theirs else
               "This passage gives a different value. The documents do not say which one governs, so check both.")
        out.append({"text": f"{h['section'] or h['title']} (page {h['page']}) gives {', '.join(sorted(new.values()))}.", "why": why,
                    "resolved": bool(governs or theirs), "citation": passage_citation(h, s["text"])})
        if len(out) == 3:
            break
    return out


def ask(ctx, question, doc=None):
    t0 = time.perf_counter()
    with ctx.tx(snapshot=True) as conn:            # version and evidence come from one database snapshot
        version = conn.execute("SELECT index_version FROM clients WHERE id = %s", (ctx.client_id,)).fetchone()["index_version"]
        key = cache.key(ctx.firm_id, ctx.client_id, doc, question, version)
        entry = cache.get(key)
        hit = entry is not None
        if not hit:
            entry = cache.put(key, build_evidence(conn, ctx, question, doc))
    ev = entry["value"]
    evidence_ms = round((time.perf_counter() - t0) * 1000, 1)

    parts, citations, distinctions = [], [], []

    def ref(c):
        for i, x in enumerate(citations):
            if (x["documentId"], x["page"], x["quote"]) == (c["documentId"], c["page"], c["quote"]):
                return i + 1
        citations.append(c)
        return len(citations)

    for p in ev["parts"]:
        r = p["fact"] if p["kind"] == "facts" else compose_passages(p, ev["degraded"])
        ids = [ref(c) for c in r["citations"]]
        if p["kind"] == "passages" and ids and any(x["citations"] == ids for x in parts):
            continue                                # same clause answers both halves of the question
        for d in r.get("distinctions", []):
            if not any(x["citation"]["quote"] == d["citation"]["quote"] for x in distinctions):
                distinctions.append(d)
        parts.append({"question": p["question"], "status": r["status"], "text": r["text"], "citations": ids,
                      "closest": r.get("closest", []), "wording": r.get("wording", "extracted_fields")})

    st = [p["status"] for p in parts]
    cited = {(c["documentId"], c["page"], c["quote"]) for c in citations}
    distinctions = [d for d in distinctions if (d["citation"]["documentId"], d["citation"]["page"], d["citation"]["quote"]) not in cited]
    if not ev["ready"]:
        status, text = "no_documents", "No documents are ready in this workspace yet. Upload files or wait for processing to finish."
    elif all(s == "not_found" for s in st):
        status = "not_found"
        extra = [p["text"] for p in parts if p["text"] != NOT_FOUND]
        text = " ".join([NOT_FOUND] + extra)
    else:
        status = "conflict" if "conflict" in st or any(not d["resolved"] for d in distinctions) else "answered" if all(s == "answered" for s in st) else "partial"
        text = "\n\n".join((f"{p['question'][:1].upper() + p['question'][1:]}: {p['text']}" if p["text"] == NOT_FOUND else p["text"]) for p in parts)
    return {"status": status, "answer": text, "parts": parts, "citations": citations, "distinctions": distinctions,
            "retrieval": {"cache": "hit" if hit else "miss", "key": key[1][:12], "indexVersion": version,
                          "computedAt": datetime.fromtimestamp(entry["at"], timezone.utc).isoformat(), "evidenceMs": evidence_ms,
                          "totalMs": round((time.perf_counter() - t0) * 1000, 1), "readyDocuments": ev["ready"], "degraded": ev["degraded"]}}
