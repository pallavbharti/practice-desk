# API contracts

Base path `/api`. Interactive schema at `/api/docs`. JSON unless noted. The session is an HttpOnly, SameSite=Lax cookie. Every non-GET request needs the header `X-Practice-Desk: 1`.

**Errors:** `{"detail": "message"}`. `401` signed out. `403` known resource, insufficient role. `404` does not exist **or** no access (the two are indistinguishable). `409` state conflict. `413` too large. `422` invalid input. `429` rate limited.

## Accounts and firms

| Method and path | Who | Notes |
|---|---|---|
| POST `/signup` | Anyone | `email, password, name, firm_name?`. Always creates a new firm, or none when joining by invite |
| POST `/login`, `/logout` | Anyone | 10 attempts per 5 minutes per address and email |
| GET `/me` | Signed in | Firms, role, accessible clients |
| POST `/firms` | Signed in | Create another practice |
| POST `/firms/{f}/clients` | Admin | `name` |
| GET `/firms/{f}/members` | Admin | People, client access, open invites |
| POST, DELETE `/firms/{f}/clients/{c}/members[/{user}]` | Admin | Assign or unassign |
| DELETE `/firms/{f}/members/{user}` | Admin | Not possible for the owner |
| POST `/firms/{f}/invites` | Admin | `email, role, client_id?`. Returns the token once |
| DELETE `/firms/{f}/invites/{id}` | Admin | Revoke |
| POST `/invites/peek`, `/invites/accept` | Token holder | Accept needs a signed-in user with the invited email |

## Documents: `/clients/{c}/...`

| Method and path | Result |
|---|---|
| POST `documents` (multipart `files[]`, optional `fault` in demo mode) | `202` with one result per file |
| GET `documents` | Status, stage, attempts, page progress, limits |
| GET `documents/{d}` | Adds extraction, pages and job history |
| GET `documents/{d}/export.json` | Output contract below |
| GET `documents/{d}/pages/{n}/image` | JPEG in the orientation the boxes use |
| GET `documents/{d}/file` | Original bytes |
| POST `documents/{d}/retry` | `202`; failed and retryable documents only |
| DELETE `documents/{d}` | Not for client users |

Upload result: `{"filename", "documentId", "jobId", "status": "queued", "duplicate": false}`. Duplicates return the existing IDs with `"duplicate": true`. Rejected files return `"status": "rejected"` and a `code`: `UNSUPPORTED_TYPE`, `EMPTY_FILE`, `FILE_TOO_LARGE`, `QUOTA_REACHED`.

Processing error codes: `UNREADABLE_FILE`, `PASSWORD_PROTECTED`, `TOO_MANY_PAGES`, `IMAGE_TOO_LARGE` (not retryable); `OCR_ERROR`, `FILE_UNAVAILABLE`, `INTERNAL_ERROR`, `WORKER_LOST`, `SIMULATED` (retryable).

## Questions: `/clients/{c}/...`

POST `ask` with `{"question", "document_id"?, "chat_id"?}`. GET `chats` and `chats/{id}` return the caller's own history.

```json
{
  "chatId": "uuid",
  "status": "answered | partial | conflict | not_found | no_documents",
  "answer": "text",
  "parts": [{"question": "", "status": "", "text": "", "citations": [1], "closest": [], "wording": "source_quote"}],
  "citations": [{"documentId": "uuid", "filename": "", "page": 13, "bboxes": [{"page": 13, "bbox": [27.0, 222.4, 554.9, 231.4]}],
                 "quote": "", "section": "", "label": "", "context": "", "needsReview": false, "role": null}],
  "distinctions": [{"text": "", "why": "", "resolved": true, "citation": {}}],
  "retrieval": {"cache": "hit | miss", "key": "first 12 characters", "indexVersion": 7, "computedAt": "", "evidenceMs": 1.1,
                "totalMs": 2.0, "readyDocuments": 3, "degraded": false}
}
```

`parts[].citations` are 1-based positions in `citations`. `closest` holds near misses for an unanswered part; they are not evidence.

## Extraction export, schemaVersion 1.0

```json
{
  "schemaVersion": "1.0",
  "document": {"documentId": "", "filename": "", "mime": "", "sha256": "", "pageCount": 2, "status": "ready", "type": "invoice", "title": ""},
  "transcription": [{"page": 1, "method": "digital | ocr | mixed | blank", "width": 595.3, "height": 841.9, "rotation": 0, "text": "", "blocks": []}],
  "parties": [{"role": "seller", "name": {}, "gstin": {}, "alias": null}],
  "invoice": {"vendor": {}, "vendor_gstin": {}, "invoice_number": {}, "date": {}, "currency": {}, "line_items": [], "subtotal": {}, "tax": [],
              "discounts": [], "charges": [], "round_off": null, "total": {}, "page_subtotals": [],
              "check": {"line_sum": "95260.00", "calculated_total": "112406.80", "status": "matched | mismatch | cannot_verify", "derived_from": ["line_items.amount", "tax"]}},
  "warnings": [{"code": "", "message": "", "page": 1, "bbox": []}]
}
```

A field: `{"value", "raw", "source": {"documentId", "page", "bbox", "text"}, "confidence", "needs_review", "reason"?, "candidates"?}`.

- Amounts are decimal strings. `value: null` means missing or unverified; `"0.00"` means a printed zero.
- An unverified reading appears only in `candidates`, with `"verified": false`.
- `confidence` exists only for OCR text. `calculated_total` has no box because it is not printed; `derived_from` names its inputs.
- A line item's `check` compares quantity x unit price with the printed amount.
- `invoice` appears only for invoices and credit notes.

## Operations

GET `/health`. GET `/ops/metrics` with `X-Ops-Token`.
