# Practice Desk

Document intelligence for accounting practices. Firms upload client paperwork, Practice Desk reads it in the background, and accountants ask questions whose answers link to the exact line that supports them. Built for the UBI SDE take-home.

- **Live demo:** [_add URL after deployment_](https://practicedesk-pallav.eastasia.cloudapp.azure.com). Test logins are in the private submission form.
- **Design:** [HLD](HLD/architecture.md) · [LLD](LLD/api-contracts.md) · [Evaluation](EVALUATION.md)

## What works

| Area | Behaviour |
|---|---|
| Tenancy | Self-serve signup creates a new firm. Roles: owner, admin, accountant, client user. Single-use invite links. Every request checks firm and client access on the server, and PostgreSQL row-level security checks it again. |
| Extraction | PDF, PNG, JPEG. Text layer where it exists, OCR only where it does not, both on mixed pages. Tables, reading order, invoice fields, totals check. Every value links to document, page and box. |
| Uncertain text | Handwriting, low-confidence text and non-numbers in number columns are flagged and never returned as a confirmed value. |
| Background work | Postgres queue with leases, bounded retries, per-page resume, per-firm limits. Duplicate bytes never create a second record. |
| Search | Clause-level chunks, keyword + vector search, quoted source sentence, "Not found in the indexed documents" when unsupported, differing clauses shown side by side. |
| Reuse | Repeat questions reuse evidence. The key includes the workspace index version, so a newly ready document retires old entries. |

## Run locally

Needs Docker with Compose v2 and about 3 GB of free RAM.

```bash
cp .env.example .env        # replace every CHANGE value
docker compose up -d --build
docker compose exec -e DEMO_PASSWORD=<value from .env> api python /srv/eval/seed_demo.py
```

Open http://localhost:8000. In PowerShell use `Copy-Item .env.example .env`; the other commands are the same.

Demo users created by the seed script (all use `DEMO_PASSWORD`):

| Email | Role | Use it to check |
|---|---|---|
| owner@harbourfinch.example.com | Owner, firm 1 | Juniper, Meridian, Cedar and recovery workspaces |
| juniper.accountant@harbourfinch.example.com | Accountant, Juniper only | Meridian links are denied |
| unassigned@harbourfinch.example.com | Accountant, no clients | All client links are denied |
| client@junipertransit.example.com | Client user, Juniper | Upload and ask only, own workspace |
| owner@northlight.example.com | Owner, firm 2 | Firm 1 links are denied |

### Without Docker

Python 3.13, Node 22 and PostgreSQL 16 with pgvector.

```bash
cd backend && pip install -r requirements-dev.txt
export ADMIN_DATABASE_URL=postgresql://postgres:dev@localhost/practicedesk API_DB_PASSWORD=dev WORKER_DB_PASSWORD=dev
python -m app.migrate
(cd ../frontend && npm ci && npm run build)
uvicorn app.main:app --port 8000          # terminal 1
python -m app.worker --lanes light        # terminal 2
python -m app.worker --lanes ocr          # terminal 3
```

## Test

```bash
cd backend && python -m pytest -q                         # 56 tests; needs a PostgreSQL database named pd_test
python eval/run_eval.py --base http://localhost:8000      # 52 end-to-end checks; needs DEMO_MODE=true
```

Set `TEST_ADMIN_DATABASE_URL` if the database is not `postgresql://postgres:dev@localhost:5432/pd_test`. CI runs the tests, builds the container and runs the evaluation against it.

## Deploy

One Ubuntu VM with 2 vCPU and 4 GB RAM, a domain pointing at it, ports 80 and 443 open:

```bash
bash deploy/setup-vm.sh desk.example.com
```

The script installs Docker, generates secrets into `.env`, starts everything behind Caddy (automatic HTTPS) and loads the demo data.

## Limits

20 MB and 100 pages per file, 40 megapixels per image, 20 files per upload. Each client workspace holds up to **50 PDFs** (the required capacity) plus a **separate quota of 50 images**. Password-protected, damaged, empty and unsupported files are rejected with a reason. All limits are environment variables in `backend/app/config.py`.

## Tools and APIs used

pdfplumber and pypdfium2 (PDF text and rendering), RapidOCR with bundled PP-OCR models (OCR), OpenCV (pen-ink detection), all-MiniLM-L6-v2 int8 ONNX (embeddings, stored in `backend/models`, Apache-2.0), PostgreSQL 16 + pgvector, FastAPI, React, Vite, Caddy. Everything runs on CPU with no paid service.

**External model (optional, off by default).** If `GEMINI_API_KEY` or `GROQ_API_KEY` is set, the top six passages for a question are sent to that provider to word the answer. The server rejects output whose quotes, evidence IDs or figures are not in those passages and falls back to quoting the source. Free tiers may use submitted text, so use synthetic files. This path is tested with a stubbed provider, not a live key.

AI coding assistance (Claude) was used to design, write and test this project.

## Known limitations

- Handwriting detection relies on ink colour. Black handwriting is flagged only when OCR confidence is low or it breaks a number column.
- Without a model key, answers quote the source sentence instead of paraphrasing, and each question is answered on its own without using earlier chat turns.
- OCR and embeddings are English. Sums across many documents ("total purchases in November") are not supported.
- Invites are copyable links; no email is sent, so email ownership is not verified.
- Files and database share one VM. Losing its disk loses the data unless backups are added.

`fixtures/01` to `04` are the supplied synthetic files. `fixtures/05_Unseen_Layouts` was generated by `eval/make_unseen.py`.
