"""Shared fixtures."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from app import store
from tests.live_server import LiveServer


@pytest.fixture
def db_path(tmp_path: Path) -> str:
    """A fresh database file with the schema in place."""
    path = str(tmp_path / "test.db")
    store.init_db(path)
    return path


@pytest.fixture
def live_server(tmp_path: Path) -> Iterator[LiveServer]:
    """A real Uvicorn server with two worker processes."""
    with LiveServer(tmp_path, workers=2) as server:
        yield server
