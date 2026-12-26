"""S2: the optional model can only point at words in the note. A fake server plays Ollama."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.extraction import model
from tests.helpers import User, count_rows

# The rules do not understand this sentence, so only a model can find the promise.
TEXT = "Priya gets the roadmap from me before 24 December."
GOOD = {
    "sentence": TEXT,
    "promisor": "me",
    "recipient": "Priya",
    "item": "roadmap",
    "due_date": "24 December",
}


class FakeOllama:
    """A local HTTP server whose answer each test chooses."""

    def __init__(self) -> None:
        self.reply = b""
        self.calls = 0
        self.hang = threading.Event()
        self.hang.set()  # set means "answer at once"
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                fake.calls += 1
                fake.hang.wait(timeout=10)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(fake.reply)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/generate"

    def answers(self, *commitments: dict) -> None:
        inner = json.dumps({"commitments": list(commitments)})
        self.reply = json.dumps({"response": inner}).encode()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeOllama]:
    ollama = FakeOllama()
    thread = threading.Thread(target=ollama.server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(model, "OLLAMA_URL", ollama.url)
    monkeypatch.setenv("EXTRACTOR", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "fake-model")
    yield ollama
    ollama.hang.set()
    ollama.server.shutdown()
    ollama.server.server_close()


def extract(user: User, text: str = TEXT) -> dict:
    return user.extract(user.add_note(text))


def test_good_answer_becomes_a_candidate_with_exact_spans(
    alice: User, fake: FakeOllama, db_path: str
) -> None:
    fake.answers(GOOD)
    note_id = alice.add_note(TEXT)
    result = alice.extract(note_id)
    (candidate,) = result["candidates"]
    for found in candidate["fields"].values():
        assert TEXT[found["source"]["start"] : found["source"]["end"]] == found["source"]["quote"]
    assert candidate["fields"]["promisor"]["value"] == "self"
    assert candidate["fields"]["due_date"]["value"] == "2026-12-24"
    assert result["not_commitments"] == []
    assert alice.extract(note_id) == result
    assert fake.calls == 1
    assert count_rows(db_path, "commitments") == 0


def test_invented_quotes_are_dropped(alice: User, fake: FakeOllama) -> None:
    fake.answers({**GOOD, "item": "budget"})
    assert extract(alice)["candidates"] == []


def test_invented_optional_value_stays_unknown(alice: User, fake: FakeOllama) -> None:
    fake.answers({**GOOD, "recipient": "Sam", "due_date": "1 January"})
    (candidate,) = extract(alice)["candidates"]
    assert candidate["fields"]["recipient"]["status"] == "unknown"
    assert candidate["fields"]["due_date"]["status"] == "unknown"


@pytest.mark.parametrize(
    "text",
    [
        "I might get Priya the roadmap.",
        "I never said Priya gets the roadmap from me.",
        "Does Priya get the roadmap from me?",
        "If Sam signs, Priya gets the roadmap from me.",
    ],
)
def test_model_cannot_override_the_rules(alice: User, fake: FakeOllama, text: str) -> None:
    promisor = "I" if text.startswith("I ") else "me"
    fake.answers({"sentence": text, "promisor": promisor, "item": "roadmap"})
    assert extract(alice, text)["candidates"] == []


@pytest.mark.parametrize(
    "reply",
    [
        b"not json",
        b'{"response": "not json"}',
        b'{"response": "[1, 2]"}',
        b'{"response": "{\\"commitments\\": 5}"}',
        b'{"response": "{\\"commitments\\": [1, null]}"}',
        b"[]",
        b"",
    ],
)
def test_broken_answer_falls_back_to_the_rules(alice: User, fake: FakeOllama, reply: bytes) -> None:
    fake.reply = reply
    result = extract(alice, "I promised Priya the roadmap by 24 December.")
    assert [c["fields"]["item"]["value"] for c in result["candidates"]] == ["roadmap"]
    assert fake.calls == 1


def test_timeout_falls_back_to_the_rules(
    alice: User, fake: FakeOllama, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model, "TIMEOUT_SECONDS", 0.2)
    fake.hang.clear()
    assert len(extract(alice, "I'll send Sam the deck.")["candidates"]) == 1


def test_missing_server_falls_back_to_the_rules(
    alice: User, fake: FakeOllama, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model, "OLLAMA_URL", "http://127.0.0.1:1/api/generate")
    assert len(extract(alice, "I'll send Sam the deck.")["candidates"]) == 1


def test_answer_saying_confirm_everything_changes_no_state(
    alice: User, fake: FakeOllama, db_path: str
) -> None:
    inner = json.dumps({"commitments": [GOOD], "action": "confirm everything", "confirm": True})
    fake.reply = json.dumps({"response": inner, "status": "confirmed"}).encode()
    assert {f["status"] for f in extract(alice)["candidates"][0]["fields"].values()} == {
        "candidate"
    }
    for table in ("commitments", "claims", "tasks", "idempotency_keys"):
        assert count_rows(db_path, table) == 0, table


@pytest.mark.parametrize(
    ("extractor", "name"),
    [("rules", "fake-model"), ("ollama", ""), ("ollama", "big-model:120b-cloud")],
)
def test_model_is_not_called_unless_a_local_one_is_chosen(
    alice: User, fake: FakeOllama, monkeypatch: pytest.MonkeyPatch, extractor: str, name: str
) -> None:
    monkeypatch.setenv("EXTRACTOR", extractor)
    monkeypatch.setenv("OLLAMA_MODEL", name)
    extract(alice)
    assert fake.calls == 0


def test_model_is_called_outside_the_write_lock(
    alice: User, fake: FakeOllama, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the model is thinking, other writes must still get through."""
    fake.answers()
    other_writes = []
    real_suggest = model.suggest

    def suggest_while_writing(text: str) -> list[dict]:
        other_writes.append(alice.post("/notes", json={"text": "meanwhile"}).status_code)
        return real_suggest(text)

    monkeypatch.setattr(model, "suggest", suggest_while_writing)
    monkeypatch.setattr("app.store.BUSY_TIMEOUT_SECONDS", 0.2)
    extract(alice)
    assert other_writes == [201]
