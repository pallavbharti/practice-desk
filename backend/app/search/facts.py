"""Answers 'who supplied / who manufactured / which GSTIN' from extracted party roles, so a seller, manufacturer,
bill-to party and GST registrant are never interchangeable. Links between documents need an exact legal or trade name."""
import re
import numpy as np
from ..extraction.fields import norm_name
from .embed import embed
from .hsn import CHAPTERS

ROLES = [("manufacturer", r"\b(manufactur\w*|maker|made by|who made|produced)\b"),
         ("bill_to", r"\b(bill(ed)?[- ]?to|buyer|billed party)\b"),
         ("ship_to", r"\b(ship(ped)?[- ]?to|consignee)\b"),
         ("gst_registrant", r"\b(registrant|registered (person|entity|name))\b"),
         ("seller", r"\b(suppl(y|ied|ier|iers|ies)|vendors?|sellers?|sold|bought from|purchased? from)\b")]
ROLE_LABEL = {"seller": "supplier", "manufacturer": "manufacturer", "bill_to": "bill-to party", "ship_to": "ship-to party",
              "gst_registrant": "GST registrant", "counterparty": "register counterparty"}
STOP = set("""a an the our my your their his its we us i you it they them this that these those who what which whose whom when where how why is are was were be been
do does did has have had of for to from in on at by with and or as any all each listed list belongs belong show shown name names named tell me please give find number no
gst gstin gstins id invoice invoices bill bills bought purchase purchased purchases document documents file files stock material materials goods item items supplies product products
same different separately respectively there also company firm used actual s party parties really""".split())


def role_of(part):
    return next((r for r, pat in ROLES if re.search(pat, part, re.I)), None)


def wants_gstin(part):
    return bool(re.search(r"\bgst(in|ins)?\b( number| no)?", part, re.I))


