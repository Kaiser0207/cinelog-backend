"""Endpoints behind the redesigned client: the whole library in one response,
statistics derived from it, text search, the quick diary entry and swatches.

The library is small (one row per film) and read on every page, so it is built
by a single query, cached in-process and revalidated with an ETag. Everything
here is additive; the original ``/api/reviews`` endpoints are untouched.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import date, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import Query as QueryParam
from fastapi.responses import JSONResponse, Response

from database import db_conn
from models import LogEntry
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip
from routers import watchlist
from routers.auth import verify_admin
from routers.reviews import _upsert_movie_sync, has_review_text, resolve_scores
from services import library_cache, poster_colors, stats
from services import tmdb as tmdb_service
from services.poster_store import ensure_poster_colors, preview_poster_colors

router = APIRouter(tags=["library"])

SCORE_KEYS = ("emotion", "pacing", "acting", "cinematography", "soundtrack", "story")
CAST_LIMIT = 6
# How long a watch may wait for the catalogue while a series' episode counts are refreshed.
SEASONS_TIMEOUT = 4.0
SNIPPET_RADIUS = 30

# One row per visible review. Genres keep the order they were stored in (the
# order TMDB lists them), which the unordered join used elsewhere also yields.
_LIBRARY_SQL = """
SELECT r.id, r.created_at, r.review_text, r.season_reviews, r.is_featured,
       r.emotion, r.pacing, r.acting, r.cinematography, r.soundtrack, r.story,
       r.overall_score, r.cast_info, r.directors_info, r.color_override, r.preview,
       r.custom_backdrop_url,
       m.tmdb_id, m.media_type, m.is_anime, m.title, m.title_zh, m.title_en,
       m.original_title, m.poster_path, m.backdrop_path, m.release_date, m.runtime,
       m.poster_colors, m.seasons, m.number_of_episodes,
       ROW_NUMBER() OVER (ORDER BY r.created_at ASC, r.id ASC),
       ARRAY(SELECT g.name FROM movie_genres mg JOIN genres g ON g.id = mg.genre_id
              WHERE mg.movie_id = m.id ORDER BY mg.ctid),
       (SELECT COALESCE(json_agg(json_build_array(
                   wh.watched_date, wh.season_number, wh.episode_from, wh.episode_to)
                   ORDER BY wh.watched_date, wh.id), '[]'::json)
          FROM watch_history wh WHERE wh.review_id = r.id)
