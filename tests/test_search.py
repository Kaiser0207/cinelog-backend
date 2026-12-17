"""GET /api/search: which fields matched and the snippet around the hit."""
import json

import pytest

from routers import library

REVIEW = "看完之後一直在想結局。" * 6 + "導演扎克·克雷格（Zach Cregger）這次把節奏壓得很緊，" + "尤其是最後三十分鐘。" * 6


@pytest.fixture
def films(add_film, db):
    resident = add_film(
        1, "Resident Evil", text=REVIEW, overview="醫療快遞員布萊恩被捲入一場生存競賽。",
        directors=("Zach Cregger",), cast=("Austin Abrams",),
    )
    db("UPDATE movies SET title_zh = '惡靈古堡：爆發夜', original_title = 'Resident Evil' WHERE tmdb_id = 1")
    tony = add_film(
        2, "Tony", text="A film about food.", overview="Tony is the resident chef of a small kitchen.",
        directors=("Matt Johnson",), cast=("Antonio Banderas", "Dominic Sessa"),
    )
    add_film(3, "Resident Alien", deleted=True)
    return {"resident": resident, "tony": tony}


def search(client, q):
    response = client.get("/api/search", params={"q": q})
    assert response.status_code == 200
    return response.json()


def test_title_matches_come_first_and_deleted_films_are_left_out(films, client):
    payload = search(client, "RESIDENT")
    assert (payload["query"], payload["total"]) == ("RESIDENT", 2)
    first, second = payload["results"]
    assert first == {"id": films["resident"], "fields": ["title"], "snippet": None}
    assert (second["id"], second["fields"]) == (films["tony"], ["overview"])
    assert second["snippet"] == "Tony is the resident chef of a small kitchen."


def test_review_text_match_gives_a_snippet_around_the_hit(films, client):
    payload = search(client, "克雷格")
    (result,) = payload["results"]
    assert (result["id"], result["fields"]) == (films["resident"], ["review"])
    snippet = result["snippet"]
    assert "克雷格" in snippet and snippet.startswith("…") and snippet.endswith("…")
    assert len(snippet) <= 2 * library.SNIPPET_RADIUS + len("克雷格") + 2
    assert snippet.strip("…") in REVIEW


def test_fields_list_every_place_that_matched(films, client):
    (result,) = search(client, "zach")["results"]
    assert result["fields"] == ["review", "director"]
    (cast,) = search(client, "banderas")["results"]
    assert cast == {"id": films["tony"], "fields": ["cast"], "snippet": None}
    (zh,) = search(client, "爆發夜")["results"]
    assert zh == {"id": films["resident"], "fields": ["title"], "snippet": None}
    (overview,) = search(client, "布萊恩")["results"]
    assert overview["fields"] == ["overview"] and "布萊恩" in overview["snippet"]


def test_season_reviews_count_as_review_text(add_film, db, client):
    series = add_film(5, "Severance", media_type="tv", text=None)
    db(
        "UPDATE reviews SET season_reviews = %s WHERE id = %s",
        (json.dumps([{"season_number": 1, "review_text": "第一季冷冽又精準。"}]), series),
    )
    (result,) = search(client, "冷冽")["results"]
    assert result == {"id": series, "fields": ["review"], "snippet": "第一季冷冽又精準。"}


def test_wildcards_and_json_keys_are_not_matches(add_film, films, client):
    literal = add_film(7, "Percent", overview="100% pure", text=None)
    add_film(8, "Words", overview="100 percent", text=None)
    add_film(9, "Under_score", text=None)
    assert [result["id"] for result in search(client, "100%")["results"]] == [literal]
    assert [result["fields"] for result in search(client, "r_s")["results"]] == [["title"]]
    # "name" and "profile_path" are keys of the stored cast JSON, not content.
    assert search(client, "name")["total"] == 0
    assert search(client, "profile_path")["results"] == []


def test_query_validation_and_rate_limit(films, client, monkeypatch):
    for bad in ("a", "  a  ", "x" * 201):
        assert client.get("/api/search", params={"q": bad}).status_code == 422
    assert client.get("/api/search").status_code == 422
    assert search(client, "  tony ")["query"] == "tony"

    monkeypatch.setattr(library, "check_rate_limit", lambda *args, **kwargs: False)
    assert client.get("/api/search", params={"q": "tony"}).status_code == 429
