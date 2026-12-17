# Upload to search

```mermaid
sequenceDiagram
  actor A as Accountant
  participant API
  participant FS as File volume
  participant DB as PostgreSQL
  participant W as Light worker
  participant O as OCR worker
  A->>API: POST documents
  API->>DB: session and client access
  API->>FS: write temp file, hash, move
  API->>DB: lock client, check hash and quota
  alt same bytes already in this client
    API->>FS: delete new copy
    API-->>A: 202 existing IDs, duplicate true
  else new file
    API->>DB: insert document and job, one transaction
    API-->>A: 202 document ID and job ID
  end
  W->>DB: claim job, new lease token
  W->>FS: read file
  loop each page
    W->>DB: check token, save page
  end
  opt page has no usable text
    W->>DB: move job to OCR lane
    O->>DB: claim, save each OCR page
  end
  W->>DB: claim indexing, write hidden passages
  W->>DB: one transaction: activate index, Ready, index version + 1
  A->>API: ask a question
  API->>DB: access check
  API->>DB: snapshot: index version, then search Ready documents
  API-->>A: answer, quotes, page links
  A->>API: open citation
  API->>DB: access check again
  API-->>A: page image with highlighted lines
```

Until the publishing transaction commits, questions use the previous index version. Other documents stay searchable throughout.
