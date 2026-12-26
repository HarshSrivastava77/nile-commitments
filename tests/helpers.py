"""Small helpers so that tests read like the story they check."""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import httpx

from app import store

EXAMPLE = "I promised Priya the roadmap by 24 December. We may discuss pricing next week."
NOTED_ON = "2026-12-01"


class User:
    """One synthetic user talking to the service."""

    def __init__(self, client: httpx.Client, name: str) -> None:
        self.client = client
        self.name = name

    def request(self, method: str, url: str, headers: dict | None = None, **kwargs):
        headers = {"X-User-Id": self.name, **(headers or {})}
        return self.client.request(method, url, headers=headers, **kwargs)

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def patch(self, url: str, **kwargs):
        return self.request("PATCH", url, **kwargs)

    def add_note(self, text: str = EXAMPLE, noted_on: str = NOTED_ON) -> str:
        response = self.post("/notes", json={"text": text, "noted_on": noted_on})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def extract(self, note_id: str) -> dict:
        response = self.post(f"/notes/{note_id}/extract")
        assert response.status_code == 200, response.text
        return response.json()

    def candidate(self, text: str = EXAMPLE) -> str:
        """Store a note and return the id of its first candidate."""
        return self.extract(self.add_note(text))["candidates"][0]["id"]

    def confirm(self, candidate_id: str, key: str) -> dict:
        response = self.post(
            f"/candidates/{candidate_id}/confirm", headers={"Idempotency-Key": key}
        )
        assert response.status_code in (200, 201), response.text
        return response.json()

    def commitment(self, text: str = EXAMPLE) -> dict:
        """Store a note and confirm its first candidate."""
        candidate = self.candidate(text)
        return self.confirm(candidate, f"key-{candidate}")

    def brief(self, **params) -> list[dict]:
        response = self.get("/brief", params=params)
        assert response.status_code == 200, response.text
        return response.json()["lines"]

    def revoke(self, note_id: str) -> None:
        response = self.post(f"/notes/{note_id}/revoke")
        assert response.status_code == 200, response.text

    def edit(self, commitment_id: str, version: object, **fields):
        return self.patch(
            f"/commitments/{commitment_id}", headers={"If-Match": str(version)}, json=fields
        )

    def correct(self, commitment_id: str, version: int, candidate_id: str, field: str):
        return self.post(
            f"/commitments/{commitment_id}/corrections",
            headers={"If-Match": f'"{version}"'},
            json={"candidate_id": candidate_id, "field": field},
        )


def in_parallel(count: int, action: Callable[[int], object]) -> list:
    """Run action(0..count-1) in threads that all start at the same moment."""
    barrier = threading.Barrier(count, timeout=30)

    def run(index: int) -> object:
        barrier.wait()
        return action(index)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(run, range(count)))


def count_rows(db_path: str, table: str) -> int:
    """Number of rows in a table, read straight from the database."""
    with store.read_transaction(db_path) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def dump(db_path: str, *tables: str) -> dict[str, list[tuple]]:
    """The full contents of some tables, to prove that nothing changed."""
    with store.read_transaction(db_path) as conn:
        return {
            table: sorted((tuple(row) for row in conn.execute(f"SELECT * FROM {table}")), key=repr)
            for table in tables
        }
