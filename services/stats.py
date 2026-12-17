"""Statistics and the year-in-review cards, as pure functions.

Both take the library items (``id``, ``total_score``, ``genres``,
``directors``, ``watch_dates``; newest id first) and the current date, and
return plain data. Nothing here touches the database or the clock, so every
rule can be tested with hand-written items.

A year is defined by watch dates: a film watched in 2025 and again in 2026
belongs to both years, each counting only its own watches. A series (which
also carries ``episodes``: ``date``, ``season``) counts once per season, on the
last day of it, however many days that took; it belongs to the year of that
day. Films without a score never count towards averages or the score
distribution.
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, timedelta, timezone

# Asia/Taipei has been a fixed UTC+8 with no daylight saving since 1980, so a
# fixed offset is exact and needs no time zone database on the host.
TAIPEI = timezone(timedelta(hours=8))

BUCKETS = (
    ("10", lambda score: score >= 10),
    ("9+", lambda score: 9 <= score < 10),
    ("8+", lambda score: 8 <= score < 9),
    ("7+", lambda score: 7 <= score < 8),
    ("<7", lambda score: score < 7),
)


def taipei_today() -> date:
    return datetime.now(TAIPEI).date()


def _round1(value: float) -> float:
    return math.floor(value * 10 + 0.5) / 10


def _is_series(item: dict) -> bool:
    return item.get("media_type") == "tv"


def _counted_days(item: dict) -> list[str]:
    """The days a title counts as watched.

    A film counts every day it was watched. A series counts once for each
    season, dated the last day that season was watched: a season followed over
    ten evenings, or from one month into the next, is one viewing. Days stored
    without episode numbers count together, as one more season.
    """
    days = item["watch_dates"]
    if not _is_series(item):
        return days
    seasons_on: dict[str, set] = {}
    for run in item.get("episodes") or ():
        seasons_on.setdefault(run["date"], set()).add(run["season"])
    last: dict[int | None, str] = {}
    for day in days:
        for season in seasons_on.get(day, {None}):
            last[season] = max(day, last.get(season, ""))
    return sorted(last.values())


def _watches(items: list[dict]) -> list[tuple[str, dict]]:
    """Every (date, item) viewing, newest first."""
    pairs = [(day, item) for item in items for day in _counted_days(item)]
    return sorted(pairs, key=lambda pair: (pair[0], pair[1]["id"]), reverse=True)


def _ranked(names) -> list[tuple[str, int]]:
    """Counts, most frequent first; ties keep first-seen order."""
    return sorted(Counter(names).items(), key=lambda pair: -pair[1])


def _scored(items: list[dict]) -> list[dict]:
    return [item for item in items if item["total_score"] is not None]


def _average(items: list[dict]) -> float | None:
    scored = _scored(items)
    if not scored:
        return None
    return _round1(sum(item["total_score"] for item in scored) / len(scored))


def _buckets(items: list[dict]) -> list[tuple[str, list[dict]]]:
    scored = sorted(_scored(items), key=lambda item: -item["total_score"])
    return [(label, [item for item in scored if test(item["total_score"])]) for label, test in BUCKETS]


def _series_count(items: list[dict]) -> int:
    return sum(1 for item in items if _is_series(item))


def _rewatched(items: list[dict], watches: list[tuple[str, dict]]) -> list[dict]:
    # A series seen over several seasons was watched once, not rewatched.
    counts = Counter(item["id"] for _, item in watches if not _is_series(item))
    again = [{"id": item["id"], "count": counts[item["id"]]} for item in items if counts[item["id"]] > 1]
    return sorted(again, key=lambda entry: -entry["count"])[:4]


def _in_year(watches: list[tuple[str, dict]], year: str) -> list[tuple[str, dict]]:
    return [watch for watch in watches if watch[0].startswith(year + "-")]


def _films_of(items: list[dict], watches: list[tuple[str, dict]]) -> list[dict]:
    watched = {item["id"] for _, item in watches}
    return [item for item in items if item["id"] in watched]


def year_summaries(items: list[dict]) -> list[dict]:
    """Years that have any watch date, newest first."""
    watches = _watches(items)
    years = sorted({day[:4] for day, _ in watches}, reverse=True)
    summaries = []
    for year in years:
        in_year = _in_year(watches, year)
        titles = {item["id"]: item for _, item in in_year}
        summaries.append(
            {
                "year": year,
                "watches": len(in_year),
                "films": len(titles),
                "series": _series_count(list(titles.values())),
            }
        )
    return summaries


def build_stats(items: list[dict], year: str, today: date) -> dict:
    """The ``GET /api/stats`` payload for ``year`` (``"all"`` or ``"YYYY"``)."""
    all_watches = _watches(items)
    years = year_summaries(items)
    default_year = years[0]["year"] if years else None

    if year == "all":
        films, watches = items, all_watches
    else:
        watches = _in_year(all_watches, year)
        films = _films_of(items, watches)

    months_year = default_year if year == "all" else year
    months = []
    for month in range(1, 13):
        prefix = f"{months_year}-{month:02d}-"
        in_month = [watch for watch in all_watches if months_year and watch[0].startswith(prefix)]
        months.append({"month": month, "count": len(in_month), "ids": [item["id"] for _, item in in_month]})

    genres = []
    for name, count in _ranked(genre for item in films for genre in item["genres"])[:6]:
        genres.append(
            {"name": name, "count": count, "average": _average([item for item in films if name in item["genres"]])}
        )

    return {
        "year": year,
        "today": today.isoformat(),
        "current_year": str(today.year),
        "default_year": default_year,
        "years": years,
        "films": len(films),
        "series": _series_count(films),
        "watches": len(watches),
        "average": _average(films),
        "distribution": [
            {"label": label, "ids": [item["id"] for item in bucket]} for label, bucket in _buckets(films)
        ],
        "months_year": months_year,
        "months": months,
        "genres": genres,
        "directors": [
            {"name": name, "count": count}
            for name, count in _ranked(name for item in films for name in item["directors"])[:5]
        ],
        "rewatched": _rewatched(films, watches),
    }


def build_wrap(items: list[dict], year: str, today: date) -> dict | None:
    """The year-in-review cards for ``year``, or None when nothing was watched.

    Cards whose data would be too thin are left out, so a quiet year simply has
    fewer cards: one film gives two, and each further card has its own
    threshold below.
    """
    all_watches = _watches(items)
    watches = _in_year(all_watches, year)
    if not watches:
        return None
    films = _films_of(items, watches)
    scored = _scored(films)
    in_progress = year == str(today.year)
    count = len(watches)

    months_elapsed = today.month if in_progress else 12
    previous = str(int(year) - 1)
    previous_count = len(_in_year(all_watches, previous))
    compare = bool(previous_count) and not in_progress
    cards: list[dict] = [
        {
            "type": "total",
            "watches": count,
            "films": len(films),
            "series": _series_count(films),
            "per_month": _round1(count / months_elapsed) if count >= 3 else None,
            "prev_year": previous if compare else None,
            "diff": count - previous_count if compare else None,
        }
    ]

    if scored:
        best = max(scored, key=lambda item: item["total_score"])
        cards.append(
            {
                "type": "top",
                "id": best["id"],
                "watched_on": max(day for day, item in watches if item["id"] == best["id"]),
                "only_one": len(films) == 1,
            }
        )

    if 2 <= len(films) <= 4:
        cards.append({"type": "films", "ids": [item["id"] for item in films[:5]]})

    by_month = Counter(int(day[5:7]) for day, _ in watches)
    if count >= 6 and len(by_month) >= 2:
        month = max(sorted(by_month), key=lambda m: by_month[m])
        in_month = [item["id"] for day, item in watches if int(day[5:7]) == month]
        cards.append({"type": "busiest", "month": month, "count": by_month[month], "ids": in_month[:5]})

    if len(films) >= 5:
        ranked = _ranked(genre for item in films for genre in item["genres"])[:5]
        if ranked:
            cards.append({"type": "genres", "items": [{"name": name, "count": n} for name, n in ranked]})

    rewatched = _rewatched(films, watches)
    if rewatched:
        cards.append({"type": "rewatch", "items": rewatched})

    if len(scored) >= 5:
        lowest = min(reversed(scored), key=lambda item: item["total_score"])
        cards.append(
            {
                "type": "habit",
                "average": _average(films),
                "lowest_id": lowest["id"],
                "lowest_score": lowest["total_score"],
                "distribution": [{"label": label, "count": len(bucket)} for label, bucket in _buckets(films)],
            }
        )

    return {
        "year": year,
        "in_progress": in_progress,
        "as_of": today.isoformat() if in_progress else f"{year}-12-31",
        "cards": cards,
    }
