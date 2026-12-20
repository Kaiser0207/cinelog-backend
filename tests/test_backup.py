"""Export endpoint and restore script, exercised against a real PostgreSQL."""
import copy
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import psycopg2
import pytest

import database
import main
from conftest import run_sql
from scripts import restore_export
from services import backup, poster_colors

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTENT_TABLES = {
    "movies",
    "genres",
    "movie_genres",
    "reviews",
    "watch_history",
    "episode_scores",
    "suggestions",
    "review_reactions",
    "review_drafts",
    "watchlist",
    "lists",
    "list_items",
    "list_titles",
    "schema_migrations",
}
REVIEW_TEXT = "第一幕很慢，但結尾值得 🎬✨\n「引號」與 'quotes' \\ 反斜線"


def seed_edge_cases(url):
    """Rows covering every column type and the awkward values of each."""
    run_sql(
        url,
        """
        INSERT INTO movies (id, tmdb_id, title, runtime, release_date, overview,
                            media_type, is_anime, seasons, color_palette) VALUES
          (3, 101, '千與千尋', 125, '2001-07-20', '少女誤入神靈世界 🐉', 'movie', TRUE,
           '[]', '{"dominant": [12, 34, 56], "weights": [0.5, 0.25], "nested": {"k": null}}'),
          (4, 102, 'Severance', NULL, NULL, NULL, 'tv', FALSE,
           '[{"season_number": 1, "name": "第一季", "episode_count": 9, "air_date": null}]', NULL),
          (9, 103, 'Null Palette', 90, '2020', '', 'movie', FALSE, '[]', 'null');

        INSERT INTO genres (id, tmdb_genre_id, name) VALUES (1, 16, '動畫'), (2, 18, '劇情');
        INSERT INTO movie_genres (movie_id, genre_id) VALUES (3, 1), (3, 2), (4, 2);

        INSERT INTO reviews (id, movie_id, review_text, emotion, pacing, acting,
                             cinematography, soundtrack, story, overall_score,
                             cast_info, ai_related_movies, directors_info, writers_info,
                             season_reviews, is_featured, is_deleted,
                             tldr_summary, tldr_generated_at, created_at, updated_at) VALUES
          (5, 3, %(text)s, 9.4, 8.9, 7.25, 10, 3.14159274, NULL, NULL,
           '[{"id": 1, "name": "柊瑠美", "profile_path": null, "order": 0}]', '[]',
           '{"name": "宮崎駿"}', '[]', '[]', TRUE, FALSE,
           '一句話總結', '2026-03-01 23:59:59.123456+08', '2026-01-02 03:04:05.000001+00',
           '2026-01-02 03:04:05.999999-05'),
          (6, 4, NULL, NULL, NULL, NULL, NULL, NULL, 1e-10, 8.9,
           '[]', '[{"tmdb_id": 7, "score": 8.5}]', '[]', '[]',
           '[{"season_number": 1, "review_text": "冷冽", "scores": {"emotion": 8.9}}]',
           FALSE, TRUE, NULL, NULL, '2026-06-30 12:00:00+00', '2026-06-30 12:00:00+00');

        INSERT INTO watch_history (id, review_id, watched_date) VALUES
          (2, 5, '2024-02-29'), (3, 5, '2026-12-31'), (8, 5, '2019-01-01'), (9, 6, '2025-07-04');
        INSERT INTO episode_scores (id, review_id, season_number, episode_number, score, note) VALUES
          (1, 6, 1, 1, 8.9, '開場 😶'), (2, 6, 1, 2, NULL, NULL);
        INSERT INTO suggestions (id, tmdb_id, title, note, submitter_name, submitter_ip, status) VALUES
          (4, 27205, '全面啟動', '拜託看這部 🙏', '訪客', '203.0.113.9', 'new'),
          (5, NULL, 'No TMDB id', NULL, NULL, NULL, 'dismissed');
        INSERT INTO review_reactions (id, review_id, emoji, client_id) VALUES
          (1, 5, '😍', 'client-a'), (2, 5, '💩', 'client-b');

        INSERT INTO admin_passkeys (credential_id, public_key, device_name)
          VALUES ('cred-1', 'secret-key-material', 'phone');
        INSERT INTO auth_challenges (challenge, expires_at)
          VALUES ('pending-challenge', NOW() + INTERVAL '2 minutes');
        INSERT INTO ai_usage_logs (feature, model) VALUES ('tldr', 'model-x');
        """,
        {"text": REVIEW_TEXT},
    )


