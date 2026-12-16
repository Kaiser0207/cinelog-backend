import psycopg2.pool
import pytest

import database


class RecordingPool:
    closed = False

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def closeall(self):
        self.closed = True


@pytest.fixture
def recording_pool(monkeypatch):
    monkeypatch.setattr(database, "_pool", None)
    monkeypatch.setattr(database, "DATABASE_URL", "postgresql://unused.invalid/app")
    monkeypatch.setattr(psycopg2.pool, "ThreadedConnectionPool", RecordingPool)


def test_pool_connects_with_default_timeout(recording_pool, monkeypatch):
    monkeypatch.delenv("DB_CONNECT_TIMEOUT", raising=False)
    assert database.get_pool().kwargs["connect_timeout"] == 10


def test_pool_connect_timeout_is_configurable(recording_pool, monkeypatch):
    monkeypatch.setenv("DB_CONNECT_TIMEOUT", "3")
    assert database.get_pool().kwargs["connect_timeout"] == 3


def test_pool_rejects_invalid_connect_timeout(recording_pool, monkeypatch):
    monkeypatch.setenv("DB_CONNECT_TIMEOUT", "0")
    with pytest.raises(RuntimeError, match="DB_CONNECT_TIMEOUT"):
        database.get_pool()
