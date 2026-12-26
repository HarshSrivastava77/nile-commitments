"""E1: the raw note is stored unchanged under its user."""

import pytest
from fastapi.testclient import TestClient

from app import store
from tests.helpers import User

AWKWARD_TEXT = "  🚀 Zoë said:\r\n\r\n\tI  promised\u00a0Priya   e\u0301 \x00 done.  \n"


def test_note_text_comes_back_identical(alice: User) -> None:
    note_id = alice.add_note(AWKWARD_TEXT)
    assert alice.get(f"/notes/{note_id}").json()["text"] == AWKWARD_TEXT


@pytest.mark.parametrize(
    "body",
    [
        b'{"text": "   \\n "}',
        b'{"text": "' + b"a" * 100_001 + b'"}',
        b'{"text": "\\ud800"}',
        b'{"text": "hi", "noted_on": "24 December"}',
        b'{"text": "hi", "noted_on": "2026-02-31"}',
        b'{"text": "hi", "user_id": "bob"}',
        b'{"text": 5}',
        b"not json",
        b"[" * 100_000,
        b"\xff\xfe\x00",
        b"",
    ],
)
def test_bad_note_is_refused_with_422(alice: User, body: bytes) -> None:
    response = alice.post("/notes", content=body)
    assert response.status_code == 422
    assert set(response.json()["error"]) == {"code", "message"}


def test_longest_allowed_note_is_accepted(alice: User) -> None:
    alice.add_note("a" * 100_000)


@pytest.mark.parametrize("headers", [{}, {"X-User-Id": "   "}])
def test_every_request_needs_a_user(client: TestClient, headers: dict) -> None:
    for method, url in [
        ("POST", "/notes"),
        ("GET", "/notes/note_x"),
        ("POST", "/notes/note_x/extract"),
    ]:
        response = client.request(method, url, headers=headers, content=b"not json")
        assert response.status_code == 401, url


def test_database_locked_past_the_timeout_is_503(
    alice: User, db_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "BUSY_TIMEOUT_SECONDS", 0.1)
    with store.write_transaction(db_path):
        response = alice.post("/notes", json={"text": "hello"})
    assert (response.status_code, response.headers["retry-after"]) == (503, "1")
    assert response.json()["error"]["code"] == "busy"