def export(client, admin_headers):
    response = client.get("/api/admin/export", headers=admin_headers)
    assert response.status_code == 200
    return response


def use_database(monkeypatch, url):
    database.close_pool()
    monkeypatch.setattr(database, "DATABASE_URL", url)


def public_tables(url):
    return {
        row[0]
        for row in run_sql(
            url,
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'",
        )
    }


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer not-a-token"}])
def test_export_requires_admin(client, headers):
    assert client.get("/api/admin/export", headers=headers).status_code == 403


def test_export_envelope_and_table_selection(app_db, client, admin_headers):
    seed_edge_cases(app_db)
    response = export(client, admin_headers)
    payload = response.json()

    assert re.fullmatch(
        r'attachment; filename="cinerooms-backup-\d{8}-\d{4}\.json"',
        response.headers["content-disposition"],
    )
    assert response.headers["content-type"] == "application/json"
    # Non-ASCII text is written as-is rather than as \u escapes.
    assert "千與千尋" in response.content.decode("utf-8")
    assert "🎬" in response.content.decode("utf-8")

    assert payload["format_version"] == 1
    assert payload["app_version"] == main.APP_VERSION
    assert payload["server_version"]
    exported_at = datetime.fromisoformat(payload["exported_at"])
    assert exported_at.utcoffset() == timedelta(0)
    assert exported_at.strftime("%Y%m%d-%H%M") in response.headers["content-disposition"]

    tables = payload["tables"]
    assert set(tables) == CONTENT_TABLES
    assert set(tables) == public_tables(app_db) - backup.EXCLUDED_TABLES
    assert "secret-key-material" not in response.text
    assert "pending-challenge" not in response.text

    for name, table in tables.items():
        assert table["count"] == len(table["rows"])
        assert table["count"] == run_sql(app_db, f"SELECT COUNT(*) FROM {name}")[0][0]
    counts = {name: table["count"] for name, table in tables.items()}
    assert counts == {
        "movies": 3,
        "genres": 2,
        "movie_genres": 3,
        "reviews": 2,
        "watch_history": 4,
        "episode_scores": 2,
        "suggestions": 2,
        "review_reactions": 2,
        "review_drafts": 0,
        "watchlist": 0,
        "lists": 0,
        "list_items": 0,
        "list_titles": 0,
        "schema_migrations": len(database.MIGRATIONS),
    }


def test_export_columns_values_and_order(app_db, client, admin_headers):
    seed_edge_cases(app_db)
    tables = export(client, admin_headers).json()["tables"]

    expected_columns = run_sql(
        app_db,
        "SELECT column_name, data_type, udt_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'reviews' ORDER BY ordinal_position",
    )
    assert tables["reviews"]["columns"] == [
        {"name": name, "data_type": data_type, "udt_name": udt_name}
        for name, data_type, udt_name in expected_columns
    ]
    assert tables["movies"]["columns"][0] == {"name": "id", "data_type": "integer", "udt_name": "int4"}
    types = {column["name"]: column["udt_name"] for column in tables["reviews"]["columns"]}
    assert (types["emotion"], types["cast_info"], types["created_at"]) == ("float4", "jsonb", "timestamptz")

    assert [row["id"] for row in tables["movies"]["rows"]] == [3, 4, 9]
    assert [row["id"] for row in tables["watch_history"]["rows"]] == [2, 3, 8, 9]
    assert [(row["movie_id"], row["genre_id"]) for row in tables["movie_genres"]["rows"]] == [
        (3, 1),
        (3, 2),
        (4, 2),
    ]

    kept, deleted = tables["reviews"]["rows"]
    assert kept["review_text"] == REVIEW_TEXT
    assert (kept["emotion"], kept["pacing"], kept["acting"], kept["cinematography"]) == (9.4, 8.9, 7.25, 10.0)
    assert kept["story"] is None
    assert kept["cast_info"] == [{"id": 1, "name": "柊瑠美", "profile_path": None, "order": 0}]
    assert kept["directors_info"] == {"name": "宮崎駿"}
    assert kept["ai_related_movies"] == []
    # TIMESTAMPTZ is normalized to UTC and keeps its microseconds.
    assert kept["tldr_generated_at"] == "2026-03-01T15:59:59.123456+00:00"
    assert kept["updated_at"] == "2026-01-02T08:04:05.999999+00:00"
    assert deleted["is_deleted"] is True
    assert deleted["tldr_generated_at"] is None
    assert tables["watch_history"]["rows"][0]["watched_date"] == "2024-02-29"

    # SQL NULL and a stored JSON null are both null in rows, told apart by json_nulls.
    palettes = [row["color_palette"] for row in tables["movies"]["rows"]]
    assert palettes[1] is None and palettes[2] is None
    assert tables["movies"]["json_nulls"] == [[2, "color_palette"]]
    assert tables["reviews"]["json_nulls"] == []


