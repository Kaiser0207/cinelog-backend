"""Changing one watch record in place: PUT /api/reviews/{id}/watch/{watch_id}."""
from tests.test_series_log import SERIES, entry, rows


def watch_ids(client, review_id):
    """{(day, season, first): id} for every record of the review."""
    detail = client.get(f"/api/reviews/{review_id}").json()
    return {(e["watched_date"], e["season"], e["episode_from"]): e["id"] for e in detail["watch_entries"]}


def logged_series(client, admin_headers, fake_tmdb, *entries):
    fake_tmdb[950] = SERIES
    review_id = None
    for body in entries:
        review_id = client.post("/api/log", json=body, headers=admin_headers).json()["review_id"]
    return review_id


def test_a_film_record_moves_to_another_day(client, admin_headers, add_film, db):
    review_id = add_film(1, "A Film", watched=["2026-01-01", "2026-02-02"])
    watch_id = watch_ids(client, review_id)[("2026-01-01", None, None)]
    response = client.put(
        f"/api/reviews/{review_id}/watch/{watch_id}", json={"watched_date": "2026-01-05"}, headers=admin_headers,
    )
    assert response.status_code == 200
    assert response.json() == {
        "id": watch_id, "watched_date": "2026-01-05", "season": None, "episode_from": None, "episode_to": None, "joined": 0,
    }
    assert rows(db) == [("2026-01-05", None, None, None), ("2026-02-02", None, None, None)]
    # The record is the same one, not a new one in its place.
    assert watch_ids(client, review_id)[("2026-01-05", None, None)] == watch_id
    assert client.get("/api/library").json()["items"][0]["watch_dates"] == ["2026-01-05", "2026-02-02"]


def test_a_film_record_cannot_land_on_a_day_already_recorded(client, admin_headers, add_film, db):
    review_id = add_film(1, "A Film", watched=["2026-01-01", "2026-02-02"])
    watch_id = watch_ids(client, review_id)[("2026-01-01", None, None)]
    url = f"/api/reviews/{review_id}/watch/{watch_id}"
    assert client.put(url, json={"watched_date": "2026-02-02"}, headers=admin_headers).status_code == 409
    assert rows(db) == [("2026-01-01", None, None, None), ("2026-02-02", None, None, None)]
    # Saving a record back onto its own day is not a clash.
    assert client.put(url, json={"watched_date": "2026-01-01"}, headers=admin_headers).status_code == 200


def test_a_film_record_takes_no_episodes(client, admin_headers, add_film, db):
    review_id = add_film(1, "A Film", watched=["2026-01-01"])
    watch_id = watch_ids(client, review_id)[("2026-01-01", None, None)]
    body = {"watched_date": "2026-01-01", "season": 1, "episode_from": 1, "episode_to": 2}
    assert client.put(f"/api/reviews/{review_id}/watch/{watch_id}", json=body, headers=admin_headers).status_code == 422
    assert rows(db) == [("2026-01-01", None, None, None)]


