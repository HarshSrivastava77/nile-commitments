"""E4, I7: every writer sends the version it read, and a stale write changes nothing."""

from collections import Counter

import httpx
import pytest

from app import store
from tests.helpers import User, dump, in_parallel
from tests.live_server import LiveServer

STATE = ("commitments", "claims", "notes", "changes")


def test_edit_moves_the_version_and_cites_the_edit(alice: User) -> None:
    before = alice.commitment()
    response = alice.edit(before["id"], '"1"', due_date="2026-12-28")
    assert (response.status_code, response.headers["etag"]) == (200, '"2"')
    due = response.json()["fields"]["due_date"]
    assert (due["value"], due["source"]["quote"]) == ("2026-12-28", "2026-12-28")
    note = alice.get(f"/notes/{due['source']['note_id']}").json()
    assert (note["kind"], note["text"]) == ("user_edit", "due_date: 2026-12-28")
    assert response.json()["fields"]["item"] == before["fields"]["item"]


def test_several_fields_each_get_their_own_span(alice: User) -> None:
    commitment = alice.commitment()
    fields = alice.edit(commitment["id"], 1, recipient="Sam", item="pricing deck").json()["fields"]
    assert fields["recipient"]["source"]["quote"] == "Sam"
    assert fields["item"]["source"]["quote"] == "pricing deck"
    assert fields["recipient"]["source"]["note_id"] == fields["item"]["source"]["note_id"]


def test_stale_version_is_412_and_changes_nothing(alice: User, db_path: str) -> None:
    commitment = alice.commitment()
    assert alice.edit(commitment["id"], 1, due_date="2026-12-28").status_code == 200
    before = dump(db_path, *STATE)
    response = alice.edit(commitment["id"], 1, due_date="2026-12-31")
    assert (response.status_code, response.json()["error"]["code"]) == (412, "stale_version")
    assert dump(db_path, *STATE) == before


@pytest.mark.parametrize(
    ("if_match", "status"),
    [(None, 428), ("*", 400), ('W/"1"', 400), ('"one"', 400), ('"1', 400), ('"1", "2"', 400)],
)
def test_if_match_must_name_one_version(
    alice: User, db_path: str, if_match: str | None, status: int
) -> None:
    commitment = alice.commitment()
    before = dump(db_path, *STATE)
    headers = {} if if_match is None else {"If-Match": if_match}
    response = alice.patch(
        f"/commitments/{commitment['id']}", headers=headers, json={"item": "deck"}
    )
    assert response.status_code == status
    assert dump(db_path, *STATE) == before


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"status": "done"},
        {"user_id": "bob"},
        {"version": 9},
        {"due_date": None},
        {"due_date": "next week"},
        {"due_date": "2026-02-31"},
        {"item": "  "},
        {"item": 5},
    ],
)
def test_bad_edit_is_422(alice: User, db_path: str, body: dict) -> None:
    commitment = alice.commitment()
    before = dump(db_path, *STATE)
    response = alice.patch(f"/commitments/{commitment['id']}", headers={"If-Match": "1"}, json=body)
    assert response.status_code == 422
    assert dump(db_path, *STATE) == before


def test_commitment_from_a_revoked_note_cannot_be_edited(alice: User, db_path: str) -> None:
    commitment = alice.commitment()
    with store.write_transaction(db_path) as conn:
        conn.execute("UPDATE notes SET revoked_at = 'now'")
    response = alice.edit(commitment["id"], 1, item="deck")
    assert (response.status_code, response.json()["error"]["code"]) == (409, "note_revoked")


@pytest.mark.race
def test_parallel_edits_of_one_version_have_one_winner(live_server: LiveServer) -> None:
    with httpx.Client(base_url=live_server.url, timeout=30) as client:
        alice = User(client, "alice")
        commitment = alice.commitment()

        def edit(index: int):
            with httpx.Client(base_url=live_server.url_for(index), timeout=30) as own:
                return User(own, "alice").edit(commitment["id"], 1, item=f"deck {index}")

        responses = in_parallel(10, edit)
        assert Counter(r.status_code for r in responses) == {200: 1, 412: 9}
        winner = next(r for r in responses if r.status_code == 200).json()
        saved = alice.get(f"/commitments/{commitment['id']}").json()
    assert saved == winner
    assert saved["version"] == 2


@pytest.mark.race
def test_writers_that_reread_and_retry_all_get_saved_in_order(live_server: LiveServer) -> None:
    with httpx.Client(base_url=live_server.url, timeout=30) as client:
        commitment = User(client, "alice").commitment()

    def write(index: int) -> int:
        with httpx.Client(base_url=live_server.url_for(index), timeout=30) as own:
            user = User(own, "alice")
            for _ in range(100):
                version = user.get(f"/commitments/{commitment['id']}").json()["version"]
                response = user.edit(commitment["id"], version, item=f"deck {index}")
                if response.status_code == 200:
                    return response.json()["version"]
                assert response.status_code == 412, response.text
        raise AssertionError("never got through")

    versions = in_parallel(10, write)
    assert sorted(versions) == list(range(2, 12))
    with store.read_transaction(live_server.db_path) as conn:
        saved = conn.execute(
            "SELECT version, value FROM claims WHERE origin = 'edit' ORDER BY version"
        ).fetchall()
    assert [tuple(row) for row in saved] == sorted(
        (version, f"deck {index}") for index, version in enumerate(versions)
    )