def test_export_picks_up_tables_added_later(app_db, client, admin_headers):
    run_sql(
        app_db,
        """
        CREATE TABLE later_notes (key TEXT PRIMARY KEY, payload JSONB NOT NULL);
        INSERT INTO later_notes VALUES ('b', '{"n": 2}'), ('a', '{"n": 1}');
        CREATE TABLE no_key (label TEXT, amount NUMERIC(6, 2));
        INSERT INTO no_key VALUES ('y', 2.50), ('x', 1.05);
        """,
    )
    tables = export(client, admin_headers).json()["tables"]
    assert [row["key"] for row in tables["later_notes"]["rows"]] == ["a", "b"]
    assert tables["no_key"]["rows"] == [
        {"label": "x", "amount": "1.05"},
        {"label": "y", "amount": "2.50"},
    ]


def test_export_reads_one_read_only_snapshot(app_db):
    conn = psycopg2.connect(app_db)
    try:
        backup.export_database(conn, app_version="test", exported_at=datetime.now().astimezone())
        with conn.cursor() as cur:
            cur.execute("SHOW transaction_isolation")
            assert cur.fetchone()[0] == "repeatable read"
            cur.execute("SHOW transaction_read_only")
            assert cur.fetchone()[0] == "on"
    finally:
        conn.close()


def test_export_leaves_the_pooled_connection_writable(app_db, client, admin_headers):
    seed_edge_cases(app_db)
    export(client, admin_headers)
    # DB_POOL_MIN defaults to 1, so this reuses the connection the export used.
    with database.db_conn() as conn, conn.cursor() as cur:
        cur.execute("SHOW transaction_read_only")
        assert cur.fetchone()[0] == "off"
        cur.execute("INSERT INTO genres (id, tmdb_genre_id, name) VALUES (50, 99, 'after export')")
        assert cur.rowcount == 1
        cur.execute("SELECT color_palette FROM movies WHERE id = 9")
        assert cur.fetchone()[0] is None


