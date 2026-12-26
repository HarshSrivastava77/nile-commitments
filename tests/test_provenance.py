"""I3, I4, I6: every fact names its source, and a correction supersedes one field only."""

import pytest

from tests.helpers import EXAMPLE, User, dump

CORRECTION = "Correction: Priya's roadmap is now due 28 December."


def test_correction_replaces_one_field(alice: User) -> None:
    before = alice.commitment()
    original_note = before["source"]["note_id"]
    correction = alice.candidate(CORRECTION)
    after = alice.correct(before["id"], 1, correction, "due_date").json()

    assert after["version"] == 2
    due = after["fields"]["due_date"]
    assert (due["value"], due["source"]["quote"]) == ("2026-12-28", "28 December")
    assert due["source"]["note_id"] != original_note
    for name in ("promisor", "recipient", "item"):
        assert after["fields"][name] == before["fields"][name]
        assert after["fields"][name]["source"]["note_id"] == original_note
    assert after["source"] == before["source"]
    assert alice.get(f"/notes/{original_note}").json()["text"] == EXAMPLE


def test_stale_correction_is_412(alice: User, db_path: str) -> None:
    commitment = alice.commitment()
    correction = alice.candidate(CORRECTION)
    alice.edit(commitment["id"], 1, item="deck")
    before = dump(db_path, "commitments", "claims", "notes", "changes")
    assert alice.correct(commitment["id"], 1, correction, "due_date").status_code == 412
    assert dump(db_path, "commitments", "claims", "notes", "changes") == before


def test_correction_from_an_earlier_note_is_refused(alice: User, db_path: str) -> None:
    correction = alice.candidate(CORRECTION)
    commitment = alice.commitment()
    before = dump(db_path, "commitments", "claims")
    response = alice.correct(commitment["id"], 1, correction, "due_date")
    assert (response.status_code, response.json()["error"]["code"]) == (422, "not_a_later_note")
    assert dump(db_path, "commitments", "claims") == before


@pytest.mark.parametrize(
    ("text", "field", "code"),
    [
        (CORRECTION, "item", "field_not_in_candidate"),
        (CORRECTION, "status", "field_not_in_candidate"),
        ("I promised Sam the budget by 3 January.", "due_date", "not_a_correction"),
    ],
)
def test_only_the_named_field_of_a_correction_applies(
    alice: User, text: str, field: str, code: str
) -> None:
    commitment = alice.commitment()
    response = alice.correct(commitment["id"], 1, alice.candidate(text), field)
    assert (response.status_code, response.json()["error"]["code"]) == (422, code)
    assert alice.get(f"/commitments/{commitment['id']}").json() == commitment


def test_every_confirmed_field_quotes_its_note(alice: User) -> None:
    commitment = alice.commitment()
    correction = alice.candidate(CORRECTION)
    alice.correct(commitment["id"], 1, correction, "due_date")
    alice.edit(commitment["id"], 2, item="pricing deck")
    current = alice.get(f"/commitments/{commitment['id']}").json()
    for source in [current["source"]] + [f["source"] for f in current["fields"].values()]:
        text = alice.get(f"/notes/{source['note_id']}").json()["text"]
        assert text[source["start"] : source["end"]] == source["quote"]
