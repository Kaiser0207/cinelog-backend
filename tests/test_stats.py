"""Statistics and year-in-review rules, on hand-written libraries."""
from datetime import date

from routers import library
from services import stats

TODAY = date(2026, 12, 17)


def film(film_id, score=8.0, dates=(), genres=("劇情",), directors=("Director",)):
    return {
        "id": film_id, "total_score": score, "watch_dates": sorted(dates),
        "genres": list(genres), "directors": list(directors),
    }


def old_keys(total_card):
    """The total card without the title counts added for series (covered in test_series_log)."""
    return {key: value for key, value in total_card.items() if key not in ("films", "series")}


def cards(items, year, today=TODAY):
    wrap = stats.build_wrap(items, year, today)
    return {card["type"]: card for card in wrap["cards"]}, [card["type"] for card in wrap["cards"]], wrap


def test_wrap_with_a_single_film():
    by_type, order, wrap = cards([film(1, 9.0, ["2024-05-02"])], "2024")
    assert order == ["total", "top"]
    assert old_keys(by_type["total"]) == {"type": "total", "watches": 1, "per_month": None, "prev_year": None, "diff": None}
    assert by_type["top"] == {"type": "top", "id": 1, "watched_on": "2024-05-02", "only_one": True}
    assert (wrap["year"], wrap["in_progress"], wrap["as_of"]) == ("2024", False, "2024-12-31")


def test_wrap_with_two_to_four_films_lists_them():
    items = [
        film(4, 7.0, ["2025-03-01"]), film(3, 9.5, ["2025-01-10", "2024-12-31"]),
        film(2, 8.0, ["2025-02-01"]), film(1, 6.0, ["2024-06-01"]),
    ]
    by_type, order, _ = cards(items, "2025")
    assert order == ["total", "top", "films"]
    assert by_type["films"] == {"type": "films", "ids": [4, 3, 2]}
    # Three watches is the threshold for a monthly figure; 3 / 12 rounds to 0.3.
    assert old_keys(by_type["total"]) == {"type": "total", "watches": 3, "per_month": 0.3, "prev_year": "2024", "diff": 1}
    assert by_type["top"] == {"type": "top", "id": 3, "watched_on": "2025-01-10", "only_one": False}


def test_wrap_with_five_or_more_films_has_every_card():
    items = [
        film(6, 10.0, ["2025-07-04", "2025-07-20"], ("劇情", "犯罪")),
        film(5, 9.2, ["2025-07-05"], ("劇情",)),
        film(4, 8.4, ["2025-07-06"], ("喜劇",)),
        film(3, 7.1, ["2025-08-01"], ("劇情", "喜劇")),
        film(2, 5.5, ["2025-08-02"], ("恐怖",)),
        film(1, 5.5, ["2025-09-09"], ("恐怖",)),
    ]
    by_type, order, _ = cards(items, "2025")
    assert order == ["total", "top", "busiest", "genres", "rewatch", "habit"]
    assert by_type["total"]["watches"] == 7 and by_type["total"]["per_month"] == 0.6
    assert by_type["busiest"] == {"type": "busiest", "month": 7, "count": 4, "ids": [6, 4, 5, 6]}
    assert by_type["genres"]["items"] == [
        {"name": "劇情", "count": 3}, {"name": "喜劇", "count": 2}, {"name": "恐怖", "count": 2}, {"name": "犯罪", "count": 1},
    ]
    assert by_type["rewatch"] == {"type": "rewatch", "items": [{"id": 6, "count": 2}]}
    assert by_type["habit"] == {
        "type": "habit", "average": 7.6, "lowest_id": 1, "lowest_score": 5.5,
        "distribution": [
            {"label": "10", "count": 1}, {"label": "9+", "count": 1}, {"label": "8+", "count": 1},
            {"label": "7+", "count": 1}, {"label": "<7", "count": 2},
        ],
    }


def test_busiest_month_needs_six_watches_over_two_months():
    one_month = [film(i, 8.0, [f"2025-03-{i:02d}"]) for i in range(1, 8)]
    assert "busiest" not in cards(one_month, "2025")[1]
    five = [film(i, 8.0, [f"2025-0{i}-01"]) for i in range(1, 6)]
    assert "busiest" not in cards(five, "2025")[1]
    tie = [film(i, 8.0, [f"2025-0{1 + i % 2}-0{i}"]) for i in range(1, 7)]
    # A tie goes to the earlier month.
    assert cards(tie, "2025")[0]["busiest"]["month"] == 1