FROM reviews r
JOIN movies m ON m.id = r.movie_id
WHERE r.is_deleted = FALSE
ORDER BY r.id DESC
"""


def current_date() -> date:
    """Today in Asia/Taipei. Tests replace this to pin the date."""
    return stats.taipei_today()


def _names(people: Any) -> list[str]:
    if not isinstance(people, list):
        return []
    return [p["name"] for p in people if isinstance(p, dict) and p.get("name")]


def _library_item(row: tuple) -> dict:
    (
        review_id, created_at, review_text, season_reviews, is_featured,
        emotion, pacing, acting, cinematography, soundtrack, story,
        overall_score, cast_info, directors_info, color_override, preview,
        custom_backdrop_url,
        tmdb_id, media_type, is_anime, title, title_zh, title_en,
        original_title, poster_path, backdrop_path, release_date, runtime,
        stored_colors, seasons, number_of_episodes, catalog_number, genres, watch_rows,
    ) = row
    dimension_scores = (emotion, pacing, acting, cinematography, soundtrack, story)
    _, _, total = resolve_scores(media_type, *dimension_scores, overall_score)
    is_series = media_type == "tv"
    watch_dates = [day for day, _, _, _ in watch_rows]
    if is_series:
        # A series can have several rows on one day (two seasons, or two
        # separate runs); the diary and the counts see that day once.
        watch_dates = list(dict.fromkeys(watch_dates))
    item = {
        "id": review_id,
        "catalog_number": int(catalog_number),
        "tmdb_id": tmdb_id,
        "media_type": media_type or "movie",
        "is_anime": bool(is_anime),
        "title": title,
        "title_zh": title_zh,
        "title_en": title_en,
        "original_title": original_title,
        "poster_path": poster_path,
        "backdrop_path": backdrop_path,
        # The still picked in the editor, as a full address; the catalogue's
        # backdrop_path is the fallback when there is none.
        "cover_url": custom_backdrop_url or None,
        "release_year": (release_date or "")[:4] or None,
        "runtime": runtime,
        "genres": list(genres),
        "directors": _names(directors_info),
        "cast": _names(cast_info)[:CAST_LIMIT],
        "total_score": total,
        "scores": (
            None
            if all(score is None for score in dimension_scores)
            else dict(zip(SCORE_KEYS, dimension_scores))
        ),
        "has_review": has_review_text(review_text, season_reviews),
        "is_featured": bool(is_featured),
        "has_music": bool(isinstance(preview, dict) and preview.get("url")),
        "watch_dates": watch_dates,
        "colors": poster_colors.colors_for(stored_colors, color_override),
        "created_at": created_at.astimezone(timezone.utc).isoformat() if created_at else None,
    }
    if is_series:
        item["episodes"] = [
            {"date": day, "season": season, "from": first, "to": last}
            for day, season, first, last in watch_rows
            if season is not None
        ]
        item["seasons"] = [
            {
                "season_number": season.get("season_number"),
                "name": season.get("name"),
                "episode_count": season.get("episode_count") or 0,
            }
            for season in (seasons or [])
            if isinstance(season, dict) and season.get("season_number") is not None
        ]
        item["number_of_episodes"] = number_of_episodes
    return item


def _load_items() -> list[dict]:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(_LIBRARY_SQL)
        return [_library_item(row) for row in cur.fetchall()]


async def library_items() -> list[dict]:
    """The cached library snapshot. Treat the returned list as read-only."""
    return await asyncio.to_thread(library_cache.get, _load_items)


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    candidates = [value.strip() for value in header.split(",")]
    return "*" in candidates or any(value.removeprefix("W/") == etag for value in candidates)


@router.get("/api/library")
async def get_library(request: Request):
    """Public: every visible film with what list pages need to draw it."""
    items = await library_items()
    payload = {"today": current_date().isoformat(), "total": len(items), "items": items}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    # no-cache = "always revalidate": the browser keeps a copy but asks first,
    # and gets a bodiless 304 while nothing has changed.
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


_YEAR_RE = re.compile(r"^\d{4}$")


@router.get("/api/stats")
async def get_stats(year: str = QueryParam("all", max_length=4)):
    """Public: totals, score distribution, months, genres, directors, rewatches."""
    if year != "all" and not _YEAR_RE.match(year):
        raise HTTPException(status_code=422, detail="year must be 'all' or YYYY")
    return stats.build_stats(await library_items(), year, current_date())


@router.get("/api/stats/wrap")
async def get_year_wrap(year: str = QueryParam(..., pattern=r"^\d{4}$")):
    """Public: the year-in-review cards for one year."""
    wrap = stats.build_wrap(await library_items(), year, current_date())
    if wrap is None:
        raise HTTPException(status_code=404, detail="Nothing was watched that year")
    return wrap


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def _snippet(text: str, needle: str) -> str | None:
    position = text.casefold().find(needle)
    if position < 0:
        return None
    start = max(0, position - SNIPPET_RADIUS)
    end = min(len(text), position + len(needle) + SNIPPET_RADIUS)
    excerpt = " ".join(text[start:end].split())
    return ("…" if start > 0 else "") + excerpt + ("…" if end < len(text) else "")


def _search(query: str) -> list[dict]:
    needle = query.casefold()
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    with db_conn() as conn, conn.cursor() as cur:
        # A coarse filter in SQL (the JSON columns are matched as text); which
        # field actually matched is decided precisely below.
        cur.execute(
            """
            SELECT r.id, m.title, m.title_zh, m.title_en, m.original_title, m.overview,
                   r.review_text, r.season_reviews, r.directors_info, r.cast_info
            FROM reviews r
            JOIN movies m ON m.id = r.movie_id
            WHERE r.is_deleted = FALSE AND (
                m.title ILIKE %(p)s ESCAPE '\\' OR m.title_zh ILIKE %(p)s ESCAPE '\\'
                OR m.title_en ILIKE %(p)s ESCAPE '\\' OR m.original_title ILIKE %(p)s ESCAPE '\\'
                OR m.overview ILIKE %(p)s ESCAPE '\\' OR r.review_text ILIKE %(p)s ESCAPE '\\'
                OR r.season_reviews::text ILIKE %(p)s ESCAPE '\\'
                OR r.directors_info::text ILIKE %(p)s ESCAPE '\\'
                OR r.cast_info::text ILIKE %(p)s ESCAPE '\\'
            )
            ORDER BY r.id DESC
            """,
            {"p": pattern},
        )
        rows = cur.fetchall()

    def contains(value: Any) -> bool:
        return isinstance(value, str) and needle in value.casefold()

    results = []
    for (review_id, title, title_zh, title_en, original_title, overview,
         review_text, season_reviews, directors_info, cast_info) in rows:
        review_texts = [review_text] + [
            season.get("review_text")
            for season in (season_reviews if isinstance(season_reviews, list) else [])
            if isinstance(season, dict)
        ]
        review_hit = next((text for text in review_texts if contains(text)), None)
        fields = []
        if any(contains(value) for value in (title, title_zh, title_en, original_title)):
            fields.append("title")
        if contains(overview):
            fields.append("overview")
        if review_hit is not None:
            fields.append("review")
        if any(contains(name) for name in _names(directors_info)):
            fields.append("director")
        if any(contains(name) for name in _names(cast_info)):
            fields.append("cast")
        if not fields:
            continue
        snippet = None
        if review_hit is not None:
            snippet = _snippet(review_hit, needle)
        elif "overview" in fields:
            snippet = _snippet(overview, needle)
        results.append({"id": review_id, "fields": fields, "snippet": snippet})
    # Title matches first; newest first within each group.
    results.sort(key=lambda result: "title" not in result["fields"])
    return results


@router.get("/api/search")
async def search_library(
    request: Request,
    q: str = QueryParam(..., min_length=2, max_length=200),
):
    """Public: which films match ``q`` and where (titles, overview, review
    text, director, cast). Case-insensitive substring match."""
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(status_code=422, detail="Search query is too short")
    if not check_rate_limit(
        client_ip(request), scope="library_search", max_requests=60, window=60
    ) or not check_global_rate_limit(scope="library_search", max_requests=600, window=60):
        raise HTTPException(status_code=429, detail="Too many searches; try again shortly")
    results = await asyncio.to_thread(_search, query)
    return {"query": query, "total": len(results), "results": results}


# ---------------------------------------------------------------------------
# Quick diary entry
# ---------------------------------------------------------------------------

def _existing_entry(tmdb_id: int) -> dict | None:
    """What is already stored for a TMDB id: the media type and the newest
    visible and deleted review ids."""
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT m.id, m.media_type,
                   (SELECT MAX(r.id) FROM reviews r WHERE r.movie_id = m.id AND r.is_deleted = FALSE),
                   (SELECT MAX(r.id) FROM reviews r WHERE r.movie_id = m.id AND r.is_deleted = TRUE)
            FROM movies m WHERE m.tmdb_id = %s
            """,
            (tmdb_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {"movie_id": row[0], "media_type": row[1] or "movie", "review_id": row[2], "deleted_id": row[3]}


def _add_watch(review_id: int, watched_date: date) -> int:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO watch_history (review_id, watched_date) "
            "SELECT %s, %s WHERE NOT EXISTS ("
            "SELECT 1 FROM watch_history WHERE review_id = %s AND watched_date = %s)",
            (review_id, watched_date, review_id, watched_date),
        )
        cur.execute("SELECT COUNT(*) FROM watch_history WHERE review_id = %s", (review_id,))
        return cur.fetchone()[0]


