"""Shared fixtures.

Database-backed tests need a PostgreSQL server: set ``TEST_DATABASE_URL`` to a
connection string whose role may create databases. Every test gets its own
freshly created database, dropped afterwards, so tests never see each other's
rows and never touch the database named in the URL. Without the variable these
tests are skipped.
"""
import os
import uuid

import psycopg2
import pytest
from fastapi.testclient import TestClient
from psycopg2 import sql
from psycopg2.extensions import make_dsn

import database
import main
from routers import auth


@pytest.fixture
def make_database():
    """Factory returning the connection string of a new, empty database."""
    server_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not server_url:
        pytest.skip("TEST_DATABASE_URL is not set")

    def run(statement: sql.Composed) -> None:
        conn = psycopg2.connect(server_url, connect_timeout=10)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(statement)
        finally:
            conn.close()

    created: list[str] = []

    def create() -> str:
        name = f"t_cinelog_{uuid.uuid4().hex[:16]}"
        run(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        created.append(name)
        return make_dsn(server_url, dbname=name)

    yield create
    for name in created:
        run(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def app_db(make_database, monkeypatch):
    """Point the application's pool at a new database with the full schema.

    ``database.DATABASE_URL`` is read once at import and the pool is a module
    global, so the pool is closed before the URL is swapped and again before
    the database is dropped.
    """
    url = make_database()
    database.close_pool()
    monkeypatch.setattr(database, "DATABASE_URL", url)
    database.init_db()
    yield url
    database.close_pool()


@pytest.fixture
def client():
    # Not used as a context manager: startup would run init_db() against
    # whatever DATABASE_URL the environment happens to hold.
    return TestClient(main.app)


@pytest.fixture
def admin_headers():
    return {"Authorization": f"Bearer {auth.create_admin_token()}"}
