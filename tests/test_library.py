"""GET /api/library: contract shape, one query, ETag, and that the cache can
never serve a snapshot older than the last write."""
import json
import re

import pytest

from routers import library
from services import library_cache, poster_colors

ITEM_KEYS = {
    "id", "catalog_number", "tmdb_id", "media_type", "is_anime", "title", "title_zh", "title_en",
    "original_title", "poster_path", "backdrop_path", "cover_url", "release_year", "runtime", "genres",
    "directors", "cast", "total_score", "scores", "has_review", "is_featured", "has_music",
    "watch_dates", "colors", "created_at",
}
STORED = {"v": 1, "body": [176, 42, 48], "foot": [60, 70, 30], "swatches": []}


def test_library_matches_the_contract(add_film, client, db):
    older = add_film(
        10, "Older", scores=(9, 10, 9, 10, 9.5, 8.5), watched=("2026-09-19", "2026-10-08", "2026-09-17"),
        genres=("恐怖", "科幻", "冒險"), directors=("Zach Cregger",), cast=tuple(f"Actor {i}" for i in range(8)),
        created_at="2026-01-01T08:00:00+08", poster_path="/a.jpg", release_date="2026-09-16",
        poster_colors=STORED, featured=True,
    )
    newer = add_film(11, "Newer", scores=(None,) * 6, text="  ", created_at="2026-02-01T00:00:00+00", release_date=None)
    add_film(12, "Gone", deleted=True)
    db("UPDATE reviews SET preview = %s WHERE id = %s", (json.dumps({"url": "https://audio-ssl.itunes.apple.com/x.m4a"}), older))
    db("UPDATE movies SET title_zh = '舊片', runtime = 94 WHERE tmdb_id = 10")

    response = client.get("/api/library")
    payload = response.json()
    assert set(payload) == {"today", "total", "items"}
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", payload["today"])
    assert payload["total"] == 2
    assert [item["id"] for item in payload["items"]] == [newer, older]
    assert all(set(item) == ITEM_KEYS for item in payload["items"])

    item = payload["items"][1]
    assert item == {
        "id": older, "catalog_number": 1, "tmdb_id": 10, "media_type": "movie", "is_anime": False,
        "title": "Older", "title_zh": "舊片", "title_en": None, "original_title": None,
        "poster_path": "/a.jpg", "backdrop_path": None, "cover_url": None, "release_year": "2026", "runtime": 94,
        "genres": ["恐怖", "科幻", "冒險"], "directors": ["Zach Cregger"],
        "cast": [f"Actor {i}" for i in range(6)],
        "total_score": 9.4,
        "scores": {"emotion": 9, "pacing": 10, "acting": 9, "cinematography": 10, "soundtrack": 9.5, "story": 8.5},
        "has_review": True, "is_featured": True, "has_music": True,
        "watch_dates": ["2026-09-17", "2026-09-19", "2026-10-08"],
        "colors": poster_colors.vivid((176, 42, 48), (60, 70, 30)),
        "created_at": "2026-01-01T00:00:00+00:00",
    }

    bare = payload["items"][0]
    assert (bare["catalog_number"], bare["release_year"], bare["total_score"], bare["scores"]) == (2, None, None, None)
    assert (bare["has_review"], bare["has_music"], bare["is_featured"], bare["watch_dates"]) == (False, False, False, [])
    assert bare["colors"] == poster_colors.NEUTRAL
    assert bare["colors"] == {
        "c": "#d9d7d2", "ct": "#0d0d0d", "ca": "#0d0d0d", "cat": "#f6f5f1",
        "cf": "#7e7d7a", "cft": "#f6f5f1", "h": 0, "manual": False,
    }

    catalog = {entry["id"]: entry["catalog_number"] for entry in client.get("/api/reviews/catalog").json()["items"]}
    assert {entry["id"]: entry["catalog_number"] for entry in payload["items"]} == catalog


def test_partial_scores_and_manual_colour(add_film, client, db):
    review_id = add_film(1, scores=(8, None, None, None, None, None), overall=7.0, poster_colors=STORED)
    db("UPDATE reviews SET color_override = '#224488' WHERE id = %s", (review_id,))
    item = client.get("/api/library").json()["items"][0]
    assert item["scores"] == {
        "emotion": 8, "pacing": None, "acting": None, "cinematography": None, "soundtrack": None, "story": None,
    }
    assert item["total_score"] == 7.0
    assert item["colors"]["c"] == "#224488" and item["colors"]["manual"] is True


def test_the_cover_picked_in_the_editor_comes_with_the_item(add_film, client, db):
    picked = add_film(1, "Picked")
    cleared = add_film(2, "Cleared")
    add_film(3, "Never")
    db("UPDATE reviews SET custom_backdrop_url = %s WHERE id = %s", ("https://image.tmdb.org/t/p/w1280/mine.jpg", picked))
    # The editor stores an empty string when the cover goes back to automatic.
    db("UPDATE reviews SET custom_backdrop_url = '' WHERE id = %s", (cleared,))
    covers = {item["title"]: item["cover_url"] for item in client.get("/api/library").json()["items"]}
    assert covers == {"Picked": "https://image.tmdb.org/t/p/w1280/mine.jpg", "Cleared": None, "Never": None}


def test_library_is_one_query_and_then_cached(add_film, client, query_log):
    for tmdb_id in range(1, 6):
        add_film(tmdb_id, genres=("劇情", "喜劇"), watched=("2026-01-01", "2026-02-01"))
    query_log["reset"]()
    assert client.get("/api/library").json()["total"] == 5
    assert (query_log["checkouts"], len(query_log["statements"])) == (1, 1)
    assert client.get("/api/library").json()["total"] == 5
    assert client.get("/api/stats").json()["films"] == 5
    assert (query_log["checkouts"], len(query_log["statements"])) == (1, 1)