def _add_episodes(review_id: int, body: LogEntry) -> int:
    """Record a run of episodes on a day; returns the number of days watched.

    Runs of the same season that touch or overlap on the same day become one
    row, so logging 5-7 and later 8-9 reads as 5-9. A row for that day with no
    episodes yet (written by the full editor) is filled in rather than doubled.
    """
    first, last = body.episode_from, body.episode_to
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, season_number, episode_from, episode_to FROM watch_history "
            "WHERE review_id = %s AND watched_date = %s ORDER BY id FOR UPDATE",
            (review_id, body.watched_date),
        )
        rows = cur.fetchall()
        merged = [
            row for row in rows
            if row[1] == body.season and row[2] <= last + 1 and row[3] >= first - 1
        ]
        blank = next((row for row in rows if row[1] is None), None)
        if merged:
            first = min(first, *(row[2] for row in merged))
            last = max(last, *(row[3] for row in merged))
            keep, *extra = merged
            cur.execute(
                "UPDATE watch_history SET episode_from = %s, episode_to = %s WHERE id = %s",
                (first, last, keep[0]),
            )
            if extra:
                cur.execute("DELETE FROM watch_history WHERE id = ANY(%s)", ([row[0] for row in extra],))
        elif blank is not None:
            cur.execute(
                "UPDATE watch_history SET season_number = %s, episode_from = %s, episode_to = %s WHERE id = %s",
                (body.season, first, last, blank[0]),
            )
        else:
            cur.execute(
                "INSERT INTO watch_history (review_id, watched_date, season_number, episode_from, episode_to) "
                "VALUES (%s, %s, %s, %s, %s)",
                (review_id, body.watched_date, body.season, first, last),
            )
        cur.execute("SELECT COUNT(DISTINCT watched_date) FROM watch_history WHERE review_id = %s", (review_id,))
        return cur.fetchone()[0]


