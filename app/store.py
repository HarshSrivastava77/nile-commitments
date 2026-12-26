"""Connections, transactions and every SQL statement in the service."""

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

BUSY_TIMEOUT_SECONDS = 10
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect(db_path: str) -> sqlite3.Connection:
    """Open a connection in manual-transaction mode with foreign keys on."""
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: str) -> None:
    """Create the tables and switch on WAL mode, so readers are not blocked by a writer."""
    conn = connect(db_path)
    try:
        _enable_wal(conn)
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _enable_wal(conn: sqlite3.Connection) -> None:
    """Retry, because SQLite may not wait when two workers switch the mode at the same moment."""
    deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


@contextmanager
def write_transaction(db_path: str) -> Iterator[sqlite3.Connection]:
    """One write transaction: commit on success, roll back on any error.

    BEGIN IMMEDIATE takes the write lock now, so whatever we read stays true until commit.
    A plain BEGIN would let two writers read the same state and then collide.
    """
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()


@contextmanager
def read_transaction(db_path: str) -> Iterator[sqlite3.Connection]:
    """One consistent snapshot for several SELECT statements."""
    conn = connect(db_path)
    try:
        conn.execute("BEGIN")
        yield conn
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()


def append_change(
    conn: sqlite3.Connection,
    user_id: str,
    change_type: str,
    entity: str,
    entity_id: str,
    detail: dict,
    created_at: str,
) -> None:
    """Add a feed row. Call it inside the same write transaction as the change itself."""
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM changes WHERE user_id = ?", (user_id,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO changes (user_id, seq, type, entity, entity_id, detail, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, seq, change_type, entity, entity_id, json.dumps(detail), created_at),
    )


# Notes


def insert_note(
    conn: sqlite3.Connection,
    note_id: str,
    user_id: str,
    kind: str,
    text: str,
    noted_on: str,
    created_at: str,
) -> None:
    """Add a note with the user's next note number."""
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM notes WHERE user_id = ?", (user_id,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO notes (id, user_id, seq, kind, text, noted_on, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (note_id, user_id, seq, kind, text, noted_on, created_at),
    )


def get_note(conn: sqlite3.Connection, user_id: str, note_id: str) -> sqlite3.Row | None:
    """One note of this user, or None."""
    return conn.execute(
        "SELECT * FROM notes WHERE user_id = ? AND id = ?", (user_id, note_id)
    ).fetchone()


def mark_extracted(conn: sqlite3.Connection, user_id: str, note_id: str, at: str) -> None:
    """Remember that candidates exist, so they are never made twice."""
    conn.execute(
        "UPDATE notes SET extracted_at = ? WHERE user_id = ? AND id = ?", (at, user_id, note_id)
    )


# Candidates


def insert_candidate(
    conn: sqlite3.Connection,
    candidate_id: str,
    user_id: str,
    note_id: str,
    kind: str,
    span_start: int,
    span_end: int,
) -> None:
    """Add a candidate for one sentence of a note."""
    conn.execute(
        "INSERT INTO candidates (id, user_id, note_id, kind, span_start, span_end)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (candidate_id, user_id, note_id, kind, span_start, span_end),
    )


def insert_candidate_field(
    conn: sqlite3.Connection,
    candidate_id: str,
    field: str,
    value: str,
    span_start: int,
    span_end: int,
    inferred: bool,
) -> None:
    """Add one found value. Its candidate was inserted by the same user just before."""
    conn.execute(
        "INSERT INTO candidate_fields"
        " (candidate_id, field, value, span_start, span_end, inferred) VALUES (?, ?, ?, ?, ?, ?)",
        (candidate_id, field, value, span_start, span_end, int(inferred)),
    )


def candidates_for_note(conn: sqlite3.Connection, user_id: str, note_id: str) -> list[sqlite3.Row]:
    """Candidates of a note, in the order they appear in it."""
    return conn.execute(
        "SELECT * FROM candidates WHERE user_id = ? AND note_id = ? ORDER BY span_start",
        (user_id, note_id),
    ).fetchall()


def candidate_fields(
    conn: sqlite3.Connection, user_id: str, candidate_id: str
) -> list[sqlite3.Row]:
    """The values of one candidate. The join keeps the query scoped to the user."""
    return conn.execute(
        "SELECT f.* FROM candidate_fields f JOIN candidates c ON c.id = f.candidate_id"
        " WHERE c.user_id = ? AND f.candidate_id = ?",
        (user_id, candidate_id),
    ).fetchall()


def get_candidate(conn: sqlite3.Connection, user_id: str, candidate_id: str) -> sqlite3.Row | None:
    """One candidate of this user, or None."""
    return conn.execute(
        "SELECT * FROM candidates WHERE user_id = ? AND id = ?", (user_id, candidate_id)
    ).fetchone()


# Idempotency keys


def get_idempotency_key(conn: sqlite3.Connection, user_id: str, key: str) -> sqlite3.Row | None:
    """What this user's key was used for, or None."""
    return conn.execute(
        "SELECT * FROM idempotency_keys WHERE user_id = ? AND key = ?", (user_id, key)
    ).fetchone()


def insert_idempotency_key(
    conn: sqlite3.Connection,
    user_id: str,
    key: str,
    request_hash: str,
    commitment_id: str,
    task_id: str,
    created_at: str,
) -> None:
    """Remember a successful confirm."""
    conn.execute(
        "INSERT INTO idempotency_keys"
        " (user_id, key, request_hash, commitment_id, task_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, key, request_hash, commitment_id, task_id, created_at),
    )


# Commitments, claims and tasks