def test_the_episodes_and_the_day_of_a_series_record_change_together(client, admin_headers, fake_tmdb, db):
    review_id = logged_series(client, admin_headers, fake_tmdb, entry("2026-12-15", 1, 4), entry("2026-12-17", 7))
    watch_id = watch_ids(client, review_id)[("2026-12-15", 1, 1)]
    body = {"watched_date": "2026-12-14", "season": 2, "episode_from": 2, "episode_to": 3}
    response = client.put(f"/api/reviews/{review_id}/watch/{watch_id}", json=body, headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {
        "id": watch_id, "watched_date": "2026-12-14", "season": 2, "episode_from": 2, "episode_to": 3, "joined": 0,
    }
    assert rows(db) == [("2026-12-14", 2, 2, 3), ("2026-12-17", 1, 7, 7)]
    item = client.get("/api/library").json()["items"][0]
    assert item["episodes"] == [
        {"date": "2026-12-14", "season": 2, "from": 2, "to": 3}, {"date": "2026-12-17", "season": 1, "from": 7, "to": 7},
    ]


def test_a_run_moved_next_to_another_of_that_day_joins_it(client, admin_headers, fake_tmdb, db):
    review_id = logged_series(
        client, admin_headers, fake_tmdb,
        entry("2026-12-15", 1, 4), entry("2026-12-16", 5, 6), entry("2026-12-16", 1, season=2),
    )
    watch_id = watch_ids(client, review_id)[("2026-12-15", 1, 1)]
    body = {"watched_date": "2026-12-16", "season": 1, "episode_from": 1, "episode_to": 4}
    response = client.put(f"/api/reviews/{review_id}/watch/{watch_id}", json=body, headers=admin_headers)
    assert response.json() == {
        "id": watch_id, "watched_date": "2026-12-16", "season": 1, "episode_from": 1, "episode_to": 6, "joined": 1,
    }
    # The other season of that day is left as it was.
    assert rows(db) == [("2026-12-16", 1, 1, 6), ("2026-12-16", 2, 1, 1)]


def test_a_run_with_a_gap_stays_its_own_record(client, admin_headers, fake_tmdb, db):
    review_id = logged_series(client, admin_headers, fake_tmdb, entry("2026-12-15", 1, 2), entry("2026-12-16", 5, 6))
    watch_id = watch_ids(client, review_id)[("2026-12-15", 1, 1)]
    body = {"watched_date": "2026-12-16", "season": 1, "episode_from": 1, "episode_to": 3}
    assert client.put(f"/api/reviews/{review_id}/watch/{watch_id}", json=body, headers=admin_headers).json()["joined"] == 0
    assert rows(db) == [("2026-12-16", 1, 1, 3), ("2026-12-16", 1, 5, 6)]


def test_a_record_without_episodes_can_gain_them_or_just_move(client, admin_headers, fake_tmdb, add_film, db):
    review_id = add_film(950, "A Series", media_type="tv", watched=["2026-12-10", "2026-12-16"])
    ids = watch_ids(client, review_id)
    first = ids[("2026-12-10", None, None)]
    assert ("2026-12-16", None, None) in ids

    assert client.put(
        f"/api/reviews/{review_id}/watch/{first}", json={"watched_date": "2026-12-11"}, headers=admin_headers,
    ).status_code == 200
    # Two records that name no episodes cannot share a day.
    assert client.put(
        f"/api/reviews/{review_id}/watch/{first}", json={"watched_date": "2026-12-16"}, headers=admin_headers,
    ).status_code == 409
    assert rows(db) == [("2026-12-11", None, None, None), ("2026-12-16", None, None, None)]

    # Giving one its episodes on the other's day takes the bare one over.
    body = {"watched_date": "2026-12-16", "season": 1, "episode_from": 3, "episode_to": 4}
    response = client.put(f"/api/reviews/{review_id}/watch/{first}", json=body, headers=admin_headers)
    assert response.json()["joined"] == 1
    assert rows(db) == [("2026-12-16", 1, 3, 4)]


def test_a_record_that_names_episodes_keeps_naming_them(client, admin_headers, fake_tmdb, db):
    review_id = logged_series(client, admin_headers, fake_tmdb, entry("2026-12-15", 1, 4))
    watch_id = watch_ids(client, review_id)[("2026-12-15", 1, 1)]
    response = client.put(
        f"/api/reviews/{review_id}/watch/{watch_id}", json={"watched_date": "2026-12-14"}, headers=admin_headers,
    )
    assert response.status_code == 422
    assert rows(db) == [("2026-12-15", 1, 1, 4)]


def test_watch_edit_errors(client, admin_headers, fake_tmdb, add_film, db):
    review_id = add_film(1, "A Film", watched=["2026-01-01"])
    other_id = add_film(2, "Another", watched=["2026-03-03"])
    gone_id = add_film(3, "Gone", watched=["2026-04-04"], deleted=True)
    watch_id = watch_ids(client, review_id)[("2026-01-01", None, None)]
    other_watch = watch_ids(client, other_id)[("2026-03-03", None, None)]
    gone_watch = db("SELECT id FROM watch_history WHERE review_id = %s", (gone_id,))[0][0]
    url = f"/api/reviews/{review_id}/watch/{watch_id}"
    day = {"watched_date": "2026-01-09"}

    assert client.put(url, json=day).status_code in (401, 403)
    assert client.put(f"/api/reviews/999999/watch/{watch_id}", json=day, headers=admin_headers).status_code == 404
    assert client.put(f"/api/reviews/{review_id}/watch/999999", json=day, headers=admin_headers).status_code == 404
    # A record of another title is not reachable through this one.
    assert client.put(f"/api/reviews/{review_id}/watch/{other_watch}", json=day, headers=admin_headers).status_code == 404
    assert client.put(f"/api/reviews/{gone_id}/watch/{gone_watch}", json=day, headers=admin_headers).status_code == 404

    for bad in (
        {},
        {"watched_date": "not a day"},
        {"watched_date": "2026-01-09", "season": 1},
        {"watched_date": "2026-01-09", "season": 1, "episode_from": 5, "episode_to": 2},
        {"watched_date": "2026-01-09", "season": 1, "episode_from": 0, "episode_to": 2},
        {"watched_date": "2026-01-09", "episode_from": 1, "episode_to": 2},
    ):
        assert client.put(url, json=bad, headers=admin_headers).status_code == 422, bad
    assert rows(db) == [("2026-01-01", None, None, None), ("2026-03-03", None, None, None), ("2026-04-04", None, None, None)]