def test_round_trip_reproduces_every_table(app_db, make_database, client, admin_headers, monkeypatch, tmp_path, capsys):
    seed_edge_cases(app_db)
    first = export(client, admin_headers)
    backup_file = tmp_path / "backup.json"
    backup_file.write_bytes(first.content)

    target = make_database()
    assert restore_export.main([str(backup_file), "--database-url", target, "--yes"]) == 0
    output = capsys.readouterr().out
    assert re.search(r"^reviews\s+2\s+2\s+ok$", output, re.MULTILINE)
    assert re.search(r"^watch_history\s+4\s+4\s+ok$", output, re.MULTILINE)
    assert "MISMATCH" not in output
    assert restore_export.PASSKEY_REMINDER in output

    use_database(monkeypatch, target)
    second = export(client, admin_headers)
    assert second.json()["tables"] == first.json()["tables"]

    # Compare stored values directly, independent of the export encoding.
    probe = """
        SELECT id, float4send(emotion), float4send(pacing), float4send(soundtrack),
               float4send(story), float4send(overall_score),
               tldr_generated_at, created_at, updated_at,
               cast_info::text, season_reviews::text, review_text, is_deleted
        FROM reviews ORDER BY id
    """
    source_rows = [[bytes(v) if isinstance(v, memoryview) else v for v in row] for row in run_sql(app_db, probe)]
    target_rows = [[bytes(v) if isinstance(v, memoryview) else v for v in row] for row in run_sql(target, probe)]
    assert target_rows == source_rows
    assert run_sql(target, "SELECT emotion = 9.4::real, pacing = 8.9::real FROM reviews WHERE id = 5") == [(True, True)]
    assert run_sql(
        target,
        "SELECT id, color_palette IS NULL, jsonb_typeof(color_palette) FROM movies ORDER BY id",
    ) == [(3, False, "object"), (4, True, None), (9, False, "null")]
    assert run_sql(target, "SELECT version, applied_at FROM schema_migrations ORDER BY version") == run_sql(
        app_db, "SELECT version, applied_at FROM schema_migrations ORDER BY version"
    )
    # Tables left out of the export exist but stay empty.
    assert run_sql(target, "SELECT COUNT(*) FROM admin_passkeys") == [(0,)]


def test_restore_refuses_a_database_that_has_rows(app_db, make_database, client, admin_headers, tmp_path, capsys):
    seed_edge_cases(app_db)
    payload = export(client, admin_headers).json()

    target = make_database()
    run_sql(target, database.CREATE_TABLES_SQL)
    run_sql(target, "INSERT INTO movies (tmdb_id, title) VALUES (1, 'already here')")
    run_sql(target, "INSERT INTO suggestions (title) VALUES ('also here')")

    with pytest.raises(restore_export.RestoreError) as exc:
        restore_export.restore(payload, target)
    assert "movies (1 rows)" in str(exc.value)
    assert "suggestions (1 rows)" in str(exc.value)

    backup_file = tmp_path / "backup.json"
    backup_file.write_text(json.dumps(payload), encoding="utf-8")
    assert restore_export.main([str(backup_file), "--database-url", target, "--yes"]) == 1
    assert "not empty" in capsys.readouterr().err

    assert run_sql(target, "SELECT title FROM movies") == [("already here",)]
    assert run_sql(target, "SELECT COUNT(*) FROM reviews") == [(0,)]


def test_restore_into_initialized_empty_database(app_db, make_database, client, admin_headers, monkeypatch):
    seed_edge_cases(app_db)
    payload = export(client, admin_headers).json()

    # A database the application has started against: tables and migration
    # rows exist, content tables are empty, and a passkey is registered.
    target = make_database()
    use_database(monkeypatch, target)
    database.init_db()
    run_sql(target, "INSERT INTO admin_passkeys (credential_id, public_key) VALUES ('c', 'k')")

    results = restore_export.restore(payload, target)
    assert all(result.ok for result in results)
    assert export(client, admin_headers).json()["tables"] == payload["tables"]
    assert run_sql(target, "SELECT COUNT(*) FROM admin_passkeys") == [(1,)]


def test_restore_resets_sequences(app_db, make_database, client, admin_headers):
    run_sql(app_db, "INSERT INTO movies (id, tmdb_id, title) VALUES (7, 1, 'a'), (41, 2, 'b')")
    run_sql(app_db, "INSERT INTO reviews (id, movie_id) VALUES (12, 7)")
    run_sql(app_db, "INSERT INTO watch_history (id, review_id, watched_date) VALUES (30, 12, '2026-01-01')")
    payload = export(client, admin_headers).json()

    target = make_database()
    restore_export.restore(payload, target)

    assert run_sql(target, "INSERT INTO movies (tmdb_id, title) VALUES (3, 'c') RETURNING id") == [(42,)]
    assert run_sql(target, "INSERT INTO reviews (movie_id) VALUES (7) RETURNING id") == [(13,)]
    assert run_sql(
        target, "INSERT INTO watch_history (review_id, watched_date) VALUES (12, '2026-01-02') RETURNING id"
    ) == [(31,)]
    # Tables restored with no rows start again from 1.
    assert run_sql(target, "INSERT INTO genres (tmdb_genre_id, name) VALUES (1, 'g') RETURNING id") == [(1,)]
    assert run_sql(target, "INSERT INTO suggestions (title) VALUES ('s') RETURNING id") == [(1,)]


