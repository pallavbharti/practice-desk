# Evaluation and implementation note

Run of 17 December 2026 on 2 vCPU, no GPU, no language-model key: **52 of 52 end-to-end checks and 56 of 56 automated tests passed.** Full table with inputs, expected and observed values: [eval/results/latest.md](eval/results/latest.md).

```bash
python eval/run_eval.py --base http://localhost:8000     # creates throwaway firms; repeatable
cd backend && python -m pytest -q
```

## Results by area

| Area | Checks | Observed |
|---|---|---|
| Invoice fields, 8 documents | E1–E8 | 64 of 64 fields correct, including both printed-total mismatches (75.00 and 10.00) |
| Tables, order, anchors | E10–E12 | 173 of 173 register rows with 12 cells each; 120 of 120 order pairs; 1,009 sourced values, all with a valid page and box |
| Handwriting | E9 | 1 of 14 quantities misread ("47" as "th"), and it was flagged. 55 of 56 handwritten cells flagged; the other was read correctly. Scribble marked illegible |
| Brief's questions | Q1–Q3 | Correct parties, GSTINs and clause; the 30-day rule shown as the overridden one |
| Other supplied-file questions | Q4–Q12 | All correct, including a paraphrase with no shared keywords |
| Unsupported | N1–N7, V1–V3 | 10 of 10 refused |
| Conflicting sources | X1 | 8 different GSTINs reported instead of one picked |
| New layouts | U1–U7 | 7 of 7 |
| Reuse | C1 | Miss 338 ms, hit 0.5 ms; filter, new document and delete each caused a miss |
| Recovery | R1–R4, P1–P2 | Duplicate, same name, damaged file, retry after partial indexing, query while processing |
| Access | A1–A4 | 404 for an unassigned colleague and another firm on every endpoint tried; 401 signed out |

**How independent is this?** Q4–Q12, N1–N7 and X1 were also used while tuning ranking and thresholds, so they show no regression rather than generalisation. The `05_Unseen_Layouts` questions were written after tuning: 9 of 10 passed at first, and the tenth ("what is *their* GSTIN?") needed a fix. The new invoice layout first lost rows after a wrapped description; the totals check exposed it, and that was fixed. The set is small and the files are synthetic, so expect lower accuracy on real paperwork.

## Crash drill (manual)

The OCR worker was killed with `kill -9` after page 1 of 2, then restarted with a 20 s lease. Page 1 was kept, the job was reclaimed as attempt 2, and the document was Ready 30 s later with all 24 rows. With the default 120 s lease, recovery takes up to two minutes longer.

## What the automated tests add

Four simultaneous uploads of one file; a stale worker's write being refused; a crash-looping job stopping; per-firm OCR limits; file cleanup after a failed transaction; row-level security with missing or wrong context; invites reused, expired, revoked or misdirected; a removed member losing access to cached answers; model output with invented figures, quotes or IDs being rejected; keyword search when embeddings fail.

## Implementation note

- **Extraction.** Text layer first, OCR only for pages without one. pdfplumber's default table mode merged the register's columns, so columns come from header positions.
- **Search.** Measured on the agreement: keyword search missed two paraphrased questions that embeddings ranked first, while exact names and codes need keywords. Hence both. Similarity separated supported (0.58 and above) from unsupported (0.22) questions there; raw keyword scores did not (5.62 supported, 6.13 unsupported).
- **Failure handling.** Anything uncertain is visible: a flag, a mismatch, a failed stage or "not found". Nothing is silently corrected.

## Not verified

- The optional Gemini and Groq calls were tested with a stub, not a live key.
- The container build was not run in the development environment; CI builds it and runs the evaluation inside it.
- Load was tried only up to 8 parallel questions.

## Limitation to fix next

Handwriting in black ink is caught only through low confidence or number columns. The next step is a small printed-versus-handwritten classifier on each text box, tested on real scans.
