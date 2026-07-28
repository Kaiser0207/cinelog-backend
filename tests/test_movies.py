import asyncio

from starlette.requests import Request

from routers import movies


def _request():
    return Request({"type": "http", "method": "GET", "path": "/api/movies/7", "headers": [], "client": ("127.0.0.1", 1)})


def test_public_movie_detail_does_not_write_database(monkeypatch):
    expected = {"tmdb_id": 7, "title": "Read only", "media_type": "movie"}

    async def fake_details(tmdb_id, media_type):
        assert (tmdb_id, media_type) == (7, "movie")
        return dict(expected)

    def fail_upsert(*args, **kwargs):
        raise AssertionError("public GET must not mutate PostgreSQL")

    monkeypatch.setattr(movies, "_limit_external", lambda *a, **k: None)
    monkeypatch.setattr(movies.tmdb_service, "get_media_details", fake_details)
    monkeypatch.setattr(movies, "_upsert_movie_and_genres", fail_upsert)

    result = asyncio.run(movies.get_movie(7, _request(), "movie"))

    assert result == expected
    assert "movie_id" not in result