def test_restore_reports_columns_the_target_lacks(app_db, make_database, client, admin_headers):
    seed_edge_cases(app_db)
    payload = export(client, admin_headers).json()
    movies = payload["tables"]["movies"]
    movies["columns"].append({"name": "later_column", "data_type": "text", "udt_name": "text"})
    for row in movies["rows"]:
        row["later_column"] = "只存在匯出檔的欄位"

    target = make_database()
    with pytest.raises(restore_export.RestoreError) as exc:
        restore_export.restore(payload, target)
    assert "movies.later_column is missing from the target table" in str(exc.value)
    # The schema built for the attempt is rolled back with everything else.
    assert public_tables(target) == set()


def test_restore_rejects_inconsistent_files(app_db, make_database, client, admin_headers):
    seed_edge_cases(app_db)
    payload = export(client, admin_headers).json()
    target = make_database()

    wrong_version = copy.deepcopy(payload)
    wrong_version["format_version"] = 2
    with pytest.raises(restore_export.RestoreError, match="format_version"):
        restore_export.restore(wrong_version, target)

    truncated = copy.deepcopy(payload)
    truncated["tables"]["reviews"]["rows"].pop()
    with pytest.raises(restore_export.RestoreError, match="reviews: the file says 2 rows but contains 1"):
        restore_export.restore(truncated, target)

    dropped_cell = copy.deepcopy(payload)
    del dropped_cell["tables"]["movies"]["rows"][1]["title"]
    with pytest.raises(restore_export.RestoreError, match="movies: row 1"):
        restore_export.restore(dropped_cell, target)

    newer_schema = copy.deepcopy(payload)
    newer_schema["tables"]["schema_migrations"]["rows"].append(
        {"version": 99, "applied_at": "2026-01-01T00:00:00+00:00"}
    )
    newer_schema["tables"]["schema_migrations"]["count"] += 1
    with pytest.raises(restore_export.RestoreError, match="migration.* 99 "):
        restore_export.restore(newer_schema, target)

    assert public_tables(target) == set()


