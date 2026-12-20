import os
import logging
import threading
from contextlib import contextmanager

import psycopg2
import psycopg2.pool
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()
logger = logging.getLogger(__name__)


def _pool_size(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value < 1:
        raise RuntimeError(f"{name} must be at least 1")
    return value


def get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Return the global connection pool, creating it if needed."""
    global _pool
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    if _pool is None or _pool.closed:
        with _pool_lock:
            if _pool is None or _pool.closed:
                minconn = _pool_size("DB_POOL_MIN", 1)
                maxconn = _pool_size("DB_POOL_MAX", 10)
                if minconn > maxconn:
                    raise RuntimeError("DB_POOL_MIN cannot exceed DB_POOL_MAX")
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=minconn,
                    maxconn=maxconn,
                    dsn=DATABASE_URL,
                    # Without a limit libpq waits out the kernel's TCP retries
                    # (minutes) when the database host silently drops packets,
                    # and startup hangs with the port still closed.
                    connect_timeout=_pool_size("DB_CONNECT_TIMEOUT", 10),
                )
    return _pool


def close_pool() -> None:
    """Close all pooled connections during application shutdown."""
    global _pool
    with _pool_lock:
        if _pool is not None and not _pool.closed:
            _pool.closeall()
        _pool = None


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
    tldr_summary TEXT,
    tldr_generated_at TIMESTAMPTZ,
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


# Ordered, transactional schema migrations.  ``IF NOT EXISTS`` makes version 1
# safe for databases previously upgraded by the old startup ALTER loop; the
# schema_migrations row then prevents needless work on future boots.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS cast_info JSONB DEFAULT '[]';
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS ai_recommendation TEXT;
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS custom_backdrop_url TEXT;
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS ai_related_movies JSONB DEFAULT '[]';
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS directors_info JSONB DEFAULT '[]';
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS writers_info JSONB DEFAULT '[]';
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS is_featured BOOLEAN DEFAULT FALSE;
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS story REAL;
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS media_type TEXT DEFAULT 'movie';
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS is_anime BOOLEAN DEFAULT FALSE;
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS number_of_seasons INTEGER;
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS number_of_episodes INTEGER;
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS seasons JSONB DEFAULT '[]';
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS overall_score REAL;
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS season_reviews JSONB DEFAULT '[]';
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS color_palette JSONB DEFAULT NULL;
        CREATE INDEX IF NOT EXISTS idx_reviews_public_created
            ON reviews (is_deleted, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_reviews_featured_public
            ON reviews (created_at DESC) WHERE is_featured = TRUE AND is_deleted = FALSE;
        CREATE INDEX IF NOT EXISTS idx_watch_history_review_date
            ON watch_history (review_id, watched_date DESC);
        CREATE INDEX IF NOT EXISTS idx_review_reactions_review
            ON review_reactions (review_id);
        CREATE INDEX IF NOT EXISTS idx_auth_challenges_expiry
            ON auth_challenges (expires_at);
        CREATE INDEX IF NOT EXISTS idx_suggestions_status_created
            ON suggestions (status, created_at DESC);
        """,
    ),
    (
        2,
        """
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS tldr_summary TEXT;
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS tldr_generated_at TIMESTAMPTZ;
        """,
    ),
    (
        # Additive only: older application versions keep working against it.
        3,
        """
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS title_zh TEXT;
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS title_en TEXT;
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS original_title TEXT;
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS backdrops JSONB DEFAULT '[]';
        ALTER TABLE movies ADD COLUMN IF NOT EXISTS poster_colors JSONB;
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS color_override TEXT;
        ALTER TABLE reviews ADD COLUMN IF NOT EXISTS preview JSONB;
        CREATE TABLE IF NOT EXISTS review_drafts (
            key TEXT PRIMARY KEY,
            payload JSONB NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """,
    ),
    (
        # Additive only. Which episodes of a series a watch covered: one row is
        # one day, one season, one unbroken run of episodes. NULL for films and
        # for series watches recorded before this existed.
        4,
        """
        ALTER TABLE watch_history ADD COLUMN IF NOT EXISTS season_number INTEGER;
        ALTER TABLE watch_history ADD COLUMN IF NOT EXISTS episode_from INTEGER;
        ALTER TABLE watch_history ADD COLUMN IF NOT EXISTS episode_to INTEGER;
        """,
    ),
    (
        # Additive only. The watchlist holds one row per title that is not
        # logged yet; lists are ordered picks of reviews. An older release
        # inserts suggestions without public_credit, hence its default, and
        # deletes them without knowing the watchlist, hence SET NULL rather
        # than a foreign key that would refuse the delete.
        5,
        """
        ALTER TABLE suggestions ADD COLUMN IF NOT EXISTS public_credit BOOLEAN NOT NULL DEFAULT FALSE;
        CREATE TABLE IF NOT EXISTS watchlist (
            id SERIAL PRIMARY KEY,
            tmdb_id INTEGER NOT NULL,
            media_type TEXT NOT NULL,
            title TEXT NOT NULL,
            title_zh TEXT,
            title_en TEXT,
            original_title TEXT,
            poster_path TEXT,
            release_year INTEGER,
            directors JSONB NOT NULL DEFAULT '[]',
            overview TEXT,
            note TEXT,
            suggestion_id INTEGER REFERENCES suggestions(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (tmdb_id, media_type)
        );
        CREATE TABLE IF NOT EXISTS lists (
            id SERIAL PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS list_items (
            list_id INTEGER NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
            review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (list_id, review_id)
        );
        """,
    ),
    (
        # Additive only. Titles on a list that are not in the library: what
        # TMDB said about each when it was put on the list, and the colours of
        # its poster, so the public page never waits on TMDB. Positions share
        # one sequence with list_items. A title that is logged later is read
        # as its review (routers/lists.py) until the list is saved again.
        6,
        """
        CREATE TABLE IF NOT EXISTS list_titles (
            list_id INTEGER NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
            tmdb_id INTEGER NOT NULL,
            media_type TEXT NOT NULL,
            title TEXT NOT NULL,
            title_zh TEXT,
            title_en TEXT,
            original_title TEXT,
            poster_path TEXT,
            backdrop_path TEXT,
            release_year INTEGER,
            directors JSONB NOT NULL DEFAULT '[]',
            genres JSONB NOT NULL DEFAULT '[]',
            poster_colors JSONB,
            position INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (list_id, tmdb_id, media_type)
        );
        """,
    ),
)


