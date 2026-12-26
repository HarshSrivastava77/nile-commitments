"""E7, I5: what rested on a revoked note is gone from the very next read."""

import httpx
import pytest

from tests.helpers import User, count_rows, in_parallel
from tests.live_server import LiveServer


def story(alice: User) -> dict:
    """Note A says 24 December, note B corrects to 28, note C corrects to 30."""
    commitment = alice.commitment()
    notes = {"a": commitment["source"]["note_id"]}
    for version, (name, day) in enumerate([("b", "28"), ("c", "30")], start=1):
        notes[name] = alice.add_note(f"Correction: the roadmap is now due {day} December.")
        candidate = alice.extract(notes[name])["candidates"][0]["id"]
        assert alice.correct(commitment["id"], version, candidate, "due_date").status_code == 200
    return {"id": commitment["id"], **notes}


def due(alice: User) -> str:
    (line,) = alice.brief()
    return line["fields"]["due_date"]["value"]


def test_revoking_corrections_falls_back_one_step_at_a_time(alice: User) -> None:
    ids = story(alice)
    assert due(alice) == "2026-12-30"
    alice.revoke(ids["c"])
    assert due(alice) == "2026-12-28"
    alice.revoke(ids["b"])
    assert due(alice) == "2026-12-24"


def test_revoking_the_original_removes_the_line_though_a_correction_lives(alice: User) -> None:
    ids = story(alice)
    alice.revoke(ids["c"])
    alice.revoke(ids["a"])
    response = alice.get("/brief")
    assert response.json()["lines"] == []
    for trace in ("Priya", "roadmap", "2026-12-28", ids["id"]):
        assert trace not in response.text


def test_revoked_commitment_reads_as_unknown(alice: User) -> None:
    commitment = alice.commitment()
    alice.revoke(commitment["source"]["note_id"])
    view = alice.get(f"/commitments/{commitment['id']}").json()
    assert (view["status"], view["source"], view["version"]) == ("unknown", None, 2)
    assert {found["value"] for found in view["fields"].values()} == {None}
    assert {found["source"] for found in view["fields"].values()} == {None}
    assert view["task"]["title"] == "Follow up"


def test_replaying_the_key_after_revoke_shows_no_facts(alice: User) -> None:
    candidate = alice.candidate()
    first = alice.confirm(candidate, "key-1")
    alice.revoke(first["source"]["note_id"])
    again = alice.confirm(candidate, "key-1")
    assert (again["id"], again["status"]) == (first["id"], "unknown")
    assert {found["value"] for found in again["fields"].values()} == {None}


def test_revoke_twice_records_one_change(alice: User, db_path: str) -> None:
    note_id = alice.commitment()["source"]["note_id"]
    first = alice.post(f"/notes/{note_id}/revoke")
    before = count_rows(db_path, "changes")
    second = alice.post(f"/notes/{note_id}/revoke")
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json() == second.json()
    assert count_rows(db_path, "changes") == before


def test_nothing_new_can_come_from_a_revoked_note(alice: User) -> None:
    commitment = alice.commitment()
    promise_note = alice.add_note("I promised Sam the budget by 3 January.")
    promise = alice.extract(promise_note)["candidates"][0]["id"]
    fix_note = alice.add_note("Correction: the roadmap is now due 28 December.")
    fix = alice.extract(fix_note)["candidates"][0]["id"]
    alice.revoke(promise_note)
    alice.revoke(fix_note)

    refused = [
        alice.post(f"/candidates/{promise}/confirm", headers={"Idempotency-Key": "k"}),
        alice.correct(commitment["id"], 1, fix, "due_date"),
        alice.post(f"/notes/{promise_note}/extract"),
    ]
    assert [(r.status_code, r.json()["error"]["code"]) for r in refused] == [
        (409, "note_revoked")
    ] * 3


@pytest.mark.parametrize("revoked", ["a", "c"])
def test_revoke_makes_an_older_view_stale(alice: User, revoked: str) -> None:
    ids = story(alice)
    alice.revoke(ids[revoked])
    response = alice.edit(ids["id"], 3, item="deck")
    assert response.status_code == (409 if revoked == "a" else 412)


def test_revoking_an_edit_note_brings_back_the_earlier_value(alice: User) -> None:
    commitment = alice.commitment()
    edited = alice.edit(commitment["id"], 1, due_date="2026-12-31").json()
    alice.revoke(edited["fields"]["due_date"]["source"]["note_id"])
    (line,) = alice.brief()
    assert line["fields"]["due_date"] == commitment["fields"]["due_date"]
    assert line["version"] == 3


@pytest.mark.race
def test_revoke_racing_with_confirm_and_edit_leaves_nothing_visible(
    live_server: LiveServer,
) -> None:
    with httpx.Client(base_url=live_server.url, timeout=30) as client:
        alice = User(client, "alice")
        for round_number in range(10):
            note_id = alice.add_note()
            candidate = alice.extract(note_id)["candidates"][0]["id"]
            existing = alice.commitment()
            existing_note = existing["source"]["note_id"]
            actions = [
                ("POST", f"/candidates/{candidate}/confirm", {"Idempotency-Key": candidate}, None),
                ("POST", f"/notes/{note_id}/revoke", {}, None),
                ("PATCH", f"/commitments/{existing['id']}", {"If-Match": "1"}, {"item": "deck"}),
                ("POST", f"/notes/{existing_note}/revoke", {}, None),
            ]

            def act(index: int, actions=actions):
                method, url, headers, body = actions[index]
                with httpx.Client(base_url=live_server.url_for(index), timeout=30) as own:
                    return User(own, "alice").request(method, url, headers=headers, json=body)

            confirmed, revoked, edited, revoked_too = in_parallel(4, act)
            assert revoked.status_code == revoked_too.status_code == 200
            assert confirmed.status_code in (201, 409), confirmed.text
            assert edited.status_code in (200, 409), edited.text
            assert alice.brief() == [], f"round {round_number}"