def test_restore_builds_schema_only_up_to_the_exported_migrations(make_database, client, admin_headers, monkeypatch):
    # A backup taken before migration 3, restored with this checkout.
    source = make_database()
    run_sql(source, database.CREATE_TABLES_SQL)
    run_sql(
        source,
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
        "applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())",
    )
    for version, statements in database.MIGRATIONS:
        if version <= 2:
            run_sql(source, statements)
            run_sql(source, "INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
    seed_edge_cases(source)
    use_database(monkeypatch, source)
    payload = export(client, admin_headers).json()
    assert "review_drafts" not in payload["tables"]
    assert "title_zh" not in {column["name"] for column in payload["tables"]["movies"]["columns"]}

    target = make_database()
    restore_export.restore(payload, target)
    assert run_sql(target, "SELECT version FROM schema_migrations ORDER BY version") == [(1,), (2,)]
    assert "review_drafts" not in public_tables(target)

    # Starting the application on the restored database applies what is missing
    # and leaves the restored rows as they were.
    use_database(monkeypatch, target)
    database.init_db()
    assert run_sql(target, "SELECT version FROM schema_migrations ORDER BY version") == [
        (version,) for version, _ in database.MIGRATIONS
    ]
    upgraded = export(client, admin_headers).json()["tables"]
    for name, table in payload["tables"].items():
        if name == "schema_migrations":
            continue
        columns = [column["name"] for column in table["columns"]]
        assert [{c: row[c] for c in columns} for row in upgraded[name]["rows"]] == table["rows"]
        assert upgraded[name]["json_nulls"] == table["json_nulls"]
    assert {row["title_zh"] for row in upgraded["movies"]["rows"]} == {None}
    assert {json.dumps(row["backdrops"]) for row in upgraded["movies"]["rows"]} == {"[]"}
    assert upgraded["review_drafts"]["count"] == 0


def test_round_trip_keeps_migration_3_data(app_db, make_database, client, admin_headers, monkeypatch):
    seed_edge_cases(app_db)
    run_sql(
        app_db,
        """
        UPDATE movies SET title_zh = '神隱少女', title_en = 'Spirited Away',
               original_title = '千と千尋の神隠し', backdrops = '["/a.jpg", "/b.jpg"]',
               poster_colors = '{"v": 1, "body": [200, 30, 40], "foot": [20, 60, 180], "swatches": ["#e0523f"]}'
         WHERE id = 3;
        UPDATE reviews SET color_override = '#e0523f',
               preview = '{"url": "https://audio-ssl.itunes.apple.com/x.m4a", "itunes_id": 123, "name": "主題曲"}'
         WHERE id = 5;
        INSERT INTO review_drafts (key, payload, updated_at) VALUES
          ('review:5', '{"review_text": "草稿 ✍️", "scores": {"emotion": 9.5}}', '2026-12-01 10:00:00.123456+00'),
          ('new:1423191', '{}', '2026-12-02 00:00:00+00');
        """,
    )
    first = export(client, admin_headers).json()
    assert first["tables"]["review_drafts"]["count"] == 2

    target = make_database()
    results = restore_export.restore(first, target)
    assert all(result.ok for result in results)
    assert run_sql(target, "SELECT MAX(version) FROM schema_migrations") == [(database.MIGRATIONS[-1][0],)]
    use_database(monkeypatch, target)
    assert export(client, admin_headers).json()["tables"] == first["tables"]
    assert run_sql(target, "SELECT payload->'scores'->>'emotion' FROM review_drafts WHERE key = 'review:5'") == [("9.5",)]


def test_round_trip_keeps_migration_5_data(app_db, make_database, client, admin_headers, monkeypatch):
    seed_edge_cases(app_db)
    run_sql(
        app_db,
        """
        UPDATE suggestions SET public_credit = TRUE, status = 'adopted' WHERE id = 4;
        INSERT INTO watchlist (id, tmdb_id, media_type, title, title_zh, release_year, directors,
                               note, suggestion_id, created_at) VALUES
          (7, 27205, 'movie', 'Inception', '全面啟動', 2010, '["Christopher Nolan"]',
           '找一天重看 🌀', 4, '2026-12-17 16:30:00.5+00'),
          (9, 1399, 'tv', 'No details', NULL, NULL, '[]', NULL, NULL, '2026-12-18 01:00:00+00');
        INSERT INTO lists (id, title, description, sort_order, created_at, updated_at) VALUES
          (3, '2026 年度十佳', '一句說明', 1, '2026-12-01 00:00:00+00', '2026-12-18 02:03:04.000005+00'),
          (4, 'Empty', '', 2, '2026-12-02 00:00:00+00', '2026-12-02 00:00:00+00');
        INSERT INTO list_items (list_id, review_id, position, note) VALUES
          (3, 6, 0, '被刪掉的也留著'), (3, 5, 1, '');
        """,
    )
    first = export(client, admin_headers).json()
    counts = {name: first["tables"][name]["count"] for name in ("watchlist", "lists", "list_items")}
    assert counts == {"watchlist": 2, "lists": 2, "list_items": 2}

    # The new tables point at suggestions, lists and reviews, so they can only
    # be filled after those.
    target = make_database()
    results = restore_export.restore(first, target)
    assert all(result.ok for result in results)
    use_database(monkeypatch, target)
    assert export(client, admin_headers).json()["tables"] == first["tables"]
    assert run_sql(target, "SELECT id, suggestion_id, directors->>0 FROM watchlist ORDER BY id") == [
        (7, 4, "Christopher Nolan"), (9, None, None),
    ]
    assert run_sql(target, "SELECT public_credit FROM suggestions ORDER BY id") == [(True,), (False,)]
    assert client.get("/api/lists/3").json()["items"] == [{"review_id": 5, "note": ""}]
    # Sequences continue after the restored rows.
    assert run_sql(target, "INSERT INTO lists (title, sort_order) VALUES ('next', 3) RETURNING id") == [(5,)]
    assert run_sql(
        target, "INSERT INTO watchlist (tmdb_id, media_type, title) VALUES (1, 'movie', 'next') RETURNING id"
    ) == [(10,)]


def test_verify_only_leaves_the_database_unchanged(app_db, make_database, client, admin_headers, monkeypatch, tmp_path, capsys):
    seed_edge_cases(app_db)
    backup_file = tmp_path / "backup.json"
    backup_file.write_bytes(export(client, admin_headers).content)

    blank = make_database()
    assert restore_export.main([str(backup_file), "--database-url", blank, "--verify-only"]) == 0
    output = capsys.readouterr().out
    assert re.search(r"^movies\s+3\s+3\s+ok$", output, re.MULTILINE)
    assert "rolled back" in output
    assert public_tables(blank) == set()

    initialized = make_database()
    use_database(monkeypatch, initialized)
    database.init_db()
    database.close_pool()
    assert restore_export.main([str(backup_file), "--database-url", initialized, "--verify-only"]) == 0
    assert run_sql(initialized, "SELECT COUNT(*) FROM movies") == [(0,)]
    # setval() survives a rollback, so the script has to put sequences back.
    assert run_sql(initialized, "INSERT INTO movies (tmdb_id, title) VALUES (1, 'first') RETURNING id") == [(1,)]


def test_restore_detects_data_that_did_not_survive(app_db, make_database, client, admin_headers, tmp_path, capsys):
    seed_edge_cases(app_db)
    payload = export(client, admin_headers).json()
    # REAL cannot hold this value, so what is read back differs from the file.
    payload["tables"]["reviews"]["rows"][0]["emotion"] = 9.400000001
    backup_file = tmp_path / "backup.json"
    backup_file.write_text(json.dumps(payload), encoding="utf-8")

    target = make_database()
    assert restore_export.main([str(backup_file), "--database-url", target, "--yes"]) == 1
    captured = capsys.readouterr()
    assert re.search(r"^reviews\s+2\s+2\s+MISMATCH$", captured.out, re.MULTILINE)
    assert re.search(r"^movies\s+3\s+3\s+ok$", captured.out, re.MULTILINE)
    assert "does not match the file (reviews)" in captured.err
    assert "Restore committed." not in captured.out
    assert public_tables(target) == set()


def test_restore_script_runs_as_a_command(app_db, make_database, client, admin_headers, tmp_path):
    seed_edge_cases(app_db)
    backup_file = tmp_path / "backup.json"
    backup_file.write_bytes(export(client, admin_headers).content)
    target = make_database()

    def run(*extra):
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "restore_export.py"), str(backup_file),
             "--database-url", target, *extra],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            cwd=tmp_path,
        )

    # Without --yes and without a terminal to answer on, nothing is written.
    declined = run()
    assert declined.returncode == 1
    assert "aborted" in declined.stderr
    assert public_tables(target) == set()

    restored = run("--yes")
    assert restored.returncode == 0, restored.stderr
    assert "Restore committed." in restored.stdout
    assert restore_export.PASSKEY_REMINDER in restored.stdout
    assert run_sql(target, "SELECT COUNT(*) FROM reviews") == [(2,)]

    again = run("--yes")
    assert again.returncode == 1
    assert "not empty" in again.stderr