def init_db():
    """Create base tables and apply every pending migration atomically."""
    pool = get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            # Fail the deploy quickly instead of queueing behind a long-held
            # lock while every request to the table piles up behind this DDL.
            cur.execute("SET LOCAL lock_timeout = '5s'")
            cur.execute(CREATE_TABLES_SQL)
            cur.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
            )
            cur.execute("SELECT version FROM schema_migrations")
            applied = {row[0] for row in cur.fetchall()}
            for version, sql in MIGRATIONS:
                if version in applied:
                    continue
                cur.execute(sql)
                cur.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s) "
                    "ON CONFLICT DO NOTHING",
                    (version,),
                )
                logger.info("Applied database migration version=%s", version)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def database_ready() -> bool:
    """Return whether the database can serve a trivial query."""
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone() == (1,)
    except Exception:
        logger.warning("Database readiness check failed", exc_info=True)
        return False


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
        try:
            with db_conn() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO ai_usage_logs (
                        feature, query_preview, model, success, error_message,
                        prompt_tokens, completion_tokens, total_tokens
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (feature, query_preview, model, success, error_message, prompt_tokens, completion_tokens, total_tokens)
                )
        except Exception:
            logger.warning("Failed to insert AI usage log", exc_info=True)
    await asyncio.to_thread(_insert)
