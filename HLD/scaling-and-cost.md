# Scale, signals and cost

These are planning assumptions, not measured production traffic. Speeds marked *measured* come from this code on 2 vCPU.

## Assumptions

| Input | Normal weekday | Filing week (3x) |
|---|---|---|
| Firms / accountants | 1,500 / 5,000 | same |
| Active accountants (30%) | 1,500 | 4,500 |
| Documents (20 per active user) | 30,000 | 90,000 |
| Pages (2.5 per document) | 75,000 | 225,000 |
| Pages needing OCR (40%) | 30,000 | 90,000 |
| Questions (40 per active user) | 60,000 | 180,000 |
| Peak | 60% of the day's work in 4 hours | same |

## Capacity plan

| Unit | Measured speed | Peak load | Needed at 70% use | Filing week |
|---|---|---|---|---|
| OCR worker (2 vCPU, 1.5 GB) | 4–9 s per page, planned at 5 s | 1.25 pages/s | 9 | 27 |
| Light worker (2 vCPU, 1 GB) | 15 ms per passage, about 40 passages per document | 1.25 documents/s | 2 | 4 |
| API replica (2 vCPU, 1 GB) | about 3 uncached questions/s; median 0.5 s alone, 2.7 s with 8 in parallel | 2.5 questions/s | 2 | 6 |
| PostgreSQL | not load-tested | | 4 vCPU / 16 GB to start, plus a standby | 8 vCPU |

Arithmetic: 30,000 OCR pages x 60% / 14,400 s = 1.25 pages/s; x 5 s = 6.25 busy workers; / 0.7 = 9. Cache hits (about 1 ms) reduce the API figure, but the plan ignores them.

## Scale separately

1. **OCR workers** on queue age. Stateless, interruptible and safe on spot machines because pages are saved one by one.
2. **Light workers** on queue age.
3. **API replicas** on CPU and question latency. Move the evidence cache and rate limits to Redis first; today they live in one API process.
4. **PostgreSQL** last: read replica for search, then partition `chunks` by firm hash.

## Keeping one firm from taking everything

- One OCR job per firm at a time (`OCR_PER_FIRM`), two light jobs. Firms are served least-recently-served first.
- Example: a firm uploads 200 scans. It holds one OCR slot; another firm's single scan takes the next free worker.
- Upload quotas and a limit of 60 questions per user per minute bound the rest.
- At larger scale the limit should grow when slots are idle. A fixed limit of 1 wastes capacity if only one firm is busy.

## Signals

`GET /api/ops/metrics` (with the `X-Ops-Token` header) returns counts only, never tenant content.

| Signal | Alert when | Meaning |
|---|---|---|
| `oldest_queued_seconds`, light / ocr | > 60 s / > 600 s for 5 min | Backlog growing; add workers in that lane |
| `queued` with `firms_waiting` | Many jobs, few firms | One busy firm, not a system problem |
| `failed` rate | > 2% in an hour | Bad release or dependency |
| Question p95 | > 3 s for 10 min | Add API replicas or inspect the search query |
| Cache hit share | Sudden drop | Version churn or a key change |

Not built: alert delivery, dashboards and tracing.

## Shared limits

| Resource | Bound |
|---|---|
| OCR memory | One page at a time, 40-megapixel cap, container limit 1.5 GB (measured peak about 800 MB) |
| Database connections | 10 per process; use PgBouncer in transaction mode beyond a few replicas. Transaction-local tenant context is compatible with it. |
| Language model quota | Six passages per call, 12 s timeout, fallback. Free quotas do not cover production volume. |

## Storage, indexing and cost

| Item | Estimate | Trade-off |
|---|---|---|
| Originals | 30,000 x 0.4 MB = 12 GB/day, about 3 TB per 250-day year | Object storage with lifecycle rules; keep paths tenant-scoped |
| Passages | 1.2 M/day at about 3 KB = 0.9 TB/year | Largest database cost |
| Vectors | 1.5 KB of those 3 KB | `halfvec` halves it; skipping vectors for plain table rows saves more, because facts and keywords already cover them |

- **Prototype:** one Azure `B2als_v2` (2 vCPU, 4 GB), listed at $0.0246/hour in Central India on 17 December 2026, about $18/month plus disk and IP.
- **Production:** OCR is the main compute cost. Reading the text layer first avoids it for an assumed 60% of pages.
- **Next saving:** store sentence embeddings at index time. Most of each question's time goes into embedding candidate sentences.