# ---------------------------------------------------------------------------
# The scheduled backup: the same file, opened by a key of its own
# ---------------------------------------------------------------------------

BACKUP_KEY = "k" * 40


def test_scheduled_export_does_not_exist_until_a_key_is_set(client, admin_headers, monkeypatch):
    monkeypatch.delenv("BACKUP_TOKEN", raising=False)
    assert client.get("/api/admin/export/scheduled").status_code == 404
    # Not even for the owner, and not for a key too short to be a secret.
    assert client.get("/api/admin/export/scheduled", headers=admin_headers).status_code == 404
    monkeypatch.setenv("BACKUP_TOKEN", "short")
    assert client.get("/api/admin/export/scheduled", headers={"X-Backup-Token": "short"}).status_code == 404


@pytest.mark.parametrize("headers", [{}, {"X-Backup-Token": "wrong" * 8}, {"X-Backup-Token": BACKUP_KEY + "x"}])
def test_scheduled_export_refuses_anything_but_the_key(client, monkeypatch, headers):
    monkeypatch.setenv("BACKUP_TOKEN", BACKUP_KEY)
    response = client.get("/api/admin/export/scheduled", headers=headers)
    assert response.status_code == 403
    assert "tables" not in response.text


def test_an_admin_session_is_not_the_backup_key(client, admin_headers, monkeypatch):
    monkeypatch.setenv("BACKUP_TOKEN", BACKUP_KEY)
    assert client.get("/api/admin/export/scheduled", headers=admin_headers).status_code == 403


