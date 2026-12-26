# Architecture

## Layers

```mermaid
flowchart TD
    HTTP[HTTP request] --> API[api.py: headers and status codes]
    API --> SERVICE[service.py: business rules]
    SERVICE --> STORE[store.py: transactions and all SQL]
    SERVICE --> EXTRACT[extraction/: text in, spans out]
    STORE --> DB[(SQLite)]
```

`extraction/` never imports `store` or `service`, so note text has no path to change state. A test
checks those imports. Extraction returns only character positions; the service cuts each value out
of the note with `text[start:end]`, so a value that is not in the note cannot appear.

With `EXTRACTOR=ollama`, `extraction/model.py` also asks a local model for quotes. It is called
between two transactions, never while the write lock is held.

## Data model

```mermaid
erDiagram
    notes ||--o{ candidates : "extracted from"
    candidates ||--|{ candidate_fields : has
    candidates ||--o| commitments : "confirmed as"
    notes ||--o{ claims : "is evidence for"
    commitments ||--|{ claims : "has values"
    commitments ||--|| tasks : "has one"
    commitments ||--o{ idempotency_keys : "created under"
```

`changes` is a separate append-only log of what happened, numbered per user.

Three ideas carry the design:

1. **Append-only claims.** A commitment stores no field values. Each value is a row in `claims`
   with its source note and span. The current value of a field is the newest claim whose note is
   not revoked. A correction adds a row. A revoke makes rows stop counting. Nothing is rewritten.
2. **The database enforces the rules.** `UNIQUE (candidate_id)` on commitments and
   `UNIQUE (commitment_id)` on tasks make a second commitment impossible. Composite foreign keys
   include `user_id`, so no row can point at another user's row. Triggers keep notes immutable.
3. **Derive, do not copy.** The task title and the brief sentence are built when read, so an old
   copy cannot survive a correction or revoke.

Every query that looks a record up filters on `user_id`, and a missing record and another user's
record give the same 404.

## Why SQLite with BEGIN IMMEDIATE is safe

Every write request is one transaction that starts with `BEGIN IMMEDIATE`. That takes the
database's single write lock *before* anything is read, so what a request reads (is this key used?
is this candidate confirmed? is the note live? which version is this?) is still true when it
commits. Other writers wait up to 10 seconds. Readers use WAL mode and see the last committed
state without waiting. The guard is in the database, so it holds across processes; there is no
Python lock. With a plain `BEGIN`, two writers can both read first and then collide.

The transaction commits inside the service function, before the response is built, so a success
response always means the data is saved.

## Confirm

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Service
    participant D as SQLite
    C->>S: POST /candidates/id/confirm (Idempotency-Key)
    S->>D: BEGIN IMMEDIATE
    S->>D: look up (user, key)
    alt key already used
        S-->>C: same request: 200 replay, different request: 409
    else new key
        S->>D: load candidate, check note is live, validate body
        S->>D: already confirmed? then 409
        S->>D: insert commitment, claims, task, key, change
        S->>D: COMMIT
        S-->>C: 201
    end
```

The key is checked before the body is validated, so a reused key with a broken body is a 409, not
a 422. A failed confirm rolls back and does not use the key up.

## Correction and PATCH

```mermaid
flowchart TD
    A[Request with If-Match] --> B[BEGIN IMMEDIATE]
    B --> C{commitment is mine?}
    C -- no --> N[404]
    C -- yes --> D{original note live?}
    D -- no --> R[409]
    D -- yes --> E["UPDATE ... SET version = version + 1 WHERE version = ?"]
    E -- no row changed --> F[412, roll back]
    E -- one row --> G[append claims and change, COMMIT]
```

Both writers go through the same function. A correction also requires a live note added after the
original, and applies exactly one named field to the commitment the user chose. A PATCH first
writes the typed values as a `user_edit` note inside the same transaction.

## Revoke

```mermaid
flowchart TD
    A[POST revoke] --> B[BEGIN IMMEDIATE]
    B --> C{already revoked?}
    C -- yes --> D[200, nothing changes]
    C -- no --> E[set revoked_at]
    E --> F[raise version of commitments citing the note]
    F --> G[append change, COMMIT]
```

The brief query joins the original note with `revoked_at IS NULL` (so a revoked promise removes
the whole line) and ranks claims only among live notes (so a revoked correction falls back).
Because every read applies this, there is no cache that could still show the claim.

## Change feed

`GET /changes?after=<cursor>` reads the `changes` rows above a per-user number. Each row is written
in the same transaction as the change it describes, so a rejected write (for example a 412) leaves
nothing behind.

Why nothing is missed: a change number is `MAX(seq) + 1`, read while holding SQLite's single write
lock, and the lock is held until commit. No second writer can take N+1 until N is committed or
rolled back, so commit order always equals number order and a reader never sees a gap that fills in
later. The slow-writer test pauses a writer between taking N and committing, and checks that readers
see neither change while the second writer waits.

A Postgres sequence would not give this for free: it hands out numbers at insert time, so a slow
transaction can commit N after N+1 is visible, and a client that already moved past N+1 would never
see N.

## What would change with Postgres

- No single write lock. Confirm would rely on the unique constraints plus `INSERT ... ON CONFLICT`,
  or run `SERIALIZABLE` and retry on serialisation errors.
- The version check (`UPDATE ... WHERE version = ?`) works as it is. Revoke and confirm or PATCH
  would need `SELECT ... FOR UPDATE` on the note row, or they could miss each other.
- `MAX(seq) + 1` would need a per-user counter row locked until commit. A Postgres sequence is not
  enough: numbers are handed out at insert, so N+1 can commit before N.
- Triggers would be rewritten in PL/pgSQL.
