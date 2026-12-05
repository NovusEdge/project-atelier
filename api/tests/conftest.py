import pytest

from app.config import get_settings
from app.db import get_engine


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Keep a developer's .env and shell out of every test.

    Settings reads `.env` relative to the working directory, so each test runs
    from an empty one. Tests that need a setting use `monkeypatch.setenv`.
    """
    monkeypatch.chdir(tmp_path)
    for name in ("APP_ENV", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DBOS_ENABLED", "false")
    get_settings.cache_clear()
    get_engine.cache_clear()
    yield
    get_settings.cache_clear()
    get_engine.cache_clear()


@pytest.fixture
def database(tmp_path, monkeypatch):
    """A SQLite file, so the CLI, the API's worker threads and the test see one database."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'kit.db'}")
