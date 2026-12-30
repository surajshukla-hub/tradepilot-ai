# Architecture

```mermaid
flowchart LR
  B[Browser: React] -->|HTTP, session cookie| A[API: FastAPI]
  A --> P[(PostgreSQL)]
  A --> F[(Private files)]
  P -->|jobs| W[Worker and scheduler]
  W --> P
  W --> F
  W --> S[Search adapter]
  W --> H[Restricted page reader]
  W --> L[AI adapter or built-in rules]
  W --> D[Mail adapter]
  A --> L
  X[Isolated file parser] --- W
```

One Python code base runs as two processes from one image: the API (which also serves the built frontend) and the worker. PostgreSQL holds records, queue, budgets, outbox and search index. There is no Redis, message broker or vector database.

| Folder | Content |
|---|---|
| `backend/app/api` | Routes, sessions, permissions, error format |
| `backend/app/services` | Business rules. Only here is state changed |
| `backend/app/providers` | Search, AI, mail, page reader, file storage |
| `backend/app/workers` | Job loop, leases, scheduler |
| `backend/app/fixtures` | Synthetic web, demo data |
| `frontend/src` | Pages, shared components, API client |

## Research run

`plan approved → queries stored → search → addresses cleaned and filtered → page read → facts extracted → company matched → rules and score → review`

Each page is saved in its own transaction. After a crash or pause the run continues with the pages that are still open. Extraction gets numbered text blocks and must cite them. Uncited facts, unknown categories and invented references are dropped. Company matching uses only strong identifiers; similar names become suggestions for a person.

## Sending one message

```mermaid
sequenceDiagram
  participant W as Worker
  participant P as PostgreSQL
  participant M as Mail server
  W->>P: lock message, address, mailbox. Run all checks. Reserve limits
  W->>P: store "dispatching" and commit
  W->>P: last look: stop, suppression, campaign
  W->>M: send approved payload with its fixed Message-ID
  alt definite answer
    W->>P: accepted or failed
  else anything unclear, or the worker dies
    W->>P: uncertain. Never repeated automatically
  end
```

Suppressing an address takes the same lock as sending to it, so the two cannot pass each other unnoticed.

## Jobs

- Claimed with `FOR UPDATE SKIP LOCKED`, with a 60-second lease that a running job renews. Jobs of a lost worker return to the queue.
- Safe temporary errors are retried with growing pauses of at most 15 minutes. Configuration, permission and policy errors are not retried.
- Creating a job and the business change behind it are one transaction. Keys prevent duplicates.
- A schedule that is more than 30 minutes late is skipped, not caught up. A message more than two hours late pauses its campaign.

## Budgets

Search, pages, AI requests, AI tokens and messages are reserved under a row lock before the request, for the run and for the day, and corrected to the real use afterwards. If the real use is unknown, the reserved amount counts.

## AI

Tasks: plan queries, extract company facts, explain a match, write, translate, classify replies, extract quotes, answer questions. Each has a typed input and output and a versioned instruction. Tasks have no tools. The rule provider implements the same contracts, so the application works without AI, and tests are repeatable.