def insert_commitment(
    conn: sqlite3.Connection,
    commitment_id: str,
    user_id: str,
    candidate_id: str,
    origin_note_id: str,
    created_at: str,
) -> None:
    """Add a commitment at version 1."""
    conn.execute(
        "INSERT INTO commitments"
        " (id, user_id, candidate_id, origin_note_id, version, created_at)"
        " VALUES (?, ?, ?, ?, 1, ?)",
        (commitment_id, user_id, candidate_id, origin_note_id, created_at),
    )


def get_commitment(
    conn: sqlite3.Connection, user_id: str, commitment_id: str
) -> sqlite3.Row | None:
    """One commitment of this user, or None."""
    return conn.execute(
        "SELECT * FROM commitments WHERE user_id = ? AND id = ?", (user_id, commitment_id)
    ).fetchone()


def commitment_for_candidate(
    conn: sqlite3.Connection, user_id: str, candidate_id: str
) -> sqlite3.Row | None:
    """The commitment a candidate was already confirmed into, or None."""
    return conn.execute(
        "SELECT * FROM commitments WHERE user_id = ? AND candidate_id = ?",
        (user_id, candidate_id),
    ).fetchone()


def insert_claim(
    conn: sqlite3.Connection,
    commitment_id: str,
    user_id: str,
    field: str,
    version: int,
    value: str,
    origin: str,
    note_id: str,
    span_start: int,
    span_end: int,
    inferred: bool,
) -> None:
    """Append one value of one field, with its evidence."""
    conn.execute(
        "INSERT INTO claims (commitment_id, user_id, field, version, value, origin,"
        " note_id, span_start, span_end, inferred) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            commitment_id, user_id, field, version, value, origin,
            note_id, span_start, span_end, int(inferred),
        ),
    )  # fmt: skip


def insert_task(
    conn: sqlite3.Connection, task_id: str, user_id: str, commitment_id: str, created_at: str
) -> None:
    """Add the follow-up task of a commitment."""
    conn.execute(
        "INSERT INTO tasks (id, user_id, commitment_id, created_at) VALUES (?, ?, ?, ?)",
        (task_id, user_id, commitment_id, created_at),
    )


def get_task(conn: sqlite3.Connection, user_id: str, commitment_id: str) -> sqlite3.Row:
    """The follow-up task of a commitment."""
    return conn.execute(
        "SELECT * FROM tasks WHERE user_id = ? AND commitment_id = ?", (user_id, commitment_id)
    ).fetchone()


def live_claims(
    conn: sqlite3.Connection, user_id: str, commitment_id: str | None = None
) -> list[sqlite3.Row]:
    """The current evidence: for each field, the newest claim whose note is not revoked.

    A commitment whose original note is revoked returns no rows at all, even if a later
    correction is still live.
    """
    return conn.execute(
        """
        WITH live AS (
          SELECT c.*, ROW_NUMBER() OVER (
                   PARTITION BY c.commitment_id, c.field ORDER BY c.version DESC) AS rank
          FROM claims c
          JOIN notes n ON n.user_id = c.user_id AND n.id = c.note_id
          WHERE c.user_id = :user_id AND n.revoked_at IS NULL
        )
        SELECT live.* FROM commitments m
        JOIN notes origin ON origin.user_id = m.user_id
                         AND origin.id = m.origin_note_id
                         AND origin.revoked_at IS NULL
        JOIN live ON live.commitment_id = m.id AND live.rank = 1
        WHERE m.user_id = :user_id
          AND (:commitment_id IS NULL OR m.id = :commitment_id)
        ORDER BY m.created_at, m.id
        """,
        {"user_id": user_id, "commitment_id": commitment_id},
    ).fetchall()


def bump_version(
    conn: sqlite3.Connection, user_id: str, commitment_id: str, expected_version: int
) -> bool:
    """Move to the next version, but only if nobody has moved it since the caller read it."""
    cursor = conn.execute(
        "UPDATE commitments SET version = version + 1 WHERE id = ? AND user_id = ? AND version = ?",
        (commitment_id, user_id, expected_version),
    )
    return cursor.rowcount == 1


def revoke_note(conn: sqlite3.Connection, user_id: str, note_id: str, at: str) -> None:
    """Mark a live note as revoked. A trigger makes sure it can never be undone."""
    conn.execute(
        "UPDATE notes SET revoked_at = ? WHERE user_id = ? AND id = ?", (at, user_id, note_id)
    )


def bump_commitments_citing(
    conn: sqlite3.Connection, user_id: str, note_id: str
) -> list[sqlite3.Row]:
    """Raise the version of every commitment with a claim from this note; return them."""
    return conn.execute(
        "UPDATE commitments SET version = version + 1 WHERE user_id = :user_id AND id IN"
        " (SELECT commitment_id FROM claims WHERE user_id = :user_id AND note_id = :note_id)"
        " RETURNING id, version",
        {"user_id": user_id, "note_id": note_id},
    ).fetchall()


def newest_change(conn: sqlite3.Connection, user_id: str) -> int:
    """The number of this user's latest committed change, or 0."""
    return conn.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM changes WHERE user_id = ?", (user_id,)
    ).fetchone()[0]


def changes_after(
    conn: sqlite3.Connection, user_id: str, seq: int, limit: int
) -> list[sqlite3.Row]:
    """The next committed changes of this user, oldest first."""
    return conn.execute(
        "SELECT * FROM changes WHERE user_id = ? AND seq > ? ORDER BY seq LIMIT ?",
        (user_id, seq, limit),
    ).fetchall()
