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


def stored_quote(user: User, source: dict) -> str:
    text = user.get(f"/notes/{source['note_id']}").json()["text"]
    return text[source["start"] : source["end"]]


def test_brief_line_names_the_source_of_every_fact(alice: User) -> None:
    commitment = alice.commitment()
    alice.correct(commitment["id"], 1, alice.candidate(CORRECTION), "due_date")
    (line,) = alice.brief(date="2026-12-01")
    original = commitment["source"]["note_id"]
    assert (line["id"], line["version"], line["status"]) == (commitment["id"], 2, "confirmed")
    assert line["text"] == "You promised Priya: roadmap (due 2026-12-28, year inferred)"
    assert line["fields"]["due_date"]["source"]["quote"] == "28 December"
    assert line["fields"]["due_date"]["source"]["note_id"] != original
    assert {line["fields"][n]["source"]["note_id"] for n in ("promisor", "recipient", "item")} == {
        original
    }
    assert line["source"]["note_id"] == original
    for source in [line["source"]] + [found["source"] for found in line["fields"].values()]:
        assert stored_quote(alice, source) == source["quote"]


def test_brief_is_empty_until_something_is_confirmed(alice: User) -> None:
    alice.extract(alice.add_note())
    assert alice.brief() == []


def test_unknown_field_has_no_source_in_the_brief(alice: User) -> None:
    alice.commitment("I'll send Sam the deck.")
    (line,) = alice.brief()
    assert line["timing"] == "no_due_date"
    assert line["text"] == "You promised Sam: deck (due date unknown)"
    assert line["fields"]["due_date"] == {
        "value": None,
        "status": "unknown",
        "inferred": False,
        "source": None,
    }


def test_drafting_or_sending_is_never_reported_as_done(alice: User) -> None:
    alice.commitment()
    result = alice.extract(alice.add_note("I drafted the roadmap. I sent Priya the roadmap."))
    assert result["candidates"] == []
    (line,) = alice.brief()
    assert (line["status"], line["task"]["status"]) == ("confirmed", "open")


@pytest.mark.parametrize(
    ("day", "timing"),
    [("2026-12-23", "upcoming"), ("2026-12-24", "due_today"), ("2026-12-25", "past_due")],
)
def test_date_parameter_changes_only_the_timing(alice: User, day: str, timing: str) -> None:
    alice.commitment()
    (line,) = alice.brief(date=day)
    assert line["timing"] == timing


@pytest.mark.parametrize("day", ["tomorrow", "2026-02-31", "", "20261224"])
def test_bad_brief_date_is_422(alice: User, day: str) -> None:
    assert alice.get("/brief", params={"date": day}).status_code == 422
