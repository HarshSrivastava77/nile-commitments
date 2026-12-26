"""The database itself refuses to break the rules, whatever the Python code does."""

import sqlite3

import pytest

from app import store


def add_note(conn: sqlite3.Connection, note_id: str, user_id: str, seq: int = 1) -> None:
    conn.execute(
        "INSERT INTO notes (id, user_id, seq, kind, text, noted_on, created_at)"
        " VALUES (?, ?, ?, 'meeting', 'hello', '2026-12-01', 'now')",
        (note_id, user_id, seq),
    )


@pytest.fixture
def with_note(db_path: str) -> str:
    with store.write_transaction(db_path) as conn:
        add_note(conn, "note_a", "alice")
    return db_path


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE notes SET text = 'changed' WHERE id = 'note_a'",
        "UPDATE notes SET user_id = 'bob' WHERE id = 'note_a'",
        "UPDATE notes SET noted_on = '2027-01-01' WHERE id = 'note_a'",
        "DELETE FROM notes WHERE id = 'note_a'",
    ],
)
def test_note_cannot_be_changed_or_deleted(with_note: str, statement: str) -> None:
    with (
        pytest.raises(sqlite3.IntegrityError),
        store.write_transaction(with_note) as conn,
    ):
        conn.execute(statement)


def test_revoke_cannot_be_undone(with_note: str) -> None:
    with store.write_transaction(with_note) as conn:
        conn.execute("UPDATE notes SET revoked_at = 'now' WHERE id = 'note_a'")
    with (
        pytest.raises(sqlite3.IntegrityError),
        store.write_transaction(with_note) as conn,
    ):
        conn.execute("UPDATE notes SET revoked_at = NULL WHERE id = 'note_a'")


def test_candidate_cannot_point_at_another_users_note(with_note: str) -> None:
    with (
        pytest.raises(sqlite3.IntegrityError),
        store.write_transaction(with_note) as conn,
    ):
        conn.execute(
            "INSERT INTO candidates (id, user_id, note_id, kind, span_start, span_end)"
            " VALUES ('cand_1', 'bob', 'note_a', 'commitment', 0, 5)"
        )


def test_write_transaction_holds_the_write_lock_from_the_start(db_path: str) -> None:
    """Before the first write, a second writer must already be shut out (BEGIN IMMEDIATE)."""
    other = sqlite3.connect(db_path, timeout=0, isolation_level=None)
    try:
        with store.write_transaction(db_path), pytest.raises(sqlite3.OperationalError):
            other.execute("BEGIN IMMEDIATE")
    finally:
        other.close()


def test_failed_write_transaction_leaves_nothing_behind(db_path: str) -> None:
    with pytest.raises(RuntimeError), store.write_transaction(db_path) as conn:
        add_note(conn, "note_a", "alice")
        raise RuntimeError("boom")
    with store.read_transaction(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0


def test_change_numbers_are_per_user(db_path: str) -> None:
    with store.write_transaction(db_path) as conn:
        for user in ("alice", "alice", "bob"):
            store.append_change(conn, user, "create", "note", "n", {}, "now")
    with store.read_transaction(db_path) as conn:
        rows = conn.execute("SELECT user_id, seq FROM changes ORDER BY user_id, seq").fetchall()
    assert [tuple(row) for row in rows] == [("alice", 1), ("alice", 2), ("bob", 1)]
