"""The one total-score rule, and that every endpoint applies it."""
from routers import reviews

NO_SCORES = (None,) * 6


def test_computed_total_wins_over_overall_score():
    assert reviews.resolve_scores("movie", 8, 8, 8, 8, 8, 8, 2.0) == (8.0, 8.0, 8.0)


def test_overall_score_is_used_when_the_total_cannot_be_computed():
    assert reviews.resolve_scores("movie", *NO_SCORES, 7.5) == (None, None, 7.5)
    # One missing required dimension is enough to make the total uncomputable.
    assert reviews.resolve_scores("movie", 9, 9, 9, 9, None, 9, 7.5) == (9.0, None, 7.5)


def test_story_stays_optional():
    assert reviews.resolve_scores("movie", 8.5, 7.5, 9.5, 9.5, 9.0, None, None) == (8.0, 9.3, 8.9)


def test_series_keep_their_manual_score():
    assert reviews.resolve_scores("tv", 9, 9, 9, 9, 9, 9, 6.0) == (None, None, 6.0)
    assert reviews.resolve_scores("tv", 9, 9, 9, 9, 9, 9, None) == (None, None, None)


def test_no_scores_at_all():
    assert reviews.resolve_scores("movie", *NO_SCORES, None) == (None, None, None)


def test_has_review_text():
    assert reviews.has_review_text("寫了一些", [])
    assert not reviews.has_review_text("  \n ", [])
    assert not reviews.has_review_text(None, None)
    assert reviews.has_review_text(None, [{"season_number": 1, "review_text": "第一季"}])
    assert not reviews.has_review_text("", [{"season_number": 1, "review_text": " "}, "junk"])


def test_every_endpoint_reports_the_same_total_and_rating_order(add_film, client):
    computed = add_film(1, "Computed", scores=(9, 9, 9, 9, 9, 9), overall=2.0)
    logged = add_film(2, "Logged", scores=NO_SCORES, overall=9.5, text=None)
    unscored = add_film(3, "Unscored", scores=NO_SCORES, text=None)
    no_story = add_film(4, "No story", scores=(8.5, 7.5, 9.5, 9.5, 9.0, None))
    series = add_film(5, "Series", scores=(9, 9, 9, 9, 9, 9), overall=6.0, media_type="tv")
    expected = {computed: 9.0, logged: 9.5, unscored: None, no_story: 8.9, series: 6.0}

    def totals(rows):
        return {row["id"]: row["total_score"] for row in rows}

    assert totals(client.get("/api/reviews?limit=100").json()["reviews"]) == expected
    assert totals(client.get("/api/reviews?limit=100&view=summary").json()["reviews"]) == expected
    assert {i: client.get(f"/api/reviews/{i}").json()["total_score"] for i in expected} == expected
    assert totals(client.get("/api/library").json()["items"]) == expected

    for view in ("full", "summary"):
        rows = client.get(f"/api/reviews?sort=rating&limit=100&view={view}").json()["reviews"]
        # Highest first; a film with no score at all sorts last.
        assert [row["id"] for row in rows] == [logged, computed, no_story, series, unscored]


def test_full_list_uses_one_connection(add_film, client, query_log):
    for tmdb_id in (1, 2, 3):
        add_film(tmdb_id, f"Film {tmdb_id}", genres=("劇情",), watched=("2026-01-01",))
    query_log["reset"]()
    response = client.get("/api/reviews?limit=100")
    assert response.status_code == 200
    assert len(response.json()["reviews"]) == 3
    assert query_log["checkouts"] == 1
    # Liveness probe, count, page, then movies, genres, watch dates, episodes.
    assert len(query_log["statements"]) == 7