def _store_seasons(movie_id: int, movie_data: dict) -> None:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE movies SET number_of_seasons = %s, number_of_episodes = %s, seasons = %s WHERE id = %s",
            (
                movie_data.get("number_of_seasons"),
                movie_data.get("number_of_episodes"),
                json.dumps(movie_data["seasons"]),
                movie_id,
            ),
        )


async def _refresh_seasons(movie_id: int, tmdb_id: int) -> None:
    """Bring a stored series' seasons and episode counts up to date.

    They were saved when the series was first logged; one that is still airing
    has gained episodes, or a season, since. Only those three fields are
    touched, and a catalogue that cannot be reached leaves them as they are:
    logging the watch matters more than the counts.
    """
    try:
        movie_data = await asyncio.wait_for(tmdb_service.get_media_details(tmdb_id, "tv"), timeout=SEASONS_TIMEOUT)
        if movie_data.get("seasons"):
            await asyncio.to_thread(_store_seasons, movie_id, movie_data)
    except Exception:  # noqa: BLE001 - best effort by design
        return


def _create_entry(movie_id: int, movie_data: dict, body: LogEntry) -> int:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO reviews (movie_id, overall_score, color_override,
                                 cast_info, directors_info, writers_info)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                movie_id,
                body.overall_score,
                body.color_override,
                json.dumps(movie_data.get("cast", [])),
                json.dumps(movie_data.get("directors", [])),
                json.dumps(movie_data.get("writers", [])),
            ),
        )
        review_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO watch_history (review_id, watched_date, season_number, episode_from, episode_to) "
            "VALUES (%s, %s, %s, %s, %s)",
            (review_id, body.watched_date, body.season, body.episode_from, body.episode_to),
        )
    return review_id


