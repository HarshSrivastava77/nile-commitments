"""I9: one user cannot read, confirm, edit or revoke another user's records."""

from dataclasses import dataclass

import pytest

from app import store
from tests.helpers import User, dump

TABLES = (
    "notes",
    "candidates",
    "candidate_fields",
    "commitments",
    "claims",
    "tasks",
    "idempotency_keys",
    "changes",
)


@dataclass
class Records:
    """Ids of one user's records."""

    note: str
    candidate: str
    commitment: str
    correction: str


@pytest.fixture
def alices(alice: User) -> Records:
    note = alice.add_note()
    candidate = alice.extract(note)["candidates"][0]["id"]
    commitment = alice.confirm(candidate, "shared-key")["id"]
    correction = alice.candidate("Correction: the roadmap is now due 28 December.")
    return Records(note, candidate, commitment, correction)


MADE_UP = Records("note_none", "cand_none", "com_none", "cand_none")

ATTEMPTS = {
    "read note": lambda user, r: user.get(f"/notes/{r.note}"),
    "extract note": lambda user, r: user.post(f"/notes/{r.note}/extract"),
    "revoke note": lambda user, r: user.post(f"/notes/{r.note}/revoke"),
    "confirm candidate": lambda user, r: user.post(
        f"/candidates/{r.candidate}/confirm", headers={"Idempotency-Key": "shared-key"}
    ),
    "read commitment": lambda user, r: user.get(f"/commitments/{r.commitment}"),
    "edit commitment": lambda user, r: user.edit(r.commitment, 1, item="stolen"),
    "stale edit": lambda user, r: user.edit(r.commitment, 99, item="stolen"),
    "correct commitment": lambda user, r: user.correct(r.commitment, 1, r.correction, "due_date"),
}


@pytest.mark.parametrize("attempt", ATTEMPTS)
def test_other_users_record_looks_exactly_like_a_missing_one(
    alices: Records, bob: User, db_path: str, attempt: str
) -> None:
    before = dump(db_path, *TABLES)
    theirs = ATTEMPTS[attempt](bob, alices)
    missing = ATTEMPTS[attempt](bob, MADE_UP)
    assert (theirs.status_code, missing.status_code) == (404, 404)
    assert theirs.content == missing.content
    assert dump(db_path, *TABLES) == before


def test_another_users_correction_cannot_be_applied_to_my_commitment(
    alices: Records, bob: User, db_path: str
) -> None:
    mine = bob.commitment()
    before = dump(db_path, *TABLES)
    theirs = bob.correct(mine["id"], 1, alices.correction, "due_date")
    missing = bob.correct(mine["id"], 1, "cand_none", "due_date")
    assert (theirs.status_code, theirs.content) == (404, missing.content)
    assert dump(db_path, *TABLES) == before


def test_brief_shows_only_my_commitments(alices: Records, alice: User, bob: User) -> None:
    assert bob.brief() == []
    mine = bob.commitment("I promised Sam the budget by 3 January.")
    assert [line["id"] for line in bob.brief()] == [mine["id"]]
    assert [line["id"] for line in alice.brief()] == [alices.commitment]


def test_every_record_lookup_is_scoped_to_its_user(alices: Records, db_path: str) -> None:
    """Each query is checked on its own: a later check must not be what hides a missing one."""
    lookups = {
        "get_note": (store.get_note, alices.note),
        "candidates_for_note": (store.candidates_for_note, alices.note),
        "get_candidate": (store.get_candidate, alices.candidate),
        "candidate_fields": (store.candidate_fields, alices.candidate),
        "commitment_for_candidate": (store.commitment_for_candidate, alices.candidate),
        "get_commitment": (store.get_commitment, alices.commitment),
        "get_task": (store.get_task, alices.commitment),
        "live_claims": (store.live_claims, alices.commitment),
        "get_idempotency_key": (store.get_idempotency_key, "shared-key"),
    }
    with store.read_transaction(db_path) as conn:
        for name, (lookup, record_id) in lookups.items():
            assert lookup(conn, "alice", record_id), name
            assert not lookup(conn, "bob", record_id), name
