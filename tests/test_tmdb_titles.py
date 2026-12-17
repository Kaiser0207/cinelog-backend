"""Chinese, English and original titles picked from hand-written TMDB responses."""
import asyncio
import importlib

import httpx
import pytest

from services import tmdb


def translation(language, region, title):
    return {"iso_639_1": language, "iso_3166_1": region, "data": {"title": title, "name": title, "overview": ""}}


# zh-TW detail responses with ``translations`` appended, trimmed to what is read.
ENGLISH_FILM = {
    "id": 1423191, "title": "惡靈古堡：爆發夜", "original_title": "Resident Evil", "original_language": "en",
    "genres": [{"id": 27, "name": "恐怖"}], "overview": "簡介", "runtime": 94, "release_date": "2026-09-16",
    "poster_path": "/p.jpg", "backdrop_path": "/b.jpg",
    "images": {"backdrops": [{"file_path": f"/bd{i}.jpg"} for i in range(14)]},
    "credits": {"cast": [], "crew": []},
    "translations": {"translations": [
        translation("zh", "CN", "生化危机"), translation("zh", "TW", "惡靈古堡：爆發夜"),
        translation("en", "US", "Resident Evil"), translation("ja", "JP", "バイオハザード"),
    ]},
}
CHINESE_FILM = {
    "id": 2, "title": "國寶", "original_title": "國寶", "original_language": "zh", "genres": [],
    "credits": {"cast": [], "crew": []}, "images": {"backdrops": []},
    # TMDB leaves the Taiwan entry empty when it equals the original title.
    "translations": {"translations": [
        translation("zh", "TW", ""), translation("zh", "CN", "国宝"), translation("en", "US", "A National Treasure"),
    ]},
}
JAPANESE_FILM = {
    "id": 129, "title": "千と千尋の神隠し", "original_title": "千と千尋の神隠し", "original_language": "ja",
    "genres": [{"id": 16, "name": "動畫"}], "credits": {"cast": [], "crew": []}, "images": {"backdrops": []},
    # No Taiwan title, so the zh-TW response echoed the original.
    "translations": {"translations": [
        translation("zh", "CN", "千与千寻"), translation("zh", "HK", "千與千尋"),
        translation("en", "GB", "Spirited Away (UK)"), translation("en", "US", "Spirited Away"),
    ]},
}


def titles(data, key="title", original="original_title"):
    return tmdb.localized_titles(data, title_key=key, original_key=original)


def test_english_film():
    assert titles(ENGLISH_FILM) == {
        "title_zh": "惡靈古堡：爆發夜", "title_en": "Resident Evil", "original_title": "Resident Evil",
    }


def test_chinese_language_film_keeps_its_own_title():
    assert titles(CHINESE_FILM) == {"title_zh": "國寶", "title_en": "A National Treasure", "original_title": "國寶"}


def test_japanese_film_falls_back_to_hong_kong_never_simplified():
    assert titles(JAPANESE_FILM) == {
        "title_zh": "千與千尋", "title_en": "Spirited Away", "original_title": "千と千尋の神隠し",
    }
    only_simplified = {**JAPANESE_FILM, "translations": {"translations": [translation("zh", "CN", "千与千寻")]}}
    assert titles(only_simplified) == {"title_zh": None, "title_en": None, "original_title": "千と千尋の神隠し"}


def test_missing_translations_and_series():
    bare = {"title": "Tenet", "original_title": "Tenet", "original_language": "en"}
    assert titles(bare) == {"title_zh": None, "title_en": "Tenet", "original_title": "Tenet"}
    # A zh-TW title that differs from both the original and the English one is real.
    listed = {"title": "天能", "original_title": "Tenet", "original_language": "en"}
    assert titles(listed)["title_zh"] == "天能"
    series = {
        "name": "人生切割術", "original_name": "Severance", "original_language": "en",
        "translations": {"translations": [translation("zh", "TW", "人生切割術"), translation("en", "US", "Severance")]},
    }
    assert titles(series, "name", "original_name") == {
        "title_zh": "人生切割術", "title_en": "Severance", "original_title": "Severance",
    }


@pytest.fixture
def tmdb_server(monkeypatch):
    """Answer TMDB requests from fixtures and record the URLs asked for."""
    films = {"1423191": ENGLISH_FILM, "129": JAPANESE_FILM}
    requested = []
    real_client = httpx.AsyncClient

    def handle(request):
        requested.append(request.url)
        parts = request.url.path.strip("/").split("/")
        if parts[-1] == "credits":
            return httpx.Response(200, json={"cast": [{"id": 1, "name": "Austin Abrams"}], "crew": [{"id": 2, "name": "Zach Cregger", "job": "Director"}]})
        return httpx.Response(200, json=films[parts[-1]])

    monkeypatch.setattr(tmdb.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setattr(tmdb, "TMDB_BASE_URL", "http://tmdb.test/3")
    return requested


def test_film_details_carry_the_three_titles_and_keep_title(tmdb_server):
    details = asyncio.run(tmdb.get_movie_details(1423191))
    # ``title`` keeps its original rule (English for non-Asian films).
    assert details["title"] == "Resident Evil"
    assert (details["title_zh"], details["title_en"], details["original_title"]) == (
        "惡靈古堡：爆發夜", "Resident Evil", "Resident Evil",
    )
    assert details["backdrops"] == [f"/bd{i}.jpg" for i in range(10)]
    assert details["directors"] == [{"id": 2, "name": "Zach Cregger"}]
    assert {url.host for url in tmdb_server} == {"tmdb.test"}
    assert [url.path for url in tmdb_server] == ["/3/movie/1423191", "/3/movie/1423191/credits"]

    anime = asyncio.run(tmdb.get_media_details(129, "movie"))
    assert anime["title"] == "千と千尋の神隠し" and anime["is_anime"] is True
    assert (anime["title_zh"], anime["title_en"]) == ("千與千尋", "Spirited Away")


def test_base_url_comes_from_the_environment(monkeypatch):
    try:
        monkeypatch.setenv("TMDB_BASE_URL", "http://127.0.0.1:9999/3/")
        assert importlib.reload(tmdb).TMDB_BASE_URL == "http://127.0.0.1:9999/3"
        monkeypatch.setenv("TMDB_BASE_URL", "")
        assert importlib.reload(tmdb).TMDB_BASE_URL == "https://api.themoviedb.org/3"
    finally:
        monkeypatch.undo()
        importlib.reload(tmdb)
