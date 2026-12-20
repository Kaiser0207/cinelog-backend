"""Migration 3 and the two init_db() safety changes."""
import database


class RecordingCursor:
    def __init__(self, statements):
        self.statements = statements

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, params=None):
        self.statements.append(" ".join(statement.split()))

    def fetchall(self):
        return [(1,)]


class RecordingPool:
    def __init__(self):
        self.statements = []
        self.committed = False

    def getconn(self):
        return self

    def putconn(self, conn):
        pass

    def cursor(self):
        return RecordingCursor(self.statements)

    def commit(self):
        self.committed = True

    def rollback(self):
        raise AssertionError("init_db should not roll back here")


def test_init_db_bounds_lock_waits_and_tolerates_a_concurrent_start(monkeypatch):
    pool = RecordingPool()
    monkeypatch.setattr(database, "get_pool", lambda: pool)
    database.init_db()

    assert pool.statements[0] == "SET LOCAL lock_timeout = '5s'"
    inserts = [s for s in pool.statements if s.startswith("INSERT INTO schema_migrations")]
    # Version 1 is reported as applied; the others are recorded.
    assert len(inserts) == len(database.MIGRATIONS) - 1
    assert all(s.endswith("ON CONFLICT DO NOTHING") for s in inserts)
    assert pool.committed


def test_migrations_are_ordered_and_migration_3_only_adds():
    assert [version for version, _ in database.MIGRATIONS] == [1, 2, 3, 4, 5, 6]
    statements = [s.strip() for s in database.MIGRATIONS[2][1].split(";") if s.strip()]
    for statement in statements:
        first_line = " ".join(statement.split())
        # Every statement adds a column or the new table; nothing else is allowed.
        assert first_line.startswith(("ALTER TABLE movies ADD COLUMN IF NOT EXISTS", "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS", "CREATE TABLE IF NOT EXISTS review_drafts"))
        # A new column must be nullable or the insert of an older release would fail.
        assert not (first_line.startswith("ALTER") and "NOT NULL" in first_line)


def test_schema_after_migration_3(db, app_db):
    def columns(table):
        return {
            name: (data_type, default)
            for name, data_type, default in db(
                "SELECT column_name, data_type, column_default FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s", (table,)
            )
        }

    movies, reviews, drafts = columns("movies"), columns("reviews"), columns("review_drafts")
    for name in ("title_zh", "title_en", "original_title"):
        assert movies[name] == ("text", None)
    assert movies["backdrops"] == ("jsonb", "'[]'::jsonb")
    assert movies["poster_colors"] == ("jsonb", None)
    assert reviews["color_override"] == ("text", None)
    assert reviews["preview"] == ("jsonb", None)
    assert set(drafts) == {"key", "payload", "updated_at"}
    assert db("SELECT version FROM schema_migrations ORDER BY version") == [(1,), (2,), (3,), (4,), (5,), (6,)]
    watch = columns("watch_history")
    for name in ("season_number", "episode_from", "episode_to"):
        assert watch[name] == ("integer", None)

    # Starting again changes nothing.
    applied = db("SELECT version, applied_at FROM schema_migrations ORDER BY version")
    database.init_db()
    assert db("SELECT version, applied_at FROM schema_migrations ORDER BY version") == applied
    assert db("SHOW lock_timeout") == [("0",)]


def test_migration_4_only_adds_nullable_columns_to_watch_history():
    statements = [" ".join(s.split()) for s in database.MIGRATIONS[3][1].split(";") if s.strip()]
    assert len(statements) == 3
    for statement in statements:
        assert statement.startswith("ALTER TABLE watch_history ADD COLUMN IF NOT EXISTS")
        # Older releases insert (review_id, watched_date) only.
        assert "NOT NULL" not in statement and "DEFAULT" not in statement


def test_migration_5_only_adds_and_can_run_again(db, app_db):
    statements = [" ".join(s.split()) for s in database.MIGRATIONS[4][1].split(";") if s.strip()]
    assert [statement.split("(")[0].strip() for statement in statements] == [
        "ALTER TABLE suggestions ADD COLUMN IF NOT EXISTS public_credit BOOLEAN NOT NULL DEFAULT FALSE",
        "CREATE TABLE IF NOT EXISTS watchlist",
        "CREATE TABLE IF NOT EXISTS lists",
        "CREATE TABLE IF NOT EXISTS list_items",
    ]

    # An older release inserts a suggestion without the new column.
    db("INSERT INTO suggestions (title) VALUES ('from an older release')")
    assert db("SELECT public_credit FROM suggestions") == [(False,)]
    db("INSERT INTO watchlist (tmdb_id, media_type, title) VALUES (1, 'movie', 'kept')")

    # A deploy that died after the statements ran but before the version was
    # recorded runs them again; nothing is lost and nothing fails.
    db("DELETE FROM schema_migrations WHERE version = 5")
    database.init_db()
    assert db("SELECT version FROM schema_migrations ORDER BY version") == [(1,), (2,), (3,), (4,), (5,), (6,)]
    assert db("SELECT title FROM watchlist") == [("kept",)]
    assert db("SELECT title, public_credit FROM suggestions") == [("from an older release", False)]


def test_migration_6_only_adds_list_titles_and_can_run_again(db, app_db):
    statements = [" ".join(s.split()) for s in database.MIGRATIONS[5][1].split(";") if s.strip()]
    assert [statement.split("(")[0].strip() for statement in statements] == ["CREATE TABLE IF NOT EXISTS list_titles"]

    list_id = db("INSERT INTO lists (title, sort_order) VALUES ('kept', 1) RETURNING id")[0][0]
    db("INSERT INTO list_titles (list_id, tmdb_id, media_type, title, position) VALUES (%s, 694, 'movie', 'The Shining', 0)", (list_id,))
    db("DELETE FROM schema_migrations WHERE version = 6")
    database.init_db()
    assert db("SELECT version FROM schema_migrations ORDER BY version")[-1] == (6,)
    assert db("SELECT tmdb_id, title, directors, genres, note FROM list_titles") == [(694, "The Shining", [], [], "")]
    # A list's titles go with it.
    db("DELETE FROM lists WHERE id = %s", (list_id,))
    assert db("SELECT COUNT(*) FROM list_titles") == [(0,)]
