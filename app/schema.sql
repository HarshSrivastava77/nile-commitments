-- One store for all state. The database enforces the rules even if the Python code has a bug.
-- Every table carries user_id, and composite foreign keys include it, so a row can never
-- point at another user's row.

-- A note is the only source of truth. Its text never changes and it is never deleted.
-- seq is per user (a global counter would tell one user how active the others are).
CREATE TABLE IF NOT EXISTS notes (
  id           TEXT PRIMARY KEY,
  user_id      TEXT NOT NULL,
  seq          INTEGER NOT NULL,
  kind         TEXT NOT NULL CHECK (kind IN ('meeting', 'user_edit')),
  text         TEXT NOT NULL,
  noted_on     TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  extracted_at TEXT,
  revoked_at   TEXT,
  UNIQUE (user_id, id),
  UNIQUE (user_id, seq)
);
CREATE TRIGGER IF NOT EXISTS notes_text_is_immutable
BEFORE UPDATE OF id, user_id, seq, kind, text, noted_on, created_at ON notes
BEGIN SELECT RAISE(ABORT, 'notes are immutable'); END;
CREATE TRIGGER IF NOT EXISTS notes_revoke_is_final
BEFORE UPDATE OF revoked_at ON notes WHEN OLD.revoked_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'revoke is final'); END;
CREATE TRIGGER IF NOT EXISTS notes_no_delete BEFORE DELETE ON notes
BEGIN SELECT RAISE(ABORT, 'notes are never deleted'); END;

-- What extraction found. A candidate is a suggestion and is never shown in the brief.
-- The UNIQUE span stops the same sentence from becoming two candidates.
CREATE TABLE IF NOT EXISTS candidates (
  id         TEXT PRIMARY KEY,
  user_id    TEXT NOT NULL,
  note_id    TEXT NOT NULL,
  kind       TEXT NOT NULL CHECK (kind IN ('commitment', 'correction')),
  span_start INTEGER NOT NULL CHECK (span_start >= 0),
  span_end   INTEGER NOT NULL CHECK (span_end > span_start),
  UNIQUE (user_id, id),
  UNIQUE (note_id, span_start, span_end),
  FOREIGN KEY (user_id, note_id) REFERENCES notes (user_id, id)
);
CREATE TABLE IF NOT EXISTS candidate_fields (
  candidate_id TEXT NOT NULL REFERENCES candidates (id),
  field        TEXT NOT NULL CHECK (field IN ('promisor', 'recipient', 'item', 'due_date')),
  value        TEXT NOT NULL,
  span_start   INTEGER NOT NULL CHECK (span_start >= 0),
  span_end     INTEGER NOT NULL CHECK (span_end > span_start),
  inferred     INTEGER NOT NULL DEFAULT 0 CHECK (inferred IN (0, 1)),
  PRIMARY KEY (candidate_id, field)
);

-- A confirmed commitment. It holds no field values: those live in claims.
-- version is what If-Match is compared with. UNIQUE candidate_id means one confirm, one commitment.
CREATE TABLE IF NOT EXISTS commitments (
  id             TEXT PRIMARY KEY,
  user_id        TEXT NOT NULL,
  candidate_id   TEXT NOT NULL UNIQUE,
  origin_note_id TEXT NOT NULL,
  version        INTEGER NOT NULL CHECK (version >= 1),
  created_at     TEXT NOT NULL,
  UNIQUE (user_id, id),
  FOREIGN KEY (user_id, candidate_id)   REFERENCES candidates (user_id, id),
  FOREIGN KEY (user_id, origin_note_id) REFERENCES notes (user_id, id)
);
-- Append-only. The current value of a field is the newest claim whose note is not revoked.
CREATE TABLE IF NOT EXISTS claims (
  commitment_id TEXT NOT NULL,
  user_id       TEXT NOT NULL,
  field         TEXT NOT NULL CHECK (field IN ('promisor', 'recipient', 'item', 'due_date')),
  version       INTEGER NOT NULL,
  value         TEXT NOT NULL,
  origin        TEXT NOT NULL CHECK (origin IN ('confirm', 'correction', 'edit')),
  note_id       TEXT NOT NULL,
  span_start    INTEGER NOT NULL CHECK (span_start >= 0),
  span_end      INTEGER NOT NULL CHECK (span_end > span_start),
  inferred      INTEGER NOT NULL DEFAULT 0 CHECK (inferred IN (0, 1)),
  PRIMARY KEY (commitment_id, field, version),
  FOREIGN KEY (user_id, commitment_id) REFERENCES commitments (user_id, id),
  FOREIGN KEY (user_id, note_id)       REFERENCES notes (user_id, id)
);
-- The brief and revoke look claims up by user and note.
CREATE INDEX IF NOT EXISTS claims_by_user_note ON claims (user_id, note_id);
-- One follow-up task per commitment. 'open' is the only status: nothing proves completion.
CREATE TABLE IF NOT EXISTS tasks (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL,
  commitment_id TEXT NOT NULL UNIQUE,
  status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open')),
  created_at    TEXT NOT NULL,
  FOREIGN KEY (user_id, commitment_id) REFERENCES commitments (user_id, id)
);
-- Keys are per user, so two users may choose the same key.
CREATE TABLE IF NOT EXISTS idempotency_keys (
  user_id       TEXT NOT NULL,
  key           TEXT NOT NULL,
  request_hash  TEXT NOT NULL,
  commitment_id TEXT NOT NULL,
  task_id       TEXT NOT NULL,
  created_at    TEXT NOT NULL,
  PRIMARY KEY (user_id, key),
  FOREIGN KEY (user_id, commitment_id) REFERENCES commitments (user_id, id)
);
-- The change feed. seq is assigned under the single write lock, so commit order is seq order.
-- detail holds ids, field names and versions, never fact values.
CREATE TABLE IF NOT EXISTS changes (
  user_id    TEXT NOT NULL,
  seq        INTEGER NOT NULL,
  type       TEXT NOT NULL CHECK (type IN ('create', 'confirm', 'correct', 'revoke')),
  entity     TEXT NOT NULL CHECK (entity IN ('note', 'candidate', 'commitment')),
  entity_id  TEXT NOT NULL,
  detail     TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, seq)
);
