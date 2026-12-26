"""S1: the change feed never misses a committed change and never shows one out of order."""

import base64
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import httpx
import pytest

from app import service, store
from tests.helpers import User, in_parallel
from tests.live_server import LiveServer


def feed(user: User, **params) -> dict:
    response = user.get("/changes", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def cursor(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def test_every_kind_of_change_is_listed_without_fact_values(alice: User) -> None:
    commitment = alice.commitment()
    fix = alice.candidate("Correction: the roadmap is now due 28 December.")
    alice.correct(commitment["id"], 1, fix, "due_date")
    alice.edit(commitment["id"], 2, recipient="Sam")
    alice.revoke(commitment["source"]["note_id"])

    response = alice.get("/changes")
    entries = response.json()["changes"]
    assert [(e["type"], e["entity"]) for e in entries] == [
        ("create", "note"),
        ("create", "candidate"),
        ("confirm", "commitment"),
        ("create", "note"),
        ("create", "candidate"),
        ("correct", "commitment"),
        ("create", "note"),  # the PATCH saved what was typed
        ("correct", "commitment"),
        ("revoke", "note"),
    ]
    assert entries[7]["detail"]["fields"] == ["recipient"]
    assert entries[8]["detail"]["commitments"] == [{"id": commitment["id"], "version": 4}]
    for value in ("Priya", "Sam", "roadmap", "December", "2026-12-2"):
        assert value not in str([entry["detail"] for entry in entries])


def test_pages_move_forward_and_stay_put_when_nothing_is_new(alice: User) -> None:
    for _ in range(3):
        alice.add_note()
    first = feed(alice, limit=2)
    second = feed(alice, after=first["next_cursor"], limit=2)
    assert (len(first["changes"]), first["has_more"]) == (2, True)
    assert (len(second["changes"]), second["has_more"]) == (1, False)
    empty = feed(alice, after=second["next_cursor"])
    assert (empty["changes"], empty["next_cursor"]) == ([], second["next_cursor"])


def test_feed_holds_only_my_changes(alice: User, bob: User) -> None:
    alice.add_note()
    assert feed(bob)["changes"] == []
    note = bob.add_note()
    assert [entry["entity_id"] for entry in feed(bob)["changes"]] == [note]


@pytest.mark.parametrize(
    "bad",
    ["", "abc", "1", cursor("v1:2"), cursor("v1:-1"), cursor("v1:01"), cursor("v2:0"), "djE6MA=="],
)
def test_bad_or_future_cursor_is_400(alice: User, bad: str) -> None:
    alice.add_note()  # the newest change is number 1
    response = alice.get("/changes", params={"after": bad})
    assert (response.status_code, response.json()["error"]["code"]) == (400, "bad_cursor")


@pytest.mark.parametrize("limit", ["0", "501", "ten", "-1", ""])
def test_bad_limit_is_422(alice: User, limit: str) -> None:
    assert alice.get("/changes", params={"limit": limit}).status_code == 422


def test_rejected_write_leaves_no_entry(alice: User) -> None:
    commitment = alice.commitment()
    before = feed(alice)
    assert alice.edit(commitment["id"], 9, item="deck").status_code == 412
    assert feed(alice) == before


@pytest.mark.race
def test_slow_writer_cannot_be_overtaken(db_path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Writer 1 has taken change number N but not committed. Nobody may publish N+1 yet."""
    start = service.changes(db_path, "alice", None, None)["next_cursor"]
    inserted, release = threading.Event(), threading.Event()
    append_change = store.append_change

    def slow_append(*args) -> None:
        append_change(*args)
        if not inserted.is_set():  # only the first writer pauses
            inserted.set()
            assert release.wait(timeout=30)

    monkeypatch.setattr(store, "append_change", slow_append)

    def write(text: str) -> str:
        return service.create_note(db_path, "alice", text, None)["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            slow = pool.submit(write, "slow")
            assert inserted.wait(timeout=30)
            fast = pool.submit(write, "fast")
            with pytest.raises(FutureTimeout):
                fast.result(timeout=0.5)  # writer 2 is still waiting for the lock
            # A reader is not blocked, and sees neither change.
            during = service.changes(db_path, "alice", start, None)
            assert (during["changes"], during["next_cursor"]) == ([], start)
        finally:
            release.set()
        ids = [slow.result(timeout=30), fast.result(timeout=30)]

    after = service.changes(db_path, "alice", start, None)
    assert [entry["entity_id"] for entry in after["changes"]] == ids


@pytest.mark.race
def test_polling_client_collects_every_change_in_order(live_server: LiveServer) -> None:
    done = threading.Event()

    def write(index: int) -> list[str]:
        with httpx.Client(base_url=live_server.url_for(index), timeout=30) as own:
            return [User(own, "alice").add_note(f"note {index}.{n}") for n in range(5)]

    def poll() -> list[str]:
        seen, after = [], {}
        with httpx.Client(base_url=live_server.url, timeout=30) as own:
            reader = User(own, "alice")
            while True:
                finished = done.is_set()  # read before the request, so nothing slips past
                page = feed(reader, limit=7, **after)
                seen += [entry["entity_id"] for entry in page["changes"]]
                after = {"after": page["next_cursor"]}
                if finished and not page["has_more"]:
                    return seen

    with ThreadPoolExecutor(max_workers=1) as pool:
        polling = pool.submit(poll)
        try:
            written = in_parallel(20, write)
        finally:
            done.set()
        seen = polling.result(timeout=60)

    with store.read_transaction(live_server.db_path) as conn:
        committed = [r["entity_id"] for r in store.changes_after(conn, "alice", 0, 1000)]
    assert seen == committed  # no gaps, no repeats, same order
    assert sorted(seen) == sorted(note for notes in written for note in notes)
    assert len(seen) == 100
