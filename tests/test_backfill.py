"""Backfill of columns added after films were saved: never automatic, never
overwriting, and repeatable."""
import json
from pathlib import Path

import pytest

from services import poster_colors
from services import tmdb as tmdb_service

DATA = Path(__file__).parent.parent / "data"
SEEDED_TMDB_ID, SEEDED_PAIR = next(iter(json.loads((DATA / "poster_pairs_seed.json").read_text(encoding="utf-8"))["pairs"].items()))
SEEDED_TMDB_ID = int(SEEDED_TMDB_ID)
PREVIEW_ENTRY = json.loads((DATA / "preview_seed.json").read_text(encoding="utf-8"))["entries"][0]
ALL_FIELDS = {"title_zh": 2, "title_en": 2, "original_title": 2, "backdrops": 2, "poster_colors": 2, "preview": 2}


@pytest.fixture
def films(add_film, db, fake_tmdb, monkeypatch):
    """Two visible films missing everything, one of them with a seeded pair
    and a stored Chinese title, plus a deleted film."""
    monkeypatch.setattr(tmdb_service, "TMDB_API_KEY", "test-key")
    plain = add_film(
        1, "Plain", poster_path="/plain.jpg", spotify_track_id=PREVIEW_ENTRY["spotify_track_id"],
        created_at="2026-01-01T00:00:00+00",
    )
    seeded = add_film(SEEDED_TMDB_ID, "Seeded", poster_path="/seeded.jpg", palette=["#101010"], created_at="2026-01-02T00:00:00+00")
    db("UPDATE movies SET title_zh = '已有的片名' WHERE tmdb_id = %s", (SEEDED_TMDB_ID,))
    add_film(3, "Deleted", deleted=True)
    for tmdb_id in (1, SEEDED_TMDB_ID):
        fake_tmdb[tmdb_id] = {
            **fake_tmdb[900], "tmdb_id": tmdb_id, "title": "TMDB TITLE", "poster_path": "/tmdb-poster.jpg",
            "title_zh": f"中文{tmdb_id}", "title_en": f"English {tmdb_id}", "original_title": f"Original {tmdb_id}",
            "backdrops": [f"/bd{i}.jpg" for i in range(12)],
        }
    return {"plain": plain, "seeded": seeded}


def snapshot(db):
    return (
        db("SELECT to_jsonb(m) FROM movies m ORDER BY id"),
        db("SELECT to_jsonb(r) FROM reviews r ORDER BY id"),
    )


def changes_by_field(payload):
    result = {}
    for change in payload["changes"]:
        result.setdefault(change["field"], {})[change["review_id"]] = change["value"]
    return result


def test_status_counts_missing_columns_of_visible_films(films, client, admin_headers):
    assert client.get("/api/admin/backfill/status").status_code == 403
    assert client.get("/api/admin/backfill/status", headers=admin_headers).json() == {
        "total": 2, "missing": {**ALL_FIELDS, "title_zh": 1},
    }


def test_dry_run_is_the_default_and_writes_nothing(films, client, admin_headers, db):
    before = snapshot(db)
    for url in ("/api/admin/backfill", "/api/admin/backfill?dry_run=1&fields=titles,backdrops,colors,previews"):
        payload = client.post(url, headers=admin_headers).json()
        assert payload["dry_run"] is True and payload["errors"] == []
        fields = changes_by_field(payload)
        # Only the film without a Chinese title gets one proposed.
        assert fields["title_zh"] == {films["plain"]: "中文1"}
        assert set(fields["title_en"]) == set(fields["original_title"]) == set(films.values())
        assert fields["backdrops"][films["plain"]] == [f"/bd{i}.jpg" for i in range(10)]
        assert fields["poster_colors"][films["seeded"]]["body"] == SEEDED_PAIR["body"]
        assert fields["preview"] == {films["plain"]: PREVIEW_ENTRY["preview"]}
        assert {change["title"] for change in payload["changes"]} == {"Plain", "Seeded"}
        assert snapshot(db) == before


