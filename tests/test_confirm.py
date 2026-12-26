"""E3, I1, I2: one explicit confirm gives exactly one commitment and one task."""

import pytest

from app import store
from tests.helpers import User, count_rows


def confirm(user: User, candidate_id: str, key: str | None = "key-1", **kwargs):
    headers = {} if key is None else {"Idempotency-Key": key}
    return user.post(f"/candidates/{candidate_id}/confirm", headers=headers, **kwargs)


def test_confirm_creates_one_commitment_and_one_task(alice: User, db_path: str) -> None:
    response = confirm(alice, alice.candidate())
    assert response.status_code == 201
    assert response.headers["etag"] == '"1"'
    commitment = response.json()
    assert commitment["status"] == "confirmed"
    assert commitment["fields"]["due_date"]["value"] == "2026-12-24"
    assert commitment["task"]["status"] == "open"
    assert commitment["task"]["title"] == "Follow up with Priya: roadmap"
    assert count_rows(db_path, "commitments") == count_rows(db_path, "tasks") == 1


def test_repeat_with_same_key_returns_the_first_result(alice: User, db_path: str) -> None:
    candidate = alice.candidate()
    first = confirm(alice, candidate)
    again = confirm(alice, candidate, content=b"{}")  # an empty body equals {}
    assert (again.status_code, again.headers["idempotency-replayed"]) == (200, "true")
    assert again.json() == first.json()
    assert count_rows(db_path, "commitments") == count_rows(db_path, "tasks") == 1


@pytest.mark.parametrize(
    "body",
    [b'{"due_date": "2026-12-25"}', b'{"status": "done"}', b'{"due_date": 5}', b"not json"],
)
def test_same_key_with_a_different_body_is_409(alice: User, body: bytes) -> None:
    candidate = alice.candidate()
    confirm(alice, candidate)
    response = confirm(alice, candidate, content=body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_conflict"


def test_same_key_for_another_candidate_is_409(alice: User) -> None:
    first, second = alice.candidate(), alice.candidate()
    confirm(alice, first)
    assert confirm(alice, second).json()["error"]["code"] == "idempotency_conflict"


def test_key_order_in_the_body_does_not_matter(alice: User) -> None:
    candidate = alice.candidate()
    confirm(alice, candidate, content=b'{"item": "roadmap", "recipient": "Priya"}')
    again = confirm(alice, candidate, content=b'{"recipient":"Priya","item":"roadmap"}')
    assert again.status_code == 200


def test_new_key_cannot_make_a_second_commitment(alice: User, db_path: str) -> None:
    candidate = alice.candidate()
    first = confirm(alice, candidate).json()
    response = confirm(alice, candidate, key="key-2")
    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["commitment_id"]) == ("already_confirmed", first["id"])
    assert count_rows(db_path, "commitments") == 1


@pytest.mark.parametrize("key", [None, "", "   ", "k" * 201])
def test_key_is_required(alice: User, key: str | None) -> None:
    response = confirm(alice, alice.candidate(), key=key)
    assert response.status_code == 400


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        (b'{"due_date": "2026-12-25"}', 409, "candidate_mismatch"),
        (b'{"due_date": null}', 409, "candidate_mismatch"),
        (b'{"version": "9"}', 422, "invalid_body"),
        (b"[1]", 422, "invalid_body"),
    ],
)
def test_failed_confirm_creates_nothing_and_keeps_the_key_free(
    alice: User, db_path: str, body: bytes, status: int, code: str
) -> None:
    candidate = alice.candidate()
    response = confirm(alice, candidate, content=body)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert count_rows(db_path, "commitments") == count_rows(db_path, "idempotency_keys") == 0
    assert confirm(alice, candidate, json={"due_date": "2026-12-24"}).status_code == 201


def test_two_users_may_use_the_same_key(alice: User, bob: User) -> None:
    assert confirm(alice, alice.candidate()).status_code == 201
    assert confirm(bob, bob.candidate()).status_code == 201


def test_unknown_date_stays_unknown(alice: User) -> None:
    commitment = confirm(alice, alice.candidate("I'll send Sam the deck.")).json()
    assert commitment["fields"]["due_date"] == {
        "value": None,
        "status": "unknown",
        "inferred": False,
        "source": None,
    }


def test_correction_cannot_be_confirmed(alice: User) -> None:
    candidate = alice.candidate("Correction: the roadmap is now due 28 December.")
    assert confirm(alice, candidate).json()["error"]["code"] == "not_a_commitment"


def test_candidate_of_a_revoked_note_cannot_be_confirmed(alice: User, db_path: str) -> None:
    candidate = alice.candidate()
    with store.write_transaction(db_path) as conn:
        conn.execute("UPDATE notes SET revoked_at = 'now'")
    response = confirm(alice, candidate)
    assert (response.status_code, response.json()["error"]["code"]) == (409, "note_revoked")


def test_unknown_candidate_is_404(alice: User) -> None:
    assert confirm(alice, "cand_missing").status_code == 404
