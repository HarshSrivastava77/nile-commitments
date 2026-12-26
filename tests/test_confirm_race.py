"""I2 under real concurrency: two server processes and 20 requests at the same moment."""

from collections import Counter

import httpx
import pytest

from tests.helpers import User, count_rows, in_parallel
from tests.live_server import LiveServer

pytestmark = pytest.mark.race


def race(server: LiveServer, key_for) -> list:
    with httpx.Client(base_url=server.url, timeout=30) as client:
        candidate = User(client, "alice").candidate()

        def confirm(index: int):
            # Half of the requests go to each server process.
            with httpx.Client(base_url=server.url_for(index), timeout=30) as own:
                return User(own, "alice").post(
                    f"/candidates/{candidate}/confirm",
                    headers={"Idempotency-Key": key_for(index)},
                )

        return in_parallel(20, confirm)


def assert_single_commitment(server: LiveServer) -> None:
    for table in ("commitments", "tasks", "idempotency_keys"):
        assert count_rows(server.db_path, table) == 1, table
    assert count_rows(server.db_path, "claims") == 4


def test_same_key_race(live_server: LiveServer) -> None:
    responses = race(live_server, lambda _: "one-key")
    assert Counter(r.status_code for r in responses) == {201: 1, 200: 19}
    assert len({(r.json()["id"], r.json()["task"]["id"]) for r in responses}) == 1
    assert_single_commitment(live_server)


def test_different_key_race(live_server: LiveServer) -> None:
    responses = race(live_server, lambda index: f"key-{index}")
    assert Counter(r.status_code for r in responses) == {201: 1, 409: 19}
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "already_confirmed"
    }
    assert_single_commitment(live_server)
