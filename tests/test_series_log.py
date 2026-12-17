"""Logging episodes of a series: POST /api/log with media_type "tv"."""
from datetime import date

from services import stats

SERIES = {
    "tmdb_id": 950, "title": "A Series", "title_zh": "某影集", "title_en": "A Series",
    "original_title": "A Series", "poster_path": "/series.jpg", "backdrop_path": "/sbd.jpg",
    "release_date": "2026-04-28", "overview": "Ten episodes.", "runtime": None,
    "genres": [{"id": 18, "name": "劇情"}], "backdrops": ["/s1.jpg"],
    "cast": [{"id": 1, "name": "Actor One"}], "directors": [{"id": 2, "name": "Showrunner"}],
    "writers": [], "media_type": "tv", "is_anime": False,
    "number_of_seasons": 2, "number_of_episodes": 18,
    "seasons": [
        {"season_number": 1, "name": "Season 1", "episode_count": 10},
        {"season_number": 2, "name": "Season 2", "episode_count": 8},
    ],
}


def entry(day, first, last=None, season=1, **extra):
    return {
        "tmdb_id": 950, "media_type": "tv", "watched_date": day,
        "season": season, "episode_from": first, "episode_to": first if last is None else last, **extra,
    }


def rows(db):
    return db(
        "SELECT watched_date::text, season_number, episode_from, episode_to "
        "FROM watch_history ORDER BY watched_date, season_number, episode_from"
    )


def test_a_new_series_is_created_with_its_first_episodes(client, admin_headers, fake_tmdb, db):
    fake_tmdb[950] = SERIES
    response = client.post("/api/log", json=entry("2026-12-16", 5, 9), headers=admin_headers)
    assert response.status_code == 201
    review_id = response.json()["review_id"]
    assert response.json() == {"review_id": review_id, "created": True, "watch_count": 1}
    assert rows(db) == [("2026-12-16", 1, 5, 9)]

    item = client.get("/api/library").json()["items"][0]
    assert (item["id"], item["media_type"], item["has_review"], item["total_score"]) == (review_id, "tv", False, None)
    assert item["watch_dates"] == ["2026-12-16"]
    assert item["episodes"] == [{"date": "2026-12-16", "season": 1, "from": 5, "to": 9}]
    assert item["seasons"] == [
        {"season_number": 1, "name": "Season 1", "episode_count": 10},
        {"season_number": 2, "name": "Season 2", "episode_count": 8},
    ]
    assert item["number_of_episodes"] == 18


