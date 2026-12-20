"""Shared fixtures.

Database-backed tests need a PostgreSQL server: set ``TEST_DATABASE_URL`` to a
connection string whose role may create databases. Every test gets its own
freshly created database, dropped afterwards, so tests never see each other's
rows and never touch the database named in the URL. Without the variable these
tests are skipped.
"""
import io
import json
import os
import uuid

import httpx
import psycopg2
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg2 import sql
from psycopg2.extensions import make_dsn

import database
import main
import ratelimit
from routers import auth, share
from services import itunes, library_cache, poster_colors, poster_store
from services import tmdb as tmdb_service


@pytest.fixture(autouse=True)
def _fresh_process_state():
    """Rate limits and caches live in module globals; start each test clean."""
    ratelimit.reset_rate_limits()
    library_cache.invalidate()
    poster_store._computed.clear()
    share._image_cache.clear()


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
        # Production runs in UTC, and some responses format timestamps in the
        # session time zone.
        run(sql.SQL("ALTER DATABASE {} SET timezone TO 'UTC'").format(sql.Identifier(name)))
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


def run_sql(url, statement, params=None):
    """Run one statement in its own transaction; return rows when there are any."""
    conn = psycopg2.connect(url)
    try:
        with conn, conn.cursor() as cur:
            cur.execute(statement, params)
            return cur.fetchall() if cur.description else None
    finally:
        conn.close()


@pytest.fixture
def db(app_db):
    """``db(statement, params)`` runs SQL against the application database."""
    return lambda statement, params=None: run_sql(app_db, statement, params)


@pytest.fixture
def add_film(db):
    """Insert a film and one review of it; returns the review id.

    ``scores`` are (emotion, pacing, acting, cinematography, soundtrack, story).
    """

    def add(
        tmdb_id,
        title="Film",
        *,
        scores=(8, 8, 8, 8, 8, 8),
        overall=None,
        watched=(),
        genres=(),
        directors=(),
        cast=(),
        text="A review.",
        media_type="movie",
        deleted=False,
        created_at=None,
        poster_path=None,
        release_date="2026-01-01",
        overview=None,
        poster_colors=None,
        palette=None,
        spotify_track_id=None,
        featured=False,
    ):
        movie_id = db(
            "INSERT INTO movies (tmdb_id, title, media_type, poster_path, release_date, overview, "
            "poster_colors, color_palette) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (tmdb_id, title, media_type, poster_path, release_date, overview,
             json.dumps(poster_colors) if poster_colors else None,
             json.dumps(palette) if palette else None),
        )[0][0]
        for index, name in enumerate(genres):
            genre_id = db(
                "INSERT INTO genres (tmdb_genre_id, name) VALUES (%s, %s) "
                "ON CONFLICT (tmdb_genre_id) DO UPDATE SET name = EXCLUDED.name RETURNING id",
                (abs(hash(name)) % 10**6, name),
            )[0][0]
            db("INSERT INTO movie_genres (movie_id, genre_id) VALUES (%s, %s)", (movie_id, genre_id))
        review_id = db(
            "INSERT INTO reviews (movie_id, review_text, emotion, pacing, acting, cinematography, "
            "soundtrack, story, overall_score, directors_info, cast_info, is_deleted, is_featured, "
            "spotify_track_id, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, NOW())) RETURNING id",
            (movie_id, text, *scores, overall,
             json.dumps([{"id": i, "name": name} for i, name in enumerate(directors)]),
             json.dumps([{"id": i, "name": name} for i, name in enumerate(cast)]),
             deleted, featured, spotify_track_id, created_at),
        )[0][0]
        for day in watched:
            db("INSERT INTO watch_history (review_id, watched_date) VALUES (%s, %s)", (review_id, day))
        library_cache.invalidate()
        return review_id

    return add


def poster_bytes(left=(200, 30, 40), right=(20, 60, 180)) -> bytes:
    """A small two-colour poster."""
    image = Image.new("RGB", (92, 138), left)
    image.paste(right, (60, 0, 92, 138))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def apple(monkeypatch):
    """Route the iTunes client to a handler the test supplies."""
    state = {"handler": lambda request: httpx.Response(500), "requests": []}
    real_client = httpx.AsyncClient

    def client(**kwargs):
        def handle(request):
            state["requests"].append(request)
            return state["handler"](request)

        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(itunes.httpx, "AsyncClient", client)
    return state


@pytest.fixture
def fake_tmdb(monkeypatch):
    """Serve film details and posters from memory instead of the network.

    Returns the dict of films by TMDB id; tests add to it.
    """
    films = {
        900: {
            "tmdb_id": 900, "title": "New Film", "title_zh": "新片", "title_en": "New Film",
            "original_title": "New Film", "poster_path": "/new.jpg", "backdrop_path": "/bd.jpg",
            "release_date": "2026-05-01", "overview": "An overview.", "runtime": 100,
            "genres": [{"id": 18, "name": "劇情"}], "backdrops": ["/b1.jpg", "/b2.jpg"],
            "cast": [{"id": 1, "name": "Actor One"}], "directors": [{"id": 2, "name": "Director One"}],
            "writers": [], "media_type": "movie", "is_anime": False, "seasons": [],
        }
    }

    async def details(tmdb_id, media_type="movie"):
        if tmdb_id not in films:
            raise RuntimeError("not found")
        return dict(films[tmdb_id])

    monkeypatch.setattr(tmdb_service, "get_media_details", details)
    monkeypatch.setattr(tmdb_service, "get_movie_details", details)
    monkeypatch.setattr(poster_colors, "_download_image_bytes", lambda url, **kwargs: poster_bytes())
    monkeypatch.setattr(
        poster_colors, "extract_palette_from_url", lambda url, **kwargs: ["#112233", "#445566", "#778899"]
    )
    return films


@pytest.fixture
def query_log(app_db, monkeypatch):
    """Count pool checkouts and SQL statements made by the application."""
    log = {"checkouts": 0, "statements": []}

    class LoggingCursor(psycopg2.extensions.cursor):
        def execute(self, query, vars=None):
            log["statements"].append(" ".join(str(query).split()))
            return super().execute(query, vars)

    pool = database.get_pool()
    checkout = pool.getconn

    def getconn(*args, **kwargs):
        conn = checkout(*args, **kwargs)
        conn.cursor_factory = LoggingCursor
        log["checkouts"] += 1
        return conn

    monkeypatch.setattr(pool, "getconn", getconn)

    def reset():
        log["checkouts"] = 0
        log["statements"].clear()

    log["reset"] = reset
    return log
