"""The real server starts with two workers and answers in the common error shape."""

import httpx

from tests.live_server import LiveServer


def test_server_starts(live_server: LiveServer) -> None:
    response = httpx.get(f"{live_server.url}/nothing-here")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