def test_apply_fills_only_empty_columns_and_can_be_repeated(films, client, admin_headers, db):
    old_columns = "id, tmdb_id, title, runtime, backdrop_path, poster_path, release_date, overview, media_type, color_palette"
    movies_before = db(f"SELECT {old_columns} FROM movies ORDER BY id")
    reviews_before = db("SELECT id, review_text, overall_score, updated_at, spotify_track_id FROM reviews ORDER BY id")

    applied = client.post("/api/admin/backfill?dry_run=0", headers=admin_headers).json()
    assert applied["dry_run"] is False and applied["errors"] == []
    assert len(applied["changes"]) == 10

    assert db("SELECT title_zh, title_en, original_title FROM movies WHERE tmdb_id = 1") == [("中文1", "English 1", "Original 1")]
    assert db("SELECT title_zh FROM movies WHERE tmdb_id = %s", (SEEDED_TMDB_ID,)) == [("已有的片名",)]
    assert db("SELECT jsonb_array_length(backdrops) FROM movies WHERE tmdb_id = 1") == [(10,)]
    stored = db("SELECT poster_colors FROM movies WHERE tmdb_id = %s", (SEEDED_TMDB_ID,))[0][0]
    assert (stored["body"], stored["foot"]) == (SEEDED_PAIR["body"], SEEDED_PAIR["foot"])
    assert db("SELECT preview FROM reviews WHERE id = %s", (films["plain"],))[0][0] == PREVIEW_ENTRY["preview"]
    assert db("SELECT preview FROM reviews WHERE id = %s", (films["seeded"],)) == [(None,)]
    assert db("SELECT title_zh, poster_colors FROM movies WHERE tmdb_id = 3") == [(None, None)]

    # Nothing that existed before was touched: not the title or poster TMDB
    # now reports, not a stored palette, not the review rows.
    assert db(f"SELECT {old_columns} FROM movies ORDER BY id") == movies_before
    assert db("SELECT id, review_text, overall_score, updated_at, spotify_track_id FROM reviews ORDER BY id") == reviews_before

    assert client.get("/api/admin/backfill/status", headers=admin_headers).json()["missing"] == {
        "title_zh": 0, "title_en": 0, "original_title": 0, "backdrops": 0, "poster_colors": 0, "preview": 1,
    }
    after = snapshot(db)
    again = client.post("/api/admin/backfill?dry_run=0", headers=admin_headers).json()
    assert again == {"dry_run": False, "changes": [], "errors": []}
    assert snapshot(db) == after

    item = {item["id"]: item for item in client.get("/api/library").json()["items"]}[films["seeded"]]
    assert item["colors"] == poster_colors.vivid(SEEDED_PAIR["body"], SEEDED_PAIR["foot"])
    assert item["title"] == "Seeded" and item["title_zh"] == "已有的片名" and item["title_en"] == f"English {SEEDED_TMDB_ID}"


def test_value_written_between_preview_and_apply_is_kept(films, client, admin_headers, db, monkeypatch):
    from routers import admin

    real = admin._apply_backfill

    def edit_first(writes):
        db("UPDATE movies SET title_en = 'Typed by hand' WHERE tmdb_id = 1")
        real(writes)

    monkeypatch.setattr(admin, "_apply_backfill", edit_first)
    client.post("/api/admin/backfill?dry_run=0&fields=titles", headers=admin_headers)
    assert db("SELECT title_en, title_zh FROM movies WHERE tmdb_id = 1") == [("Typed by hand", "中文1")]


def test_missing_tmdb_key_only_blocks_the_tmdb_fields(films, client, admin_headers, db, monkeypatch):
    monkeypatch.setattr(tmdb_service, "TMDB_API_KEY", "")
    payload = client.post("/api/admin/backfill?dry_run=0", headers=admin_headers).json()
    assert payload["errors"] == [
        {"review_id": None, "field": "titles", "error": "TMDB_API_KEY is not configured"},
        {"review_id": None, "field": "backdrops", "error": "TMDB_API_KEY is not configured"},
    ]
    assert set(changes_by_field(payload)) == {"poster_colors", "preview"}
    assert db("SELECT COUNT(*) FROM movies WHERE poster_colors IS NOT NULL") == [(2,)]
    assert db("SELECT COUNT(*) FROM movies WHERE title_en IS NOT NULL") == [(0,)]


def test_per_film_failures_are_reported_and_do_not_stop_the_rest(films, client, admin_headers, db, fake_tmdb, monkeypatch):
    del fake_tmdb[1]

    def offline(url, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(poster_colors, "_download_image_bytes", offline)
    payload = client.post("/api/admin/backfill?dry_run=0&fields=titles,colors", headers=admin_headers).json()
    assert payload["errors"] == [
        {"review_id": films["plain"], "field": "titles", "error": "TMDB request failed (RuntimeError)"},
        {"review_id": films["plain"], "field": "colors", "error": "could not read the poster"},
    ]
    # The seeded film needs neither a working TMDB entry for film 1 nor a download.
    assert db("SELECT title_en, poster_colors IS NOT NULL FROM movies WHERE tmdb_id = %s", (SEEDED_TMDB_ID,)) == [
        (f"English {SEEDED_TMDB_ID}", True)
    ]
    assert db("SELECT title_en, poster_colors FROM movies WHERE tmdb_id = 1") == [(None, None)]


def test_backfill_request_validation(films, client, admin_headers):
    assert client.post("/api/admin/backfill").status_code == 403
    for query in ("fields=titles,everything", "fields=", "dry_run=2"):
        assert client.post(f"/api/admin/backfill?{query}", headers=admin_headers).status_code == 422
    only = client.post("/api/admin/backfill?fields=previews", headers=admin_headers).json()
    assert set(changes_by_field(only)) == {"preview"}


def test_preview_seed_is_complete():
    seed = json.loads((DATA / "preview_seed.json").read_text(encoding="utf-8"))
    assert len(seed["entries"]) == 37 and seed["unmatched"] == []
    assert len({entry["spotify_track_id"] for entry in seed["entries"]}) == 37
    for entry in seed["entries"]:
        preview = entry["preview"]
        assert preview["url"].startswith("https://audio-ssl.itunes.apple.com/")
        assert isinstance(preview["itunes_id"], int) and preview["apple_url"].startswith("https://music.apple.com/")
        assert set(preview) == {"url", "itunes_id", "name", "artist", "album", "apple_url", "artwork"}