def stem(w):
    for suf in ("ies", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3 and not w.endswith("ss"):
            return w[:-len(suf)] + ("y" if suf == "ies" else "")
    return w


def toks(s):
    return {stem(w) for w in re.findall(r"[a-z0-9]+", s.lower())}


def item_groups(part, parties=()):
    t = part
    for first in {p["name"].split()[0] for p in parties if p["name"].split()}:      # party names are not goods
        if len(first) >= 5:
            t = re.sub(rf"\b{re.escape(first)}\b", " ", t, flags=re.I)
    for _, pat in ROLES:
        t = re.sub(pat, " ", t, flags=re.I)
    out = []
    for g in re.split(r",|\band\b|/|&|\bor\b", t):
        words = [w for w in re.findall(r"[A-Za-z0-9][\w\-]*", g) if w.lower() not in STOP]
        if words:
            out.append(" ".join(words))
    return out


def doc_no(d):
    f = d["extraction"]["invoice"]["invoice_number"] or {}
    return f.get("value") or ((f.get("candidates") or [{}])[0].get("value")) or d["filename"]


def load(conn, doc):
    docs = conn.execute("""SELECT id, filename, doc_type, extraction FROM documents
        WHERE status='ready' AND doc_type IN ('invoice','credit_note') AND (%s::uuid IS NULL OR id = %s::uuid)
        ORDER BY (doc_type='invoice') DESC, created_at""", (doc, doc)).fetchall()
    parties = conn.execute("""SELECT p.*, d.filename, d.doc_type FROM parties p JOIN documents d ON d.id = p.document_id
        WHERE d.status='ready' AND p.index_version = d.active_version AND (%s::uuid IS NULL OR d.id = %s::uuid)""", (doc, doc)).fetchall()
    return docs, parties


def _matches(docs, group):
    """Invoices whose goods match the words. HSN category beats a loose word match."""
    want = [stem(w) for w in re.findall(r"[a-z0-9]+", group.lower())]
    head = want[-1]
    strong, weak = [], []
    for d in docs:
        rows = d["extraction"]["invoice"]["line_items"]
        cat, text, best = 0, 0, None
        for r in rows:
            desc = (r["description"] or {}).get("raw") or ""
            hsn = ((r.get("hsn") or {}).get("raw") or "")[:2]
            in_desc = all(w in toks(desc.replace("-", " ")) for w in want)
            in_cat = head in toks(CHAPTERS.get(hsn, ""))
            others = all(w in toks(desc.replace("-", " ") + " " + CHAPTERS.get(hsn, "")) for w in want)
            if in_cat and others:
                cat += 1
            if in_desc or (in_cat and others):
                text += 1
                if best is None or (in_desc and not best[1]):
                    best = (r, in_desc)
        if cat:
            strong.append((cat / len(rows), d, best[0]))
        elif text:
            weak.append((text / len(rows), d, best[0]))
    if strong:
        return [(d, r, "goods category and description") for _, d, r in sorted(strong, key=lambda x: -x[0])]
    if weak:
        return [(d, r, "description") for _, d, r in sorted(weak, key=lambda x: -x[0])]
    # different word for the same goods, e.g. 'lumber' for 'pine board'
    cand = [(d, r) for d in docs for r in d["extraction"]["invoice"]["line_items"] if r["description"] and r["description"]["raw"]]
    uniq = {}
    for d, r in cand:
        uniq.setdefault((str(d["id"]), re.sub(r"\W*\blot\b.*$", "", r["description"]["raw"])), (d, r))
    if uniq:
        keys = list(uniq)[:300]
        try:
            v = embed([k[1] for k in keys]) @ embed([group])[0]
        except Exception:                     # no embedding model: only literal matches
            return []
        i = int(np.argmax(v))
        if v[i] >= 0.55:
            return [(*uniq[keys[i]], "similar meaning")]
    return []


def cite(field_source, doc, label, review=False, role=None):
    return {"documentId": str(field_source["documentId"]), "filename": doc["filename"], "page": field_source["page"],
            "bboxes": [{"page": field_source["page"], "bbox": field_source["bbox"]}], "quote": field_source["text"], "label": label,
            "section": label, "needsReview": bool(review), "role": role}


def _name_mentioned(part, parties):
    t = " " + norm_name(part) + " "
    found = {}
    for p in parties:
        for k in (p["name_key"], p["alias_key"]):
            if k and len(k) > 3 and f" {k} " in t:
                found.setdefault(p["name_key"], p)
    return list(found.values())


def gstin_for(name_key, name, parties):
    """All GSTINs printed next to this exact legal (or trade) name."""
    hits = {}
    for p in parties:
        if p["gstin"] and (p["name_key"] == name_key or (p["alias_key"] and p["alias_key"] == name_key)):
            hits.setdefault(p["gstin"], p)
    return list(hits.values())


def answer(conn, part, doc, carry):
    """-> dict with status/text/citations or None when the part is not a party question. `carry` holds the goods from the previous part."""
    role, gst = role_of(part), wants_gstin(part)
    if not role and not gst:
        return None
    if not re.search(r"\b(who|whom|whose|which|what|name|list|gst\w*)\b|^(is|was|are|were)\b", part, re.I) or re.search(r"\bsupply it\b", part, re.I):
        return None
    docs, parties = load(conn, doc)
    named = _name_mentioned(part, parties)
    if gst and named:
        return _gstin_answer([(n["name_key"], n["name"], None, None) for n in named], parties)
    if gst and not role and carry.get("targets") and re.search(r"\b(their|his|her|its|them|they)\b", part, re.I):
        return _gstin_answer(carry["targets"], parties)
    if not role:
        return None
    groups = item_groups(part, parties)
    if groups:
        carry["groups"] = groups
    elif carry.get("groups"):
        groups = carry["groups"]
    lines, cites, missing, targets = [], [], [], []
    if groups:
        for g in groups:
            m = _matches(docs, g)
            if not m:
                missing.append(f"No indexed invoice lists {g.lower()}.")
                continue
            seen = set()
            for d, row, how in m:
                p = next((x for x in parties if x["document_id"] == d["id"] and x["role"] == role), None)
                no = doc_no(d)
                if not p:
                    if role not in seen:
                        missing.append(f"Invoice {no} lists {g.lower()} but does not name a {ROLE_LABEL[role]}.")
                        seen.add(role)
                    continue
                if p["name_key"] in seen:
                    continue
                seen.add(p["name_key"])
                targets.append((p["name_key"], p["name"], p, d))
                if not gst:
                    lines.append(f"{g[:1].upper() + g[1:]}: {p['name']} is the {ROLE_LABEL[role]} on {no}.")
                    cites.append(cite(p["name_source"], d, f"{ROLE_LABEL[role].capitalize()} on {no}", p["needs_review"], role))
                    cites.append(cite(row["source"], d, f"Matching line item on {no}", any((row[k] or {}).get("needs_review") for k in ("description", "amount"))))
    else:
        for p in parties:
            if p["role"] == role and p["name_key"] not in {t[0] for t in targets}:
                d = p
                targets.append((p["name_key"], p["name"], p, d))
                if not gst:
                    lines.append(f"{p['name']} is the {ROLE_LABEL[role]} on {p['filename']}.")
                    cites.append(cite(p["name_source"], d, ROLE_LABEL[role].capitalize(), p["needs_review"], role))
        if not targets:
            missing.append(f"No indexed document names a {ROLE_LABEL[role]}.")
    carry["targets"] = [(k, n, p, role) for k, n, p, _ in targets]
    if gst and targets:
        r = _gstin_answer([(k, n, p, role) for k, n, p, _ in targets], parties)
        r["text"] = "\n".join([r["text"]] + missing)
        return r
    status = "answered" if lines and not missing else "partial" if lines else "not_found"
    return {"status": status, "text": "\n".join(lines + missing), "citations": cites}


def _gstin_answer(targets, parties):
    lines, cites, found, conflict = [], [], 0, False
    for key, name, p, role in targets:
        own = [p] if p is not None and p["gstin"] else []       # same box on the same document
        hits = own or gstin_for(key, name, parties)
        who = f"{name}" + (f" ({ROLE_LABEL[role]})" if role else "")
        if not hits:
            lines.append(f"{who}: no GSTIN for this name was found in the indexed documents.")
            if p is not None:
                cites.append(cite(p["name_source"], p, f"Named as {ROLE_LABEL[p['role']]}", p["needs_review"], p["role"]))
            continue
        found += 1
        if len(hits) > 1:
            conflict = True
            lines.append(f"{who}: the documents show {len(hits)} different GSTINs: " + ", ".join(h["gstin"] for h in hits[:8]) + ".")
        else:
            h = hits[0]
            src = f"listed as {ROLE_LABEL[h['role']]} on {h['filename']}"
            lines.append(f"{who}: GSTIN {h['gstin']}, {src}.")
        for h in hits[:8]:
            cites.append(cite(h["gstin_source"], h, f"GSTIN of {h['name']} ({ROLE_LABEL[h['role']]})", h["needs_review"], h["role"]))
            if p is not None and h["document_id"] != p["document_id"]:     # the name is the link, so show both ends
                cites.append(cite(p["name_source"], p, f"Named as {ROLE_LABEL[p['role']]}", p["needs_review"], p["role"]))
                cites.append(cite(h["name_source"], h, "Same legal name on the registration", h["needs_review"], h["role"]))
    status = "conflict" if conflict else "answered" if found == len(targets) else "partial" if found else "not_found"
    return {"status": status, "text": "\n".join(lines), "citations": cites}


FIELD_Q = [("total", r"\b(total|amount due|invoice amount|payable|how much)\b"), ("date", r"\b(date|dated|issued|when)\b"),
           ("invoice_number", r"\b(invoice|bill|document) (number|no)\b"), ("currency", r"\bcurrency\b")]


def invoice_field(conn, part, doc):
    """'What is the total on NST-441?' answered from extracted fields; needs the invoice to be identifiable."""
    docs, _ = load(conn, doc)
    if re.search(r"credit note", part, re.I) and re.search(r"\b(relate|refer|against|original invoice|which invoice|what invoice)", part, re.I):
        notes = [d for d in docs if d["doc_type"] == "credit_note" and (d["extraction"]["invoice"].get("original_invoice") or {}).get("source")]
        if notes:
            return {"status": "answered", "text": "\n".join(f"{doc_no(d)} refers to original invoice {d['extraction']['invoice']['original_invoice']['raw'].split(': ')[-1]}." for d in notes),
                    "citations": [cite(d["extraction"]["invoice"]["original_invoice"]["source"], d, f"Original invoice on {doc_no(d)}",
                                       d["extraction"]["invoice"]["original_invoice"]["needs_review"]) for d in notes]}
    want = next((f for f, pat in FIELD_Q if re.search(pat, part, re.I)), None)
    if not want:
        return None
    low = part.lower()
    hit = []
    for d in docs:
        inv = d["extraction"]["invoice"]
        no = doc_no(d)
        vend = norm_name((inv["vendor"] or {}).get("value") or "")
        if no and re.search(rf"(?<![\w-]){re.escape(no.lower())}(?![\w-])", low):
            hit = [d]
            break
        if vend and f" {vend} " in f" {norm_name(part)} ":
            hit.append(d)
    if not hit and doc and len(docs) == 1 and re.search(r"\b(invoice|bill|credit note|total|amount due)\b", low):
        hit = docs
    if not hit:
        return None
    lines, cites, ok = [], [], 0
    for d in hit:
        inv = d["extraction"]["invoice"]
        f, no = inv[want], doc_no(d)
        label = want.replace("_", " ")
        if not f or not f["source"]:
            lines.append(f"{no}: the {label} was not found on the document.")
            continue
        ok += 1
        cur = (inv["currency"] or {}).get("value") or ""
        shown = f["raw"] if f["needs_review"] else (f"{cur} {float(f['value']):,.2f}".strip() if want == "total" else f["value"])
        lines.append(f"{no}: {label} {shown}" + (" (unverified reading)." if f["needs_review"] else "."))
        cites.append(cite(f["source"], d, f"{label.capitalize()} on {no}", f["needs_review"]))
        if want == "total" and inv["check"]["status"] == "mismatch":
            lines.append(f"Note: the rows, tax and charges on {no} add up to {float(inv['check']['calculated_total']):,.2f}, which does not match the printed total.")
    return {"status": "answered" if ok == len(hit) else "partial" if ok else "not_found", "text": "\n".join(lines), "citations": cites}
