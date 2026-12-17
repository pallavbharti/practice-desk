# High-level design

See [architecture-diagram.md](architecture-diagram.md) for the picture and [scaling-and-cost.md](scaling-and-cost.md) for capacity.

## Parts

| Part | Job | Why this choice |
|---|---|---|
| React + Vite | Upload, status, inspection, chat, team | Static files served by the API; no second deployment |
| FastAPI | Auth, access checks, upload, search, evidence | Same language as extraction and embeddings, so one codebase, one image, one test suite |
| PostgreSQL 16 | Data, job queue, keyword index, vectors | A document and its job commit together; tenant filters and search run in one query |
| Light worker | Text-layer extraction, tables, chunking, embeddings | Fast work never waits behind scans |
| OCR worker | Scanned pages and image regions | The slow, CPU-heavy step scales on its own |
| File volume | Originals | Prototype only; object storage in production |

## Boundaries

- **Firm** is the tenant. **Client workspace** is the unit for documents, search, chat, cache and citations.
- The firm is looked up from the client ID in the database. A firm or client ID sent by the browser is never trusted.
- Two independent checks: application code resolves access on every request, and row-level security repeats the rule inside PostgreSQL. Details in [access-control.md](../LLD/access-control.md).
- Switching client in the UI discards all client state. Chats belong to one user in one client.

## Extraction: one pipeline, three paths

| Page | Path | Reason |
|---|---|---|
| Clean text | pdfplumber reads positioned text | Exact, and about 25 ms per page |
| Dense table | Same text, columns assigned from the header cells' positions | pdfplumber's default table settings merged all 12 register columns into one |
| Scan, photo, handwriting | Render at 200 DPI, fix orientation, RapidOCR, same layout code | 4 to 9 s per page, so only pages that need it |

After text and boxes exist, all three share the same reading-order, table, field and citation code.

## Search

Question → party facts (seller, manufacturer, bill-to, registrant) and hybrid passage search → exact source sentence → verification → answer. Fixed-size chunks were rejected after a 300-word window cut the Cedar deadline sentence immediately before "14 calendar days".

## When a dependency is slow or down

| Dependency | Effect |
|---|---|
| OCR | Only the OCR lane backs up. Digital files, search and chat continue. Failed pages retry twice more, then the document shows Failed with its stage. |
| Language model | 12 s timeout, next provider, then the quoted source sentence. Uploads never depend on it. |
| Embedding model | Search continues on keywords and the answer says so. Indexing retries and then fails visibly. |
| Worker crash | Lease expires, another worker resumes after the last saved page. |
| PostgreSQL | The app is unavailable. This is the single point of failure of the prototype; production uses a managed instance with a standby. |

## Decision log

| Decision | Instead of | Cost accepted |
|---|---|---|
| Postgres queue | Redis/BullMQ | Lower peak throughput; more than enough for the rates in the capacity plan |
| Exact vector scan inside one workspace | HNSW index | Linear in workspace size; with 50 PDFs it is small, and no result is lost to filtering |
| Quote first, model optional | Model writes every answer | Less fluent, but always verifiable and free |
| One process family | Microservices | Split later along the worker lanes, which already exist |