def test_a_film_rewatched_in_another_year_counts_in_both():
    items = [film(2, 9.0, ["2025-11-01", "2026-02-01"]), film(1, 7.0, ["2026-03-01"])]
    by_2025, order_2025, _ = cards(items, "2025")
    by_2026, order_2026, _ = cards(items, "2026", date(2027, 1, 1))
    assert order_2025 == ["total", "top"] and by_2025["top"]["watched_on"] == "2025-11-01"
    assert order_2026 == ["total", "top", "films"] and by_2026["top"]["watched_on"] == "2026-02-01"
    # One watch per year: watched twice overall, but not rewatched within either year.
    assert stats.build_stats(items, "2025", TODAY)["rewatched"] == []
    assert stats.build_stats(items, "all", TODAY)["rewatched"] == [{"id": 2, "count": 2}]
    assert stats.build_stats(items, "2025", TODAY)["films"] == 1
    assert [y["films"] for y in stats.build_stats(items, "all", TODAY)["years"]] == [2, 1]


def test_year_in_progress():
    items = [film(3, 9.0, ["2026-01-05"]), film(2, 8.0, ["2026-02-05"]), film(1, 7.0, ["2026-03-01", "2025-05-05"])]
    by_type, _, wrap = cards(items, "2026", date(2026, 3, 10))
    assert (wrap["in_progress"], wrap["as_of"]) == (True, "2026-03-10")
    # Divided by the months elapsed so far, and never compared with last year.
    assert old_keys(by_type["total"]) == {"type": "total", "watches": 3, "per_month": 1.0, "prev_year": None, "diff": None}
    finished = cards(items, "2026", date(2027, 3, 10))
    assert finished[2]["in_progress"] is False
    assert old_keys(finished[0]["total"]) == {"type": "total", "watches": 3, "per_month": 0.3, "prev_year": "2025", "diff": 2}


def test_previous_year_without_watches_gives_no_comparison():
    by_type, _, _ = cards([film(1, 8.0, ["2025-01-01", "2023-01-01"])], "2025")
    assert (by_type["total"]["prev_year"], by_type["total"]["diff"]) == (None, None)


def test_films_without_a_score_are_left_out_of_score_cards():
    unscored_only = [film(1, None, ["2025-01-01"])]
    assert cards(unscored_only, "2025")[1] == ["total"]

    items = [film(i, 8.0 if i > 1 else None, [f"2025-0{i}-01"]) for i in range(5, 0, -1)]
    by_type, order, _ = cards(items, "2025")
    # Five films give the genre card, but only four have a score.
    assert order == ["total", "top", "genres"]
    # Equal scores: the newest entry is shown.
    assert by_type["top"]["id"] == 5

    summary = stats.build_stats(items, "2025", TODAY)
    assert summary["average"] == 8.0
    assert sum(len(bucket["ids"]) for bucket in summary["distribution"]) == 4
    assert stats.build_stats(unscored_only, "2025", TODAY)["average"] is None


def test_films_without_watch_dates_only_count_in_all_time():
    items = [film(2, 9.0, []), film(1, 7.0, ["2025-04-04"])]
    everything = stats.build_stats(items, "all", TODAY)
    assert (everything["films"], everything["watches"], everything["average"]) == (2, 1, 8.0)
    assert everything["years"] == [{"year": "2025", "watches": 1, "films": 1, "series": 0}]
    assert stats.build_stats(items, "2025", TODAY)["films"] == 1
    assert stats.build_wrap(items, "2026", TODAY) is None
    assert stats.build_wrap([film(1, 9.0, [])], "2025", TODAY) is None