def test_etag_revalidation(add_film, client, admin_headers):
    review_id = add_film(1)
    first = client.get("/api/library")
    etag = first.headers["etag"]
    assert re.fullmatch(r'"[0-9a-f]{32}"', etag)
    assert first.headers["cache-control"] == "no-cache"

    for header in (etag, f"W/{etag}", f'"other", {etag}', "*"):
        cached = client.get("/api/library", headers={"If-None-Match": header})
        assert cached.status_code == 304
        assert cached.content == b""
        assert cached.headers["etag"] == etag
    assert client.get("/api/library", headers={"If-None-Match": '"stale"'}).status_code == 200

    client.post(f"/api/reviews/{review_id}/feature", headers=admin_headers)
    changed = client.get("/api/library", headers={"If-None-Match": etag})
    assert changed.status_code == 200
    assert changed.headers["etag"] != etag


def test_today_is_injectable(add_film, client, monkeypatch):
    import datetime

    add_film(1)
    monkeypatch.setattr(library, "current_date", lambda: datetime.date(2027, 1, 2))
    assert client.get("/api/library").json()["today"] == "2027-01-02"


def _write_feature(c, h, ids, db):
    return c.post(f"/api/reviews/{ids['a']}/feature", headers=h)


def _write_update(c, h, ids, db):
    return c.put(f"/api/reviews/{ids['a']}", json={"overall_score": 3.5}, headers=h)


def _write_delete(c, h, ids, db):
    return c.delete(f"/api/reviews/{ids['a']}", headers=h)


def _write_restore(c, h, ids, db):
    return c.post(f"/api/reviews/{ids['deleted']}/restore", headers=h)


def _write_add_watch(c, h, ids, db):
    return c.post(f"/api/reviews/{ids['a']}/watch", json={"watched_date": "2026-06-06"}, headers=h)


def _write_remove_watch(c, h, ids, db):
    watch_id = db("SELECT id FROM watch_history WHERE review_id = %s", (ids["a"],))[0][0]
    return c.delete(f"/api/reviews/{ids['a']}/watch/{watch_id}", headers=h)


def _write_create(c, h, ids, db):
    return c.post("/api/reviews", json={"tmdb_id": 900, "review_text": "new"}, headers=h)


def _write_log_new(c, h, ids, db):
    return c.post("/api/log", json={"tmdb_id": 900, "watched_date": "2026-07-07"}, headers=h)


def _write_log_existing(c, h, ids, db):
    return c.post("/api/log", json={"tmdb_id": 1, "watched_date": "2026-07-07"}, headers=h)


def _write_backfill(c, h, ids, db):
    return c.post("/api/admin/backfill?dry_run=0&fields=colors", headers=h)


def _write_migrate_crew(c, h, ids, db):
    return c.post("/api/movies/migrate-crew", headers=h)


def _write_migrate_zh(c, h, ids, db):
    return c.post("/api/movies/migrate-zh", headers=h)


WRITES = [
    _write_feature, _write_update, _write_delete, _write_restore, _write_add_watch,
    _write_remove_watch, _write_create, _write_log_new, _write_log_existing, _write_backfill,
    _write_migrate_crew, _write_migrate_zh,
]


@pytest.mark.parametrize("write", WRITES, ids=lambda write: write.__name__.removeprefix("_write_"))
def test_library_reflects_every_write_immediately(write, add_film, client, admin_headers, db, fake_tmdb):
    ids = {
        "a": add_film(1, "A", scores=(None,) * 6, overall=8.0, watched=("2026-01-01",), poster_path="/a.jpg", cast=("A",)),
        "deleted": add_film(2, "Deleted", deleted=True, cast=("A",)),
    }
    fake_tmdb[1] = {**fake_tmdb[900], "tmdb_id": 1, "title": "A renamed", "directors": [{"id": 9, "name": "New Director"}]}
    fake_tmdb[2] = {**fake_tmdb[900], "tmdb_id": 2, "title": "Deleted"}

    before = client.get("/api/library").json()
    response = write(client, admin_headers, ids, db)
    assert response.status_code in (200, 201), response.text
    after = client.get("/api/library").json()

    assert after != before
    # What the endpoint serves is exactly what a query made now returns.
    assert after["items"] == json.loads(json.dumps(library._load_items()))


def test_snapshot_loaded_across_a_write_is_not_cached():
    calls = []

    def loader():
        calls.append(None)
        if len(calls) == 1:
            library_cache.invalidate()  # a write commits while this read is in flight
        return [len(calls)]

    assert library_cache.get(loader) == [1]
    assert library_cache.get(loader) == [2]
    assert library_cache.get(loader) == [2]
    assert len(calls) == 2


def test_failed_load_is_not_cached():
    def broken():
        raise RuntimeError("database down")

    with pytest.raises(RuntimeError):
        library_cache.get(broken)
    assert library_cache.get(lambda: ["ok"]) == ["ok"]


def test_cache_entries_expire(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(library_cache.time, "monotonic", lambda: now[0])
    assert library_cache.get(lambda: ["first"]) == ["first"]
    now[0] += library_cache.TTL_SECONDS - 1
    assert library_cache.get(lambda: ["second"]) == ["first"]
    now[0] += 2
    assert library_cache.get(lambda: ["second"]) == ["second"]
