import os
from contextlib import contextmanager

import psycopg2
import psycopg2.pool
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

_pool: psycopg2.pool.ThreadedConnectionPool | None = None


def get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Return the global connection pool, creating it if needed."""
    global _pool
    if _pool is None or _pool.closed:
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=5,
            maxconn=10,
            dsn=DATABASE_URL,
        )
    return _pool


def get_db():
    """Yield a connection from the pool. Auto-commits on success, rolls back on error."""
    pool = get_pool()
    max_retries = 3
    conn = None
    
    for _ in range(max_retries):
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            break
        except (psycopg2.OperationalError, psycopg2.InterfaceError, psycopg2.DatabaseError):
            # Connection is dead, throw it away
            pool.putconn(conn, close=True)
            conn = None

    if conn is None:
        raise Exception("Failed to get a valid database connection from pool.")

    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


@contextmanager
def db_conn():
    """Context-manager form of get_db() with identical commit/rollback/return
    semantics, so handlers can write:

        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(...)

    instead of the manual ``next(get_db())`` + try/except/StopIteration dance.
    A raised exception (including HTTPException) rolls back and propagates.
    """
    pool = get_pool()
    conn = pool.getconn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS movies (
    id SERIAL PRIMARY KEY,
    tmdb_id INTEGER UNIQUE NOT NULL,
    title TEXT NOT NULL,
    runtime INTEGER,
    backdrop_path TEXT,
    poster_path TEXT,
    release_date TEXT,
    overview TEXT
);

CREATE TABLE IF NOT EXISTS genres (
    id SERIAL PRIMARY KEY,
    tmdb_genre_id INTEGER UNIQUE NOT NULL,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS movie_genres (
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES genres(id) ON DELETE CASCADE,
    PRIMARY KEY (movie_id, genre_id)
);

CREATE TABLE IF NOT EXISTS reviews (
    id SERIAL PRIMARY KEY,
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    review_text TEXT,
    review_font TEXT DEFAULT 'Outfit',
    spotify_track_id TEXT,
    spotify_track_name TEXT,
    spotify_artist_name TEXT,
    emotion REAL,
    pacing REAL,
    acting REAL,
    cinematography REAL,
    soundtrack REAL,
    is_deleted BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS watch_history (
    id SERIAL PRIMARY KEY,
    review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    watched_date DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_passkeys (
    id SERIAL PRIMARY KEY,
    credential_id TEXT UNIQUE NOT NULL,
    public_key TEXT NOT NULL,
    sign_count INTEGER NOT NULL DEFAULT 0,
    device_name TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS auth_challenges (
    challenge TEXT PRIMARY KEY,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS episode_scores (
    id SERIAL PRIMARY KEY,
    review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    season_number INTEGER NOT NULL,
    episode_number INTEGER NOT NULL,
    score REAL,
    note TEXT,
    UNIQUE (review_id, season_number, episode_number)
);

CREATE TABLE IF NOT EXISTS ai_usage_logs (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    feature       TEXT NOT NULL,
    query_preview TEXT,
    prompt_tokens INT NOT NULL DEFAULT 0,
    completion_tokens INT NOT NULL DEFAULT 0,
    total_tokens  INT NOT NULL DEFAULT 0,
    model         TEXT NOT NULL,
    success       BOOLEAN NOT NULL DEFAULT TRUE,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS suggestions (
    id SERIAL PRIMARY KEY,
    tmdb_id INTEGER,
    title TEXT NOT NULL,
    media_type TEXT DEFAULT 'movie',
    poster_path TEXT,
    note TEXT,
    submitter_name TEXT,
    submitter_ip TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS review_reactions (
    id SERIAL PRIMARY KEY,
    review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    emoji TEXT NOT NULL,
    client_id TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (review_id, client_id)
);
"""


def init_db():
    """Create all tables if they do not exist."""
    pool = get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_TABLES_SQL)
            
            # Add missing columns safely
            alter_statements = [
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS cast_info JSONB DEFAULT '[]';",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS ai_recommendation TEXT;",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS custom_backdrop_url TEXT;",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS ai_related_movies JSONB DEFAULT '[]';",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS directors_info JSONB DEFAULT '[]';",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS writers_info JSONB DEFAULT '[]';",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS is_featured BOOLEAN DEFAULT FALSE;",
                # Phase 1: 6th rating dimension (story) + TV/anime support
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS story REAL;",
                "ALTER TABLE movies ADD COLUMN IF NOT EXISTS media_type TEXT DEFAULT 'movie';",
                "ALTER TABLE movies ADD COLUMN IF NOT EXISTS is_anime BOOLEAN DEFAULT FALSE;",
                "ALTER TABLE movies ADD COLUMN IF NOT EXISTS number_of_seasons INTEGER;",
                "ALTER TABLE movies ADD COLUMN IF NOT EXISTS number_of_episodes INTEGER;",
                # Per-season episode counts snapshot, so the detail page can draw
                # a full IMDb-style grid (incl. unrated episodes as blanks).
                "ALTER TABLE movies ADD COLUMN IF NOT EXISTS seasons JSONB DEFAULT '[]';",
                # Series/anime use a single manual overall score (no 6-dim) plus
                # per-season review text + soundtrack blocks.
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS overall_score REAL;",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS season_reviews JSONB DEFAULT '[]';",
                # Phase 2: dominant-color palette extracted from the TMDB backdrop.
                "ALTER TABLE movies ADD COLUMN IF NOT EXISTS color_palette JSONB DEFAULT NULL;",
            ]
            for stmt in alter_statements:
                try:
                    cur.execute(stmt)
                except Exception:
                    pass
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


async def insert_ai_usage_log(
    feature: str,
    query_preview: str,
    model: str,
    success: bool,
    error_message: str | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0
):
    import asyncio
    def _insert():
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO ai_usage_logs (
                        feature, query_preview, model, success, error_message,
                        prompt_tokens, completion_tokens, total_tokens
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (feature, query_preview, model, success, error_message, prompt_tokens, completion_tokens, total_tokens)
                )
            next(db_gen, None)
        except StopIteration:
            pass
        except Exception as e:
            try:
                next(db_gen, None)
            except Exception:
                pass
            print(f"Failed to insert ai_usage_log: {e}")
    await asyncio.to_thread(_insert)