def test_the_next_day_adds_a_day_and_the_count_is_in_days(client, admin_headers, fake_tmdb, db):
    fake_tmdb[950] = SERIES
    review_id = client.post("/api/log", json=entry("2026-12-16", 5, 9), headers=admin_headers).json()["review_id"]
    response = client.post("/api/log", json=entry("2026-12-17", 10), headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {"review_id": review_id, "created": False, "watch_count": 2}
    assert rows(db) == [("2026-12-16", 1, 5, 9), ("2026-12-17", 1, 10, 10)]

    detail = client.get(f"/api/reviews/{review_id}").json()
    assert detail["watch_dates"] == ["2026-12-16", "2026-12-17"]
    assert [(e["watched_date"], e["season"], e["episode_from"], e["episode_to"]) for e in detail["watch_entries"]] == [
        ("2026-12-16", 1, 5, 9), ("2026-12-17", 1, 10, 10),
    ]
    assert all(isinstance(e["id"], int) for e in detail["watch_entries"])


def test_runs_on_the_same_day_join_when_they_touch(client, admin_headers, fake_tmdb, db):
    fake_tmdb[950] = SERIES
    log = lambda body: client.post("/api/log", json=body, headers=admin_headers)  # noqa: E731
    log(entry("2026-12-16", 5, 7))
    assert log(entry("2026-12-16", 8, 9)).json()["watch_count"] == 1      # adjacent
    assert rows(db) == [("2026-12-16", 1, 5, 9)]
    log(entry("2026-12-16", 4, 6))                                         # overlapping
    assert rows(db) == [("2026-12-16", 1, 4, 9)]
    log(entry("2026-12-16", 5, 6))                                         # already inside
    assert rows(db) == [("2026-12-16", 1, 4, 9)]


def test_a_gap_or_another_season_stays_a_separate_run_on_one_day(client, admin_headers, fake_tmdb, db):
    fake_tmdb[950] = SERIES
    log = lambda body: client.post("/api/log", json=body, headers=admin_headers)  # noqa: E731
    log(entry("2026-12-16", 1, 2))
    log(entry("2026-12-16", 6))
    log(entry("2026-12-16", 1, season=2))
    assert rows(db) == [("2026-12-16", 1, 1, 2), ("2026-12-16", 1, 6, 6), ("2026-12-16", 2, 1, 1)]
    # A run that bridges two others leaves one row.
    assert log(entry("2026-12-16", 3, 5)).json()["watch_count"] == 1
    assert rows(db) == [("2026-12-16", 1, 1, 6), ("2026-12-16", 2, 1, 1)]

    item = client.get("/api/library").json()["items"][0]
    assert item["watch_dates"] == ["2026-12-16"]
    assert [(e["season"], e["from"], e["to"]) for e in item["episodes"]] == [(1, 1, 6), (2, 1, 1)]


def test_a_plain_date_from_the_editor_is_filled_in(client, admin_headers, fake_tmdb, add_film, db):
    review_id = add_film(950, "A Series", media_type="tv", watched=["2026-12-16"])
    response = client.post("/api/log", json=entry("2026-12-16", 3, 4), headers=admin_headers)
    assert response.json() == {"review_id": review_id, "created": False, "watch_count": 1}
    assert rows(db) == [("2026-12-16", 1, 3, 4)]


def test_score_and_colour_of_an_existing_series_are_left_alone(client, admin_headers, fake_tmdb, add_film, db):
    add_film(950, "A Series", media_type="tv", overall=9.0, scores=(None,) * 6)
    client.post("/api/log", json=entry("2026-12-17", 1, overall_score=2.0), headers=admin_headers)
    assert db("SELECT overall_score FROM reviews") == [(9.0,)]


def test_series_entries_are_validated(app_db, client, admin_headers, fake_tmdb):
    fake_tmdb[950] = SERIES
    post = lambda body: client.post("/api/log", json=body, headers=admin_headers).status_code  # noqa: E731
    assert post({"tmdb_id": 950, "media_type": "tv", "watched_date": "2026-12-17"}) == 422
    assert post({"tmdb_id": 950, "media_type": "tv", "watched_date": "2026-12-17", "season": 1, "episode_from": 3}) == 422
    assert post(entry("2026-12-17", 5, 4)) == 422
    assert post(entry("2026-12-17", 0)) == 422
    assert post({"tmdb_id": 900, "watched_date": "2026-12-17", "season": 1, "episode_from": 1, "episode_to": 1}) == 422
    assert post(entry("2026-12-17", 1, season=0)) == 201          # specials


def test_a_film_id_cannot_be_logged_as_a_series_or_the_reverse(client, admin_headers, fake_tmdb, add_film):
    add_film(950, "A Film")
    response = client.post("/api/log", json=entry("2026-12-17", 1), headers=admin_headers)
    assert (response.status_code, "film" in response.json()["detail"]) == (409, True)
    add_film(951, "A Series", media_type="tv")
    response = client.post("/api/log", json={"tmdb_id": 951, "watched_date": "2026-12-17"}, headers=admin_headers)
    assert (response.status_code, "series" in response.json()["detail"]) == (409, True)


def test_editing_the_dates_keeps_the_episodes(client, admin_headers, fake_tmdb, db):
    fake_tmdb[950] = SERIES
    log = lambda body: client.post("/api/log", json=body, headers=admin_headers)  # noqa: E731
    review_id = log(entry("2026-12-15", 1, 4)).json()["review_id"]
    log(entry("2026-12-16", 5, 6))
    log(entry("2026-12-16", 1, season=2))
    log(entry("2026-12-17", 7))
    url = f"/api/reviews/{review_id}"

    # Saving the same dates back, as any edit of the review does, changes nothing.
    same = ["2026-12-15", "2026-12-16", "2026-12-17"]
    assert client.put(url, json={"watch_dates": same}, headers=admin_headers).status_code == 200
    assert rows(db) == [("2026-12-15", 1, 1, 4), ("2026-12-16", 1, 5, 6), ("2026-12-16", 2, 1, 1), ("2026-12-17", 1, 7, 7)]

    # Dropping a day drops its episodes; a new day comes in as a plain date.
    client.put(url, json={"watch_dates": ["2026-12-16", "2026-12-17", "2026-12-20"]}, headers=admin_headers)
    assert rows(db) == [("2026-12-16", 1, 5, 6), ("2026-12-16", 2, 1, 1), ("2026-12-17", 1, 7, 7), ("2026-12-20", None, None, None)]

    # An edit that does not mention the dates leaves them alone.
    client.put(url, json={"review_text": "看完了"}, headers=admin_headers)
    assert len(rows(db)) == 4


def test_film_dates_are_still_rewritten_as_given(client, admin_headers, add_film, db):
    review_id = add_film(1, "A Film", watched=["2026-01-01", "2026-02-02"])
    client.put(f"/api/reviews/{review_id}", json={"watch_dates": ["2026-02-02", "2026-02-02", "2026-03-03"]}, headers=admin_headers)
    assert rows(db) == [("2026-02-02", None, None, None), ("2026-02-02", None, None, None), ("2026-03-03", None, None, None)]


def _series(days_and_seasons, **extra):
    """A library item for a series: [(day, season)], season None for a day without episode numbers."""
    return {
        "id": 2, "media_type": "tv", "total_score": None, "genres": ["劇情"], "directors": ["S"],
        "watch_dates": list(dict.fromkeys(day for day, _ in days_and_seasons)),
        "episodes": [{"date": day, "season": season, "from": 1, "to": 1} for day, season in days_and_seasons if season is not None],
        **extra,
    }


def test_a_season_followed_over_several_days_is_one_viewing():
    film = {"id": 1, "media_type": "movie", "total_score": 8.0, "watch_dates": ["2026-03-01", "2026-05-01"], "genres": ["劇情"], "directors": ["D"]}
    series = _series([("2026-12-15", 1), ("2026-12-16", 1), ("2026-12-17", 1)])
    today = date(2026, 12, 17)
    payload = stats.build_stats([series, film], "2026", today)
    assert (payload["films"], payload["series"], payload["watches"]) == (2, 1, 3)
    assert payload["rewatched"] == [{"id": 1, "count": 2}]
    assert payload["years"] == [{"year": "2026", "watches": 3, "films": 2, "series": 1}]
    assert payload["months"][11] == {"month": 12, "count": 1, "ids": [2]}

    total = stats.build_wrap([series, film], "2026", today)["cards"][0]
    assert (total["type"], total["watches"], total["films"], total["series"]) == ("total", 3, 2, 1)


def test_a_series_counts_once_per_season():
    today = date(2027, 1, 20)
    # Two seasons in one month: two. One of them on the very same day as the other: still two.
    two_seasons = _series([("2026-12-01", 1), ("2026-12-05", 1), ("2026-12-05", 2), ("2026-12-09", 2)])
    assert stats.build_stats([two_seasons], "2026", today)["months"][11] == {"month": 12, "count": 2, "ids": [2, 2]}

    # One season from one month into the next: once, on the last day, and so in that day's year.
    across = _series([("2026-12-30", 1), ("2026-12-31", 1), ("2027-01-01", 1), ("2027-01-02", 1)])
    payload = stats.build_stats([across], "all", today)
    assert payload["watches"] == 1
    assert payload["years"] == [{"year": "2027", "watches": 1, "films": 1, "series": 1}]
    assert payload["rewatched"] == []
    assert stats.build_wrap([across], "2026", today) is None
    assert stats.build_stats([across], "2027", today)["months"][0] == {"month": 1, "count": 1, "ids": [2]}

    # Days kept without episode numbers count together as one more season, apart from the numbered ones.
    plain = _series([("2026-11-02", None), ("2026-11-09", None), ("2026-11-20", 1), ("2026-12-01", None)])
    months = stats.build_stats([plain], "2026", today)["months"]
    assert (months[10]["count"], months[11]["count"]) == (1, 1)


def test_the_year_in_review_dates_a_series_by_its_last_day():
    today = date(2027, 1, 20)
    series = _series([("2026-12-14", 1), ("2026-12-16", 1)], total_score=9.0)
    cards = {card["type"]: card for card in stats.build_wrap([series], "2026", today)["cards"]}
    assert cards["total"]["watches"] == 1
    assert cards["top"]["watched_on"] == "2026-12-16"


def test_logging_refreshes_the_episode_counts_of_a_series_still_airing(client, admin_headers, fake_tmdb, db):
    fake_tmdb[950] = {**SERIES, "number_of_episodes": 6, "seasons": [{"season_number": 1, "name": "Season 1", "episode_count": 6}]}
    client.post("/api/log", json=entry("2026-12-10", 1, 6), headers=admin_headers)
    assert client.get("/api/library").json()["items"][0]["seasons"] == [{"season_number": 1, "name": "Season 1", "episode_count": 6}]
    title, poster = db("SELECT title, poster_path FROM movies")[0]

    # Two more episodes and a second season have appeared since; so has a new poster and title.
    fake_tmdb[950] = {**SERIES, "title": "Renamed", "poster_path": "/other.jpg"}
    client.post("/api/log", json=entry("2026-12-17", 7), headers=admin_headers)
    item = client.get("/api/library").json()["items"][0]
    assert [season["episode_count"] for season in item["seasons"]] == [10, 8]
    assert item["number_of_episodes"] == 18
    # Only the counts are refreshed: the title and poster (and the colours taken from it) stay.
    assert db("SELECT title, poster_path FROM movies") == [(title, poster)]


def test_a_catalogue_that_cannot_be_reached_does_not_stop_the_log(client, admin_headers, fake_tmdb, db):
    fake_tmdb[950] = SERIES
    review_id = client.post("/api/log", json=entry("2026-12-16", 5, 9), headers=admin_headers).json()["review_id"]
    del fake_tmdb[950]
    response = client.post("/api/log", json=entry("2026-12-17", 10), headers=admin_headers)
    assert response.json() == {"review_id": review_id, "created": False, "watch_count": 2}
    assert [season["episode_count"] for season in client.get("/api/library").json()["items"][0]["seasons"]] == [10, 8]


def test_a_film_log_does_not_ask_the_catalogue_again(client, admin_headers, fake_tmdb, add_film, monkeypatch):
    add_film(900, "New Film")

    async def boom(*args, **kwargs):
        raise AssertionError("the catalogue must not be asked when an existing film is logged")

    from services import tmdb as tmdb_service
    monkeypatch.setattr(tmdb_service, "get_media_details", boom)
    assert client.post("/api/log", json={"tmdb_id": 900, "watched_date": "2026-12-17"}, headers=admin_headers).status_code == 200
