# Database schema

Source of truth: [`backend/migrations/001_init.sql`](../backend/migrations/001_init.sql).

```mermaid
erDiagram
  users ||--o{ firm_members : has
  firms ||--o{ firm_members : has
  firms ||--o{ clients : owns
  clients ||--o{ client_members : "assigned to"
  firms ||--o{ invites : issues
  clients ||--o{ documents : holds
  documents ||--|| jobs : "processed by"
  documents ||--o{ job_events : logs
  documents ||--o{ pages : "read into"
  documents ||--o{ chunks : "indexed as"
  documents ||--o{ parties : names
  clients ||--o{ chats : scopes
  chats ||--o{ messages : contains
```

| Table | Key points |
|---|---|
| `clients` | `index_version` rises when searchable content changes; it is part of the cache key |
| `documents` | `UNIQUE (client_id, sha256)` prevents duplicates. `active_version` points at the only visible index; 0 means none |
| `jobs` | One per document. Stage, lane, attempts, `lease_token`, `lease_until`, `run_after` |
| `pages` | Primary key `(document_id, page)`; written one by one, so retries resume |
| `chunks` | `UNIQUE (document_id, index_version, ordinal)`. Text, heading, line boxes, generated `tsvector`, `vector(384)`, review flag |
| `parties` | Role, normalised name, trade-name alias, GSTIN and the source of each |
| `invites` | Token hash only, email, role, optional client, expiry, used and revoked times |
| `sessions` | Token hash only |

Every tenant table carries `firm_id` and `client_id`. Composite foreign keys such as `(firm_id, client_id, document_id)` make it impossible to attach a page or chunk to a document of another client.