def test_scheduled_export_is_the_same_backup(app_db, client, admin_headers, monkeypatch):
    seed_edge_cases(app_db)
    monkeypatch.setenv("BACKUP_TOKEN", BACKUP_KEY)
    scheduled = client.get("/api/admin/export/scheduled", headers={"X-Backup-Token": BACKUP_KEY})
    assert scheduled.status_code == 200
    assert scheduled.headers["cache-control"] == "no-store"
    by_hand = export(client, admin_headers).json()
    payload = scheduled.json()
    assert payload["tables"] == by_hand["tables"]
    assert payload["format_version"] == by_hand["format_version"]


def test_the_backup_key_opens_nothing_else(client, monkeypatch):
    monkeypatch.setenv("BACKUP_TOKEN", BACKUP_KEY)
    key = {"X-Backup-Token": BACKUP_KEY, "Authorization": f"Bearer {BACKUP_KEY}"}
    assert client.get("/api/admin/export", headers=key).status_code == 403
    assert client.get("/api/admin/backfill/status", headers=key).status_code == 403


def test_scheduled_export_is_rate_limited(client, monkeypatch):
    monkeypatch.setenv("BACKUP_TOKEN", BACKUP_KEY)
    codes = [client.get("/api/admin/export/scheduled", headers={"X-Backup-Token": "nope" * 10}).status_code for _ in range(8)]
    assert codes[:6] == [403] * 6
    assert codes[6:] == [429, 429]


def test_round_trip_keeps_titles_on_lists(app_db, make_database, client, admin_headers, monkeypatch):
    colours = {"v": 1, "body": [235, 51, 45], "foot": [136, 30, 26]}
    run_sql(app_db, "INSERT INTO lists (id, title, description, sort_order) VALUES (3, '看過沒寫', '', 1)")
    run_sql(
        app_db,
        "INSERT INTO list_titles (list_id, tmdb_id, media_type, title, title_zh, poster_path, release_year, "
        "directors, genres, poster_colors, position, note) VALUES "
        "(3, 694, 'movie', 'The Shining', '鬼店', '/s.jpg', 1980, %s, %s, %s, 0, '雪地那段 ❄️')",
        (json.dumps(["Stanley Kubrick"]), json.dumps(["恐怖", "驚悚"]), json.dumps(colours)),
    )
    first = export(client, admin_headers).json()
    assert first["tables"]["list_titles"]["count"] == 1

    target = make_database()
    assert all(result.ok for result in restore_export.restore(first, target))
    use_database(monkeypatch, target)
    assert export(client, admin_headers).json()["tables"] == first["tables"]
    [item] = client.get("/api/lists/3").json()["items"]
    assert item["note"] == "雪地那段 ❄️"
    assert (item["film"]["title_zh"], item["film"]["directors"], item["film"]["genres"]) == (
        "鬼店", ["Stanley Kubrick"], ["恐怖", "驚悚"],
    )
    assert item["film"]["colors"] == poster_colors.colors_for(colours)
