# Job lifecycle

```mermaid
stateDiagram-v2
  [*] --> Queued: upload accepted
  Queued --> Processing: claimed, attempt + 1
  Processing --> Queued: stage done, next stage
  Processing --> Queued: temporary error, attempts left
  Processing --> Processing: lease expired, reclaimed
  Processing --> Ready: index published
  Processing --> Failed: permanent error or 3 attempts used
  Failed --> Queued: manual retry from failed stage
```

Stages: `extraction` (light lane) → `ocr` (OCR lane, only if a page needs it) → `indexing` (light lane). A failed document keeps its stage, so the UI can say whether extraction or indexing failed.

## Claim

A short advisory lock per lane, then `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1`, then a new `lease_token` and a 120 s lease. Eligible: queued and due, or running with an expired lease. Firms already at their lane limit are skipped; the least recently served firm goes first.

## Stale workers

The lease is renewed every 30 s. Every write first locks the job row and checks its own token. If the lease was lost, the worker's transaction aborts and its result is dropped. A worker with no progress for 300 s exits so that the lease can expire.

## Retries

| Case | Behaviour |
|---|---|
| Temporary error | 3 attempts per stage, waiting 10 s then 40 s |
| Damaged, encrypted or oversized file | Fails at once; retry is refused because the file itself must change |
| Worker killed | Lease expires; the lost attempt counts, so a file that crashes workers stops after 3 |
| Manual retry | 3 new attempts from the failed stage; finished pages are reused |

## Duplicates and idempotency

- SHA-256 of the bytes, unique per client. Uploads lock the client row, so simultaneous copies resolve to one document. A failed document with the same bytes is returned, not recreated.
- The same file in another client is a separate document, and nothing reveals that it exists elsewhere.
- Pages are upserted. Indexing first deletes rows of its own unpublished version, and a unique key blocks repeats.

## Publishing

Passages are written under `active_version + 1`, which no query can see. One transaction then sets the new active version and `ready`, removes old rows and raises the client's `index_version`. Readers see the old index or the complete new one.

## Files and restarts

Order: temporary file → fsync → move to its final path → transaction. A failed transaction deletes the file. A crash in between leaves an orphan, which an hourly-aged sweep removes when no job references it.

| After a restart | |
|---|---|
| Kept | Files, jobs, finished pages, published index, chats, sessions |
| Redone | The page in progress |
| Lost | Evidence cache and rate-limit counters |

## Failure simulation

With `DEMO_MODE=true`, an admin can choose "fails once while reading" or "fails once while indexing" for the next upload. The indexing fault fires after part of the index is written, which is the case that would create duplicates in a naive design.
