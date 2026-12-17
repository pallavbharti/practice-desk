"""Hybrid retrieval. All filters (firm, client, Ready, active index version, document) are inside the SQL;
row-level security applies the same firm/client limits a second time."""
import re
import psycopg
from .embed import embed, to_pg

# BM25 over Postgres tsvectors: unlike ts_rank it knows which words are rare in this workspace.
SCOPE = """scope AS (
  SELECT c.id, c.document_id, c.tsv, c.embedding FROM chunks c JOIN documents d ON d.id = c.document_id
  WHERE d.firm_id = %(firm)s AND d.client_id = %(client)s AND d.status = 'ready' AND c.index_version = d.active_version
    AND (%(doc)s::uuid IS NULL OR d.id = %(doc)s::uuid) AND (%(types)s::text[] IS NULL OR d.doc_type = ANY(%(types)s::text[])))"""
BM25 = f"""WITH {SCOPE},
 q AS (SELECT unnest(tsvector_to_array(to_tsvector('english', %(q)s))) AS term),
 n AS (SELECT count(*)::float8 AS n, avg(length(tsv))::float8 AS avglen FROM scope),
 hits AS (SELECT s.id, length(s.tsv) AS len, u.lexeme AS term, array_length(u.positions, 1) AS tf
          FROM scope s CROSS JOIN LATERAL unnest(s.tsv) u WHERE u.lexeme IN (SELECT term FROM q)),
 df AS (SELECT term, count(*)::float8 AS df FROM hits GROUP BY term)
SELECT h.id, sum(ln(1 + (n.n - df.df + 0.5) / (df.df + 0.5)) * h.tf * 2.2 / (h.tf + 1.2 * (0.25 + 0.75 * h.len / nullif(n.avglen, 0)))) AS score
FROM hits h JOIN df USING (term) CROSS JOIN n GROUP BY h.id ORDER BY score DESC LIMIT 30"""
VECTOR = f"""WITH {SCOPE} SELECT id, 1 - (embedding <=> %(v)s::vector) AS score FROM scope WHERE embedding IS NOT NULL
ORDER BY embedding <=> %(v)s::vector LIMIT 30"""
LOAD = """SELECT c.id, c.document_id, c.kind, c.page, c.section, c.heading, c.text, c.lines, c.needs_review, c.method, c.ordinal,
  c.index_version, d.filename, d.title, d.doc_type FROM chunks c JOIN documents d ON d.id = c.document_id WHERE c.id = ANY(%s)"""


def search(conn, ctx, query, doc=None, types=None, limit=6):
    p = {"firm": ctx.firm_id, "client": ctx.client_id, "doc": doc, "types": types, "q": query}
    bm = conn.execute(BM25, p).fetchall()
    degraded = False
    try:
        vec = conn.execute(VECTOR, {**p, "v": to_pg(embed([query])[0])}).fetchall()
    except psycopg.Error:
        raise
    except Exception:                          # embedding model unavailable: keyword search still works, and says so
        vec, degraded = [], True
    rank = {}
    for rows in (bm, vec):                     # reciprocal rank fusion: no score calibration between the two
        for i, r in enumerate(rows):
            rank[r["id"]] = rank.get(r["id"], 0) + 1 / (60 + i + 1)
    cos = {r["id"]: float(r["score"]) for r in vec}
    kw = {r["id"]: float(r["score"]) for r in bm}
    ids = sorted(rank, key=lambda i: -rank[i])[:24]
    rows = {r["id"]: r for r in conn.execute(LOAD, (ids,)).fetchall()} if ids else {}
    out, per = [], {}
    for i in ids:
        r = rows[i]
        parent = r["heading"].rsplit(" > ", 1)[0] if r["kind"] == "clause" else r["heading"]
        k = (r["document_id"], parent)
        if per.get(k, 0) >= 2:                 # repeated boilerplate must not crowd out other sections
            continue
        per[k] = per.get(k, 0) + 1
        out.append({**r, "id": str(r["id"]), "document_id": str(r["document_id"]), "parent": parent,
                    "score": round(rank[i], 5), "similarity": round(cos.get(i, 0.0), 3), "keyword": round(kw.get(i, 0.0), 2)})
        if len(out) == limit:
            break
    for h in out:                              # parent context: the neighbouring clauses of the same section
        ctx_rows = conn.execute("""SELECT text FROM chunks WHERE document_id=%s AND index_version=%s AND ordinal BETWEEN %s AND %s
            AND kind <> 'row' AND page BETWEEN %s AND %s ORDER BY ordinal""",
                                (h["document_id"], h["index_version"], h["ordinal"] - 1, h["ordinal"] + 1, h["page"] - 1, h["page"] + 1)).fetchall()
        h["context"] = "\n\n".join(r["text"] for r in ctx_rows)[:1800]
    return out, degraded


def follow_references(conn, hits):
    """A clause that says 'overrides ... Section 01' is incomplete without that section, so load it as well."""
    out, have = [], {h["id"] for h in hits}
    for h in hits[:3]:
        if h["kind"] not in ("clause", "paragraph"):
            continue
        for num in dict.fromkeys(re.findall(r"\b(?:section|clause|article|para(?:graph)?)\s+(\d{1,3}(?:\.\d{1,3})*)", h["text"], re.I)):
            n = ".".join(str(int(x)) for x in num.split("."))
            pat = rf" > 0*{n.replace('.', chr(92) + '.0*')}[. ]"
            for r in conn.execute("""SELECT id FROM chunks WHERE document_id=%s AND index_version=%s AND kind IN ('clause','paragraph')
                    AND heading ~ %s ORDER BY ordinal LIMIT 6""", (h["document_id"], h["index_version"], pat)).fetchall():
                if str(r["id"]) not in have:
                    have.add(str(r["id"]))
                    out.append(r["id"])
    rows = conn.execute(LOAD, (out,)).fetchall() if out else []
    return [{**r, "id": str(r["id"]), "document_id": str(r["document_id"]), "parent": r["heading"].rsplit(" > ", 1)[0], "score": 0.0,
             "similarity": 0.0, "keyword": 0.0, "referenced": True, "context": r["text"][:1800]} for r in rows]