def test_stats_payload():
    items = [
        film(5, 10.0, ["2026-07-01", "2026-07-15", "2026-08-01"], ("劇情", "犯罪"), ("Ann",)),
        film(4, 9.5, ["2026-07-02"], ("劇情",), ("Ann",)),
        film(3, 9.0, ["2025-12-31"], ("喜劇",), ("Bob",)),
        film(2, 6.9, ["2025-01-01", "2025-01-02"], ("喜劇",), ("Cy", "Bob")),
        film(1, None, [], ("恐怖",), ()),
    ]
    summary = stats.build_stats(items, "all", TODAY)
    assert (summary["year"], summary["today"], summary["current_year"], summary["default_year"]) == (
        "all", "2026-12-17", "2026", "2026",
    )
    assert summary["years"] == [
        {"year": "2026", "watches": 4, "films": 2, "series": 0},
        {"year": "2025", "watches": 3, "films": 2, "series": 0},
    ]
    assert (summary["films"], summary["watches"], summary["average"]) == (5, 7, 8.9)
    assert summary["distribution"] == [
        {"label": "10", "ids": [5]}, {"label": "9+", "ids": [4, 3]}, {"label": "8+", "ids": []},
        {"label": "7+", "ids": []}, {"label": "<7", "ids": [2]},
    ]
    # All-time shows the months of the newest year that has watches.
    assert summary["months_year"] == "2026"
    assert len(summary["months"]) == 12
    assert summary["months"][6] == {"month": 7, "count": 3, "ids": [5, 4, 5]}
    assert summary["months"][7] == {"month": 8, "count": 1, "ids": [5]}
    assert summary["months"][0] == {"month": 1, "count": 0, "ids": []}
    assert summary["genres"] == [
        {"name": "劇情", "count": 2, "average": 9.8}, {"name": "喜劇", "count": 2, "average": 8.0},
        {"name": "犯罪", "count": 1, "average": 10.0}, {"name": "恐怖", "count": 1, "average": None},
    ]
    assert summary["directors"] == [
        {"name": "Ann", "count": 2}, {"name": "Bob", "count": 2}, {"name": "Cy", "count": 1},
    ]
    assert summary["rewatched"] == [{"id": 5, "count": 3}, {"id": 2, "count": 2}]

    last_year = stats.build_stats(items, "2025", TODAY)
    assert (last_year["films"], last_year["watches"], last_year["months_year"]) == (2, 3, "2025")
    assert last_year["months"][0]["ids"] == [2, 2] and last_year["months"][11]["ids"] == [3]
    assert last_year["rewatched"] == [{"id": 2, "count": 2}]

    empty = stats.build_stats([], "all", TODAY)
    assert (empty["default_year"], empty["months_year"], empty["average"], empty["years"]) == (None, None, None, [])
    assert [month["count"] for month in empty["months"]] == [0] * 12


def test_lists_are_capped():
    items = [film(i, 8.0, ["2026-01-01", "2026-02-02"], (f"類型{i}",), (f"導演{i}",)) for i in range(8, 0, -1)]
    summary = stats.build_stats(items, "all", TODAY)
    assert (len(summary["genres"]), len(summary["directors"]), len(summary["rewatched"])) == (6, 5, 4)
    by_type, _, _ = cards(items, "2026", date(2027, 1, 1))
    assert (len(by_type["genres"]["items"]), len(by_type["rewatch"]["items"]), len(by_type["busiest"]["ids"])) == (5, 4, 5)


def test_taipei_date_is_ahead_of_utc_in_the_evening():
    assert stats.TAIPEI.utcoffset(None).total_seconds() == 8 * 3600


def test_stats_endpoints_use_the_injected_date(add_film, client, monkeypatch):
    add_film(1, "A", scores=(9, 9, 9, 9, 9, 9), watched=("2026-12-30", "2025-01-01"), genres=("劇情",), directors=("Ann",))
    add_film(2, "B", scores=(None,) * 6, watched=(), text=None)
    monkeypatch.setattr(library, "current_date", lambda: date(2027, 1, 5))

    summary = client.get("/api/stats").json()
    assert (summary["year"], summary["today"], summary["current_year"], summary["default_year"]) == (
        "all", "2027-01-05", "2027", "2026",
    )
    assert (summary["films"], summary["watches"], summary["average"]) == (2, 2, 9.0)
    assert client.get("/api/stats?year=2026").json()["films"] == 1
    assert client.get("/api/stats?year=1999").json()["films"] == 0
    assert client.get("/api/stats?year=abcd").status_code == 422

    wrap = client.get("/api/stats/wrap?year=2026").json()
    assert (wrap["in_progress"], wrap["as_of"]) == (False, "2026-12-31")
    assert [card["type"] for card in wrap["cards"]] == ["total", "top"]
    assert wrap["cards"][0]["prev_year"] == "2025"

    monkeypatch.setattr(library, "current_date", lambda: date(2026, 12, 31))
    assert client.get("/api/stats/wrap?year=2026").json()["in_progress"] is True
    assert client.get("/api/stats/wrap?year=2030").status_code == 404
    assert client.get("/api/stats/wrap").status_code == 422
    assert client.get("/api/stats/wrap?year=26").status_code == 422
