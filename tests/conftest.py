"""Pytest configuration providing isolated temporary SQLite DB and FastAPI client."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJ_DIR = Path(__file__).resolve().parent.parent
if str(PROJ_DIR) not in sys.path:
    sys.path.insert(0, str(PROJ_DIR))

from backend.app import app  # noqa: E402
from backend.db import configure_database, init_db  # noqa: E402


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a fresh temporary SQLite database for each test."""
    db_file = tmp_path / "test_platform.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SPADP_DATABASE_URL", db_url)
    init_db(db_url)
    yield db_file
    engine = configure_database(db_url)
    engine.dispose()


@pytest.fixture()
def client(isolated_db: Path) -> TestClient:
    """FastAPI TestClient backed by the isolated test database."""
    with TestClient(app) as test_client:
        yield test_client
