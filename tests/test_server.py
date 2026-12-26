"""Two real server processes start and answer in the common error shape."""

import httpx

from tests.live_server import LiveServer


def test_server_starts(live_server: LiveServer) -> None:
    for url in live_server.urls:
        response = httpx.get(f"{url}/nothing-here")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
