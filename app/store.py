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
