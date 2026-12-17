# Architecture diagram

```mermaid
flowchart TB
  U[Browser: React]
  M[Gemini or Groq, optional]
  subgraph host[One VM in the prototype]
    C[Caddy] --> A[FastAPI]
    A -->|1. session, firm and client check| G{Allowed?}
    G -->|upload| F[(File volume: firm / client / document)]
    G -->|document + job, one transaction| P[(PostgreSQL + pgvector, row-level security)]
    G -->|question| K{Evidence cache}
    K -->|miss| S[Party facts + keyword + vector search]
    S --> P
    K -->|hit| V[Compose and verify answer]
    S --> V
    P -->|claim: SKIP LOCKED + lease| L[Light worker: text layer, tables, indexing]
    P -->|claim, 1 per firm| O[OCR worker]
    F --> L
    F --> O
    L -->|publish index + Ready, one transaction| P
    O -->|pages| P
  end
  U -->|HTTPS| C
  G -->|no: 404| U
  V -.->|top passages of one client| M
  M -.->|verified or discarded| V
  V --> U
```

Every arrow into PostgreSQL carries a transaction-local user, firm and client. The worker sees queue metadata for all firms but document content only for the job it holds.
