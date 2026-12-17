"""Splits a document where its meaning splits: numbered clause, table row, or boxed block.

Fixed-size windows were rejected after testing: a 300-word window ended at "...must be received within",
one word before the number that answers the question. Each chunk keeps its line boxes as source anchors."""
import re
from collections import Counter

CLAUSE = re.compile(r"^(\d{1,3}(?:\.\d{1,3})+)\.?\s+(\S.{0,90})$")
SECTION = re.compile(r"^(?:(\d{1,3})\.\s+|((?:section|article|clause|schedule|annexure|appendix)\s+[\w.]+)[:.\s-]*)(\S.{0,90})?$", re.I)
MAX_WORDS = 230


def _shape(t):
    return re.sub(r"\d+", "#", t).strip().lower()


def repeated_lines(pages):
    """Running headers/footers: same shape on most pages. Kept in the transcription, left out of the index."""
    if len(pages) < 2:
        return set()
    c = Counter()
    for p in pages:
        text = [b for b in p["blocks"] if b["type"] == "text"]
        if not text:
            continue
        edge = text[0]["lines"][:3] + text[-1]["lines"][-2:]
        c.update({_shape(ln["text"]) for ln in edge if not CLAUSE.match(ln["text"]) and not SECTION.match(ln["text"])})
    return {s for s, n in c.items() if n >= max(3, 0.6 * len(pages)) or (n == len(pages) and re.search(r"\bpage #", s))}


def _sentence_end(t):
    return bool(re.search(r"[.!?;:]\W*$", t))


def _split_long(lines):
    """Split at sentence ends only, never inside a sentence."""
    out, cur, n = [], [], 0
    for ln in lines:
        cur.append(ln)
        n += len(ln["text"].split())
        if n >= MAX_WORDS and _sentence_end(ln["text"]):
            out.append(cur)
            cur, n = [], 0
    if cur:
        out.append(cur)
    return out


def chunks(pages, title):
    skip = repeated_lines(pages)
    out = []
    section, clause = "", ""          # carries across pages
    buf = []

    def add(kind, lines, heading, sec, method):
        for part in _split_long(lines):
            text = " ".join(l["text"] for l in part)
            if len(text) < 3:
                continue
            out.append({"kind": kind, "page": part[0]["page"], "section": sec, "heading": heading, "text": text,
                        "lines": [{"page": l["page"], "bbox": l["bbox"], "text": l["text"]} for l in part],
                        "needs_review": any(l.get("review") for l in part), "method": method})

    def flush(method):
        nonlocal buf
        if buf:
            heading = " > ".join(x for x in (title, section, clause) if x)
            add("clause" if clause else "paragraph", buf, heading, clause or section, method)
        buf = []

    prev_method = "digital"
    for p in pages:
        for bi, b in enumerate(p["blocks"]):
            if b["type"] == "table":
                flush(prev_method)
                heads = [h["text"] if h else "" for h in b["header"]]
                for r in b["rows"]:
                    cells = [(heads[i], c) for i, c in enumerate(r) if c]
                    if not cells:
                        continue
                    boxes = [c["bbox"] for _, c in cells]
                    box = [min(x[0] for x in boxes), min(x[1] for x in boxes), max(x[2] for x in boxes), max(x[3] for x in boxes)]
                    text = "; ".join(f"{h}: {c['text']}" if h else c["text"] for h, c in cells)
                    add("row", [{"page": p["page"], "bbox": box, "text": text, "review": any(c.get("review") for _, c in cells)}],
                        " > ".join(x for x in (title, section, "table row") if x), section, p["method"])
                continue
            lines = [{**ln, "page": p["page"]} for ln in b["lines"] if _shape(ln["text"]) not in skip]
            if not lines:
                continue
            head = lines[0]["text"]
            # A boxed block with its own capitalised heading stands alone
            numbered = any(CLAUSE.match(l["text"]) or SECTION.match(l["text"]) for l in lines)
            if head.isupper() and len(head) < 60 and len(lines) > 1 and not numbered:
                flush(prev_method)
                add("block", lines, f"{title} > {head.title()}", head.title(), p["method"])
                prev_method = p["method"]
                continue
            for ln in lines:
                t = ln["text"]
                if (m := CLAUSE.match(t)) and not _sentence_end(m[2]) and not re.search(r"\d{2,}\.\d{2}$", t):
                    flush(prev_method)
                    clause = t
                    buf = []
                elif (m := SECTION.match(t)) and m[3] and not _sentence_end(t) and not re.match(r"^[a-z]", m[3]):
                    flush(prev_method)
                    section, clause = t, ""
                else:
                    if buf and not clause and buf[-1]["page"] == p["page"] and ln is lines[0]:
                        flush(prev_method)          # visual gap = new paragraph when there are no clause numbers
                    buf.append(ln)
                    prev_method = p["method"]
            if not clause and not section:
                flush(prev_method)
    flush(prev_method)
    for i, c in enumerate(out):
        c["ordinal"] = i
    return out