@router.post("/api/log")
async def log_watch(body: LogEntry, _admin: str = Depends(verify_admin)):
    """Admin-only: record that a film, or some episodes of a series, was watched on a day.

    A title already in the library just gains the watch (a film once per day,
    a series its run of episodes); its score and colour are left alone. A new
    title is created as a bare entry, with no review text, to be written up later.
    """
    is_series = body.media_type == "tv"
    existing = await asyncio.to_thread(_existing_entry, body.tmdb_id)
    if existing is not None:
        if existing["media_type"] != body.media_type:
            # movies.tmdb_id is unique across films and series, so creating one
            # would overwrite the other stored under the same id.
            raise HTTPException(
                status_code=409,
                detail=(
                    "This TMDB id is already stored as a film; it cannot be logged as a series"
                    if is_series
                    else "This TMDB id is already stored as a series; only films can be logged here"
                ),
            )
        if existing["review_id"] is not None:
            if is_series:
                await _refresh_seasons(existing["movie_id"], body.tmdb_id)
                watch_count = await asyncio.to_thread(_add_episodes, existing["review_id"], body)
            else:
                watch_count = await asyncio.to_thread(_add_watch, existing["review_id"], body.watched_date)
            library_cache.invalidate()
            await asyncio.to_thread(watchlist.remove_title, body.tmdb_id, body.media_type)
            return {"review_id": existing["review_id"], "created": False, "watch_count": watch_count}
        if existing["deleted_id"] is not None:
            raise HTTPException(
                status_code=409,
                detail="This film only has a deleted entry; restore it before logging a watch",
            )

    try:
        movie_data = await tmdb_service.get_media_details(body.tmdb_id, body.media_type)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Title not found on TMDB") from exc
    movie_id = await asyncio.to_thread(_upsert_movie_sync, movie_data)
    stored_colors = await asyncio.to_thread(ensure_poster_colors, movie_id)
    if body.color_override and not poster_colors.is_allowed_override(body.color_override, stored_colors):
        raise HTTPException(status_code=422, detail="color_override must be one of the film's swatches")

    review_id = await asyncio.to_thread(_create_entry, movie_id, movie_data, body)
    library_cache.invalidate()
    await asyncio.to_thread(watchlist.remove_title, body.tmdb_id, body.media_type)
    return JSONResponse(
        status_code=201,
        content={"review_id": review_id, "created": True, "watch_count": 1},
    )


# ---------------------------------------------------------------------------
# Swatches
# ---------------------------------------------------------------------------

def _poster_colors_for_path(poster_path: str) -> dict | None:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT tmdb_id, poster_colors, color_palette FROM movies "
            "WHERE poster_path = %s ORDER BY id LIMIT 1",
            (poster_path,),
        )
        row = cur.fetchone()
    tmdb_id, stored, palette = row if row else (None, None, None)
    if stored:
        return stored
    value, _ = preview_poster_colors(tmdb_id, poster_path, palette)
    return value


@router.get("/api/colors/swatches")
async def get_swatches(
    poster_path: str = QueryParam(..., max_length=200),
    _admin: str = Depends(verify_admin),
):
    """Admin-only: the main colours a poster offers, each with the full colour
    set it would produce. Works for films that are not in the library yet."""
    if not poster_colors.is_poster_path(poster_path):
        raise HTTPException(status_code=422, detail="poster_path must be a TMDB poster path")
    stored = await asyncio.to_thread(_poster_colors_for_path, poster_path)
    return {
        "auto": poster_colors.colors_for(stored),
        "swatches": [
            {"hex": colour, "colors": poster_colors.colors_for(stored, colour)}
            for colour in poster_colors.swatch_list(stored)
        ],
    }
