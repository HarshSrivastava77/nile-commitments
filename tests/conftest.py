"""Shared fixtures."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import store
from app.main import create_app
from tests.helpers import User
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


@pytest.fixture
def client(db_path: str) -> Iterator[TestClient]:
    """The app in-process, on a fresh database."""
    with TestClient(create_app(db_path)) as test_client:
        yield test_client


@pytest.fixture
def alice(client: TestClient) -> User:
    """A synthetic user."""
    return User(client, "alice")


@pytest.fixture
def bob(client: TestClient) -> User:
    """A second synthetic user."""
    return User(client, "bob")
