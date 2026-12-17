from __future__ import annotations

import asyncio
import json
import math
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query as QueryParam, BackgroundTasks, Request

from psycopg2.extras import Json

from database import db_conn, get_db
from models import (
    GenreOut,
    MovieInReview,
    ReviewCreate,
    ReviewResponse,
    ReviewUpdate,
    WatchDateAdd,
    WatchEdit,
)
from routers.auth import verify_admin
from services import library_cache, poster_colors
from services import tmdb as tmdb_service
from services.color_analytics import extract_palette_from_url
from services.poster_store import ensure_poster_colors
from ratelimit import check_rate_limit, check_global_rate_limit, client_ip
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/reviews", tags=["reviews"])


# ---------------------------------------------------------------------------
# Score helpers
# ---------------------------------------------------------------------------

def _round_tenth(value: float) -> float:
    """Round to the nearest tenth using conventional half-up rounding."""
    return math.floor(value * 10 + 0.5) / 10


def _compute_scores(
    emotion: float | None,
    pacing: float | None,
    acting: float | None,
    cinematography: float | None,
    soundtrack: float | None,
    story: float | None = None,
) -> tuple[float | None, float | None, float | None]:
    """Return (entertainment_score, cinematic_score, total_score) or None if inputs missing."""
    entertainment: float | None = None
    cinematic: float | None = None
    total: float | None = None

    if emotion is not None and pacing is not None:
        entertainment = _round_tenth((emotion + pacing) / 2)
    if acting is not None and cinematography is not None and soundtrack is not None:
        cine_dims = [acting, cinematography, soundtrack]
        if story is not None:
            cine_dims.append(story)
        cinematic = _round_tenth(sum(cine_dims) / len(cine_dims))
    if entertainment is not None and cinematic is not None:
        # 1/3 entertainment + 2/3 cinematic → each of the 6 sub-dimensions
        # carries an equal 1/6 weight in the total.
        total = _round_tenth((entertainment + 2 * cinematic) / 3)

    return entertainment, cinematic, total


def resolve_scores(
    media_type: str | None,
    emotion: float | None,
    pacing: float | None,
    acting: float | None,
    cinematography: float | None,
    soundtrack: float | None,
    story: float | None,
    overall_score: float | None,
) -> tuple[float | None, float | None, float | None]:
    """Return (entertainment_score, cinematic_score, total_score) for a review.

    The one rule every endpoint shares. Series keep their single manual score.
    A film's total is computed from its dimension scores whenever they are
    enough; a film logged with only an overall score falls back to that.
    """
    if media_type == "tv":
        return None, None, overall_score
    entertainment, cinematic, total = _compute_scores(
        emotion, pacing, acting, cinematography, soundtrack, story
    )
    if total is None:
        total = overall_score
    return entertainment, cinematic, total


def has_review_text(review_text: str | None, season_reviews: Any) -> bool:
    """Whether there is any write-up, as opposed to a bare diary entry."""
    if review_text and review_text.strip():
        return True
    if isinstance(season_reviews, list):
        return any(
            isinstance(season, dict) and (season.get("review_text") or "").strip()
            for season in season_reviews
        )
    return False


# Same rule as resolve_scores() for ORDER BY. Unscored reviews sort last.
_COMPUTED_TOTAL_SQL = (
    "CASE WHEN r.emotion IS NOT NULL AND r.pacing IS NOT NULL "
    "AND r.acting IS NOT NULL AND r.cinematography IS NOT NULL "
    "AND r.soundtrack IS NOT NULL THEN "
    "((r.emotion + r.pacing) / 2.0 + 2.0 * "
    "((r.acting + r.cinematography + r.soundtrack + COALESCE(r.story, 0)) "
    "/ (CASE WHEN r.story IS NULL THEN 3.0 ELSE 4.0 END))) / 3.0 END"
)
_EPISODE_AVERAGE_SQL = "(SELECT AVG(es.score) FROM episode_scores es WHERE es.review_id = r.id)"
RATING_ORDER_SQL = (
    "CASE WHEN m.media_type = 'tv' "
    f"THEN COALESCE(r.overall_score, {_EPISODE_AVERAGE_SQL}, {_COMPUTED_TOTAL_SQL}, 0) "
    f"ELSE COALESCE({_COMPUTED_TOTAL_SQL}, r.overall_score, {_EPISODE_AVERAGE_SQL}, 0) "
    "END DESC"
)


# ---------------------------------------------------------------------------
# DB helper: upsert movie + genres (reused from movies router logic)
# ---------------------------------------------------------------------------

def _upsert_movie_sync(movie_data: dict[str, Any]) -> int:
    """Insert or update a movie and its genres. Returns the internal movie id."""
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO movies (
                    tmdb_id, title, runtime, backdrop_path, poster_path, release_date, overview,
                    media_type, is_anime, number_of_seasons, number_of_episodes, seasons,
                    title_zh, title_en, original_title, backdrops
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tmdb_id) DO UPDATE SET
                    title = EXCLUDED.title,
                    runtime = EXCLUDED.runtime,
                    backdrop_path = EXCLUDED.backdrop_path,
                    poster_path = EXCLUDED.poster_path,
                    release_date = EXCLUDED.release_date,
                    overview = EXCLUDED.overview,
                    media_type = EXCLUDED.media_type,
                    is_anime = EXCLUDED.is_anime,
                    number_of_seasons = EXCLUDED.number_of_seasons,
                    number_of_episodes = EXCLUDED.number_of_episodes,
                    seasons = EXCLUDED.seasons,
                    -- Filled once; later saves never replace a stored value.
                    title_zh = COALESCE(movies.title_zh, EXCLUDED.title_zh),
                    title_en = COALESCE(movies.title_en, EXCLUDED.title_en),
                    original_title = COALESCE(movies.original_title, EXCLUDED.original_title),
                    backdrops = CASE
                        WHEN movies.backdrops IS NULL OR movies.backdrops = '[]'::jsonb
                        THEN EXCLUDED.backdrops ELSE movies.backdrops END
                RETURNING id
                """,
                (
                    movie_data["tmdb_id"],
                    movie_data["title"],
                    movie_data.get("runtime"),
                    movie_data.get("backdrop_path"),
                    movie_data.get("poster_path"),
                    movie_data.get("release_date") or None,
                    movie_data.get("overview"),
                    movie_data.get("media_type", "movie"),
                    movie_data.get("is_anime", False),
                    movie_data.get("number_of_seasons"),
                    movie_data.get("number_of_episodes"),
                    json.dumps(movie_data.get("seasons", [])),
                    movie_data.get("title_zh"),
                    movie_data.get("title_en"),
                    movie_data.get("original_title"),
                    json.dumps((movie_data.get("backdrops") or [])[:10]),
                ),
            )
            movie_id: int = cur.fetchone()[0]

            # Delete old genre links and re-insert
            cur.execute("DELETE FROM movie_genres WHERE movie_id = %s", (movie_id,))

            for genre in movie_data.get("genres", []):
                cur.execute(
                    """
                    INSERT INTO genres (tmdb_genre_id, name)
                    VALUES (%s, %s)
                    ON CONFLICT (tmdb_genre_id) DO UPDATE SET name = EXCLUDED.name
                    RETURNING id
                    """,
                    (genre["id"], genre["name"]),
                )
                genre_id: int = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO movie_genres (movie_id, genre_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (movie_id, genre_id),
                )

        next(db_gen, None)
    except StopIteration:
        pass
    except Exception:
        try:
            next(db_gen, None)
        except Exception:
            pass
        raise

    library_cache.invalidate()
    return movie_id


def _ep_field(ep: Any, name: str):
    """Read a field from an EpisodeScore that may be a pydantic model or a dict."""
    return getattr(ep, name) if hasattr(ep, name) else ep.get(name)


def _save_episode_scores(cur, review_id: int, episode_scores) -> None:
    """Replace a review's per-episode scores. Empty cells (no score and no note)
    are dropped so the heatmap only stores rated episodes."""
    cur.execute("DELETE FROM episode_scores WHERE review_id = %s", (review_id,))
    for ep in episode_scores or []:
        season = _ep_field(ep, "season_number")
        episode = _ep_field(ep, "episode_number")
        score = _ep_field(ep, "score")
        note = _ep_field(ep, "note")
        if season is None or episode is None:
            continue
        if score is None and not note:
            continue
        cur.execute(
            "INSERT INTO episode_scores (review_id, season_number, episode_number, score, note) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (review_id, season_number, episode_number) DO UPDATE SET "
            "score = EXCLUDED.score, note = EXCLUDED.note",
            (review_id, season, episode, score, note),
        )


def _fetch_episode_scores(cur, review_id: int) -> list[dict]:
    cur.execute(
        "SELECT season_number, episode_number, score, note FROM episode_scores "
        "WHERE review_id = %s ORDER BY season_number, episode_number",
        (review_id,),
    )
    return [
        {"season_number": r[0], "episode_number": r[1], "score": r[2], "note": r[3]}
        for r in cur.fetchall()
    ]


async def _extract_and_save_movie_palette(movie_id: int, backdrop_url: str):
    """Background task: extract palette only if color_palette is null."""
    if not backdrop_url:
        return
    try:
        def _check_palette():
            db_gen = get_db()
            conn = next(db_gen)
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT color_palette FROM movies WHERE id = %s", (movie_id,))
                    row = cur.fetchone()
                    return row[0] if row else None
            finally:
                try:
                    next(db_gen, None)
                except Exception:
                    pass

        existing_palette = await asyncio.to_thread(_check_palette)
        if existing_palette:
            return  # Already has palette
        
        palette = await asyncio.to_thread(extract_palette_from_url, backdrop_url)
        if palette:
            def _update_palette():
                db_gen = get_db()
                conn = next(db_gen)
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE movies SET color_palette = %s WHERE id = %s",
                            (json.dumps(palette), movie_id)
                        )
                    next(db_gen, None)
                finally:
                    try:
                        next(db_gen, None)
                    except Exception:
                        pass
            await asyncio.to_thread(_update_palette)
            library_cache.invalidate()

    except Exception as exc:
        logger.error("_extract_and_save_movie_palette failed: %s", exc)


# ---------------------------------------------------------------------------
# DB helper: build a full ReviewResponse from a review row
# ---------------------------------------------------------------------------


def _movies_by_id(cur, movie_ids: list[int]) -> dict:
    cur.execute(
        "SELECT id, title, poster_path, backdrop_path, runtime, release_date, overview, tmdb_id, color_palette, "
        "media_type, is_anime, number_of_seasons, number_of_episodes, seasons FROM movies WHERE id = ANY(%s)",
        (movie_ids,),
    )
    return {row[0]: row for row in cur.fetchall()}


def _genres_by_movie(cur, movie_ids: list[int]) -> dict:
    cur.execute(
        "SELECT mg.movie_id, g.tmdb_genre_id, g.name "
        "FROM genres g "
        "JOIN movie_genres mg ON mg.genre_id = g.id "
        "WHERE mg.movie_id = ANY(%s)",
        (movie_ids,),
    )
    genre_map = {movie_id: [] for movie_id in movie_ids}
    for row in cur.fetchall():
        genre_map[row[0]].append({"id": row[1], "name": row[2]})
    return genre_map


def _replace_watch_dates(cur, review_id: int, dates: list) -> None:
    """Make the review's watch dates equal ``dates``, keeping episode records.

    The editor only knows dates. Rows that say which episodes were watched are
    kept as long as their date is still in the list, and each kept day uses up
    one occurrence of that date; everything else is rewritten as plain dates.
    """
    remaining = [str(day) for day in dates]
    cur.execute(
        "SELECT id, watched_date FROM watch_history "
        "WHERE review_id = %s AND season_number IS NOT NULL ORDER BY watched_date, id",
        (review_id,),
    )
    kept_ids, kept_days = [], set()
    for row_id, watched in cur.fetchall():
        day = str(watched)
        if day in remaining or day in kept_days:
            kept_ids.append(row_id)
            if day not in kept_days:
                kept_days.add(day)
                remaining.remove(day)
    cur.execute(
        "DELETE FROM watch_history WHERE review_id = %s AND NOT (id = ANY(%s))",
        (review_id, kept_ids),
    )
    for day in remaining:
        cur.execute(
            "INSERT INTO watch_history (review_id, watched_date) VALUES (%s, %s)",
            (review_id, day),
        )


def _watch_dates_by_review(cur, review_ids: list[int]) -> dict:
    cur.execute(
        "SELECT review_id, id, watched_date FROM watch_history WHERE review_id = ANY(%s) ORDER BY watched_date",
        (review_ids,),
    )
    watch_map = {review_id: [] for review_id in review_ids}
    for row in cur.fetchall():
        watch_map[row[0]].append(str(row[2]))
    return watch_map


def _episode_scores_by_review(cur, review_ids: list[int]) -> dict:
    cur.execute(
        "SELECT review_id, season_number, episode_number, score, note FROM episode_scores "
        "WHERE review_id = ANY(%s) ORDER BY season_number, episode_number",
        (review_ids,),
    )
    episode_map = {review_id: [] for review_id in review_ids}
    for row in cur.fetchall():
        episode_map[row[0]].append(
            {"season_number": row[1], "episode_number": row[2], "score": row[3], "note": row[4]}
        )
    return episode_map


def assemble_reviews(rows: list[tuple], movie_map: dict, genre_map: dict, watch_map: dict, episode_map: dict | None = None) -> list[dict]:
    episode_map = episode_map or {}
    results = []
    for row in rows:
        (
            review_id, movie_id, review_text, review_font,
            spotify_track_id, spotify_track_name, spotify_artist_name,
            emotion, pacing, acting, cinematography, soundtrack,
            is_deleted, created_at, updated_at,
            cast_info, ai_recommendation, custom_backdrop_url, ai_related_movies,
            directors_info, writers_info, story, overall_score, season_reviews
        ) = row

        movie_row = movie_map.get(movie_id)
        genres = genre_map.get(movie_id, [])
        watch_dates = watch_map.get(review_id, [])

        movie = {
            "tmdb_id": movie_row[7] if movie_row else 0,
            "title": movie_row[1] if movie_row else "",
            "poster_path": movie_row[2] if movie_row else None,
            "backdrop_path": movie_row[3] if movie_row else None,
            "runtime": movie_row[4] if movie_row else None,
            "release_date": str(movie_row[5]) if movie_row and movie_row[5] else None,
            "overview": movie_row[6] if movie_row else None,
            "genres": genres,
            "color_palette": movie_row[8] if movie_row and len(movie_row) > 8 and movie_row[8] else None,
            "media_type": movie_row[9] if movie_row and len(movie_row) > 9 and movie_row[9] else "movie",
            "is_anime": bool(movie_row[10]) if movie_row and len(movie_row) > 10 else False,
            "number_of_seasons": movie_row[11] if movie_row and len(movie_row) > 11 else None,
            "number_of_episodes": movie_row[12] if movie_row and len(movie_row) > 12 else None,
            "seasons": movie_row[13] if movie_row and len(movie_row) > 13 and movie_row[13] else [],
        }
        
        entertainment, cinematic, total = resolve_scores(
            movie.get("media_type"),
            emotion, pacing, acting, cinematography, soundtrack, story, overall_score,
        )

        results.append({
            "id": review_id,
            "movie": movie,
            "review_text": review_text,
            "review_font": review_font,
            "spotify_track_id": spotify_track_id,
            "spotify_track_name": spotify_track_name,
            "spotify_artist_name": spotify_artist_name,
            "emotion": emotion,
            "pacing": pacing,
            "acting": acting,
            "cinematography": cinematography,
            "soundtrack": soundtrack,
            "story": story,
            "overall_score": overall_score,
            "season_reviews": season_reviews if season_reviews else [],
            "episode_scores": episode_map.get(review_id, []),
            "entertainment_score": entertainment,
            "cinematic_score": cinematic,
            "total_score": total,
            "watch_dates": watch_dates,
            "watch_count": len(watch_dates),
            "is_deleted": is_deleted,
            "created_at": str(created_at) if created_at else None,
            "updated_at": str(updated_at) if updated_at else None,
            "cast_info": cast_info if cast_info else [],
            "ai_recommendation": ai_recommendation,
            "ai_related_movies": ai_related_movies if ai_related_movies else [],
            "custom_backdrop_url": custom_backdrop_url,
            "directors_info": directors_info if directors_info else [],
            "writers_info": writers_info if writers_info else [],
        })
    return results

def _build_review_response(row: tuple, conn: Any) -> dict:
    """Given a review row and a DB connection, assemble a full ReviewResponse dict."""
    (
        review_id, movie_id, review_text, review_font,
        spotify_track_id, spotify_track_name, spotify_artist_name,
        emotion, pacing, acting, cinematography, soundtrack,
        is_deleted, created_at, updated_at,
        cast_info, ai_recommendation, custom_backdrop_url, ai_related_movies,
        directors_info, writers_info, story, overall_score, season_reviews
    ) = row

    with conn.cursor() as cur:
        cur.execute(
            "SELECT title, poster_path, backdrop_path, runtime, release_date, overview, tmdb_id, color_palette, "
            "media_type, is_anime, number_of_seasons, number_of_episodes, seasons FROM movies WHERE id = %s",
            (movie_id,),
        )
        movie_row = cur.fetchone()

        # Genres
        cur.execute(
            """
            SELECT g.tmdb_genre_id, g.name
            FROM genres g
            JOIN movie_genres mg ON mg.genre_id = g.id
            WHERE mg.movie_id = %s
            """,
            (movie_id,),
        )
        genre_rows = cur.fetchall()

        # Watch history
        cur.execute(
            "SELECT id, watched_date, season_number, episode_from, episode_to "
            "FROM watch_history WHERE review_id = %s ORDER BY watched_date, id",
            (review_id,),
        )
        watch_rows = cur.fetchall()

        episode_scores = _fetch_episode_scores(cur, review_id)

    genres = [GenreOut(id=g[0], name=g[1]).model_dump() for g in genre_rows]

    def _mcol(idx, default=None):
        return movie_row[idx] if movie_row and len(movie_row) > idx and movie_row[idx] is not None else default

    movie = MovieInReview(
        tmdb_id=movie_row[6] if movie_row else 0,
        title=movie_row[0] if movie_row else "",
        poster_path=movie_row[1] if movie_row else None,
        backdrop_path=movie_row[2] if movie_row else None,
        runtime=movie_row[3] if movie_row else None,
        release_date=movie_row[4] if movie_row else None,
        overview=movie_row[5] if movie_row else None,
        genres=genres,
        color_palette=movie_row[7] if movie_row and movie_row[7] else None,
        media_type=_mcol(8, "movie"),
        is_anime=bool(_mcol(9, False)),
        number_of_seasons=_mcol(10),
        number_of_episodes=_mcol(11),
        seasons=_mcol(12, []) or [],
    ).model_dump()

    entertainment, cinematic, total = resolve_scores(
        movie.get("media_type"),
        emotion, pacing, acting, cinematography, soundtrack, story, overall_score,
    )

    watch_dates = [str(w[1]) for w in watch_rows]

    return ReviewResponse(
        id=review_id,
        movie=movie,
        review_text=review_text,
        review_font=review_font,
        spotify_track_id=spotify_track_id,
        spotify_track_name=spotify_track_name,
        spotify_artist_name=spotify_artist_name,
        emotion=emotion,
        pacing=pacing,
        acting=acting,
        cinematography=cinematography,
        soundtrack=soundtrack,
        story=story,
        entertainment_score=entertainment,
        cinematic_score=cinematic,
        total_score=total,
        watch_dates=watch_dates,
        watch_count=len(watch_dates),
        watch_entries=[
            {
                "id": row[0], "watched_date": str(row[1]),
                "season": row[2], "episode_from": row[3], "episode_to": row[4],
            }
            for row in watch_rows
        ],
        is_deleted=is_deleted,
        created_at=created_at,
        updated_at=updated_at,
        cast_info=cast_info if cast_info else [],
        ai_recommendation=ai_recommendation,
        ai_related_movies=ai_related_movies if ai_related_movies else [],
        custom_backdrop_url=custom_backdrop_url,
        directors_info=directors_info if directors_info else [],
        writers_info=writers_info if writers_info else [],
        episode_scores=episode_scores,
        overall_score=overall_score,
        season_reviews=season_reviews if season_reviews else [],
    ).model_dump()


def _extend_review_response(result: dict, conn: Any) -> dict:
    """Add the keys the redesigned client reads to a single-review response.

    Kept out of _build_review_response() so list-style endpoints that reuse it
    do not pay for the extra query.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT r.color_override, r.preview, r.is_featured, r.season_reviews,
                   m.title_zh, m.title_en, m.original_title, m.backdrops, m.poster_colors,
                   (SELECT COUNT(*) FROM reviews o
                     WHERE o.is_deleted = FALSE
                       AND (o.created_at, o.id) <= (r.created_at, r.id))
            FROM reviews r JOIN movies m ON m.id = r.movie_id
            WHERE r.id = %s
            """,
            (result["id"],),
        )
        row = cur.fetchone()
    if not row:
        return result
    (
        color_override, preview, is_featured, season_reviews,
        title_zh, title_en, original_title, backdrops, stored_colors, catalog_number,
    ) = row
    result["movie"].update(
        title_zh=title_zh,
        title_en=title_en,
        original_title=original_title,
        backdrops=list(backdrops)[:10] if isinstance(backdrops, list) else [],
    )
    result.update(
        colors=poster_colors.colors_for(stored_colors, color_override),
        color_override=poster_colors.normalize_hex(color_override),
        preview=preview or None,
        has_review=has_review_text(result.get("review_text"), season_reviews),
        is_featured=bool(is_featured),
        catalog_number=int(catalog_number),
    )
    return result


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

REVIEW_COLUMNS = (
    "r.id, r.movie_id, r.review_text, r.review_font, "
    "r.spotify_track_id, r.spotify_track_name, r.spotify_artist_name, "
    "r.emotion, r.pacing, r.acting, r.cinematography, r.soundtrack, "
    "r.is_deleted, r.created_at, r.updated_at, "
    "r.cast_info, r.ai_recommendation, r.custom_backdrop_url, r.ai_related_movies, "
    "r.directors_info, r.writers_info, r.story, r.overall_score, r.season_reviews"
)

SUMMARY_COLUMNS = (
    "r.id, r.created_at, r.updated_at, r.overall_score, "
    "r.emotion, r.pacing, r.acting, r.cinematography, r.soundtrack, r.story, "
    "r.is_featured, m.tmdb_id, m.title, m.poster_path, m.backdrop_path, "
    "m.release_date, m.media_type, m.is_anime, m.color_palette, "
    "COALESCE(wh.watch_count, 0), wh.last_watched"
)


def _assemble_summaries(rows: list[tuple]) -> list[dict]:
    summaries = []
    for row in rows:
        (
            review_id, created_at, updated_at, overall_score,
            emotion, pacing, acting, cinematography, soundtrack, story,
            is_featured, tmdb_id, title, poster_path, backdrop_path,
            release_date, media_type, is_anime, color_palette,
            watch_count, last_watched,
        ) = row
        _, _, total_score = resolve_scores(
            media_type,
            emotion, pacing, acting, cinematography, soundtrack, story, overall_score,
        )
        summaries.append(
            {
                "id": review_id,
                "created_at": created_at,
                "updated_at": updated_at,
                "total_score": total_score,
                "overall_score": overall_score,
                "is_featured": bool(is_featured),
                "watch_count": int(watch_count),
                "last_watched_date": last_watched,
                "movie": {
                    "tmdb_id": tmdb_id,
                    "title": title,
                    "poster_path": poster_path,
                    "backdrop_path": backdrop_path,
                    "release_date": release_date,
                    "media_type": media_type or "movie",
                    "is_anime": bool(is_anime),
                    "color_palette": color_palette,
                },
            }
        )
    return summaries


@router.get("")
async def list_reviews(
    offset: int = QueryParam(0, ge=0),
    limit: int = QueryParam(5, ge=1, le=100),
    sort: Literal["newest", "watched", "rating", "title"] = QueryParam("newest"),
    genre: Optional[str] = QueryParam(None, max_length=80),
    media: Optional[Literal["movie", "tv", "anime"]] = QueryParam(
        None, description="'movie' | 'tv' | 'anime'"
    ),
    view: Literal["full", "summary"] = QueryParam(
        "full", description="Use 'summary' for lightweight cards/shelves"
    ),
):
    """Paginated, sorted, genre/media-filtered list of reviews (excludes soft-deleted)."""

    def _query() -> tuple[list[tuple], int, tuple | None]:
        related = None
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                base_from = (
                    "FROM reviews r JOIN movies m ON r.movie_id = m.id "
                    "LEFT JOIN (SELECT review_id, COUNT(*) AS watch_count, MAX(watched_date) AS last_watched "
                    "FROM watch_history GROUP BY review_id) wh ON wh.review_id = r.id"
                )
                where = "WHERE r.is_deleted = FALSE"
                params: list[Any] = []

                if genre:
                    base_from += (
                        " JOIN movie_genres mg ON mg.movie_id = m.id"
                        " JOIN genres g ON g.id = mg.genre_id"
                    )
                    where += " AND g.name = %s"
                    params.append(genre)

                # Media filter — anime wins over the plain movie/tv split.
                if media == "movie":
                    where += " AND m.media_type = 'movie' AND COALESCE(m.is_anime, FALSE) = FALSE"
                elif media == "tv":
                    where += " AND m.media_type = 'tv' AND COALESCE(m.is_anime, FALSE) = FALSE"
                elif media == "anime":
                    where += " AND COALESCE(m.is_anime, FALSE) = TRUE"

                # Count
                count_params = list(params)
                cur.execute(f"SELECT COUNT(*) {base_from} {where}", count_params)
                total: int = cur.fetchone()[0]

                # Sort
                sort_sql = {
                    "watched": "wh.last_watched DESC NULLS LAST, r.created_at DESC",
                    "newest": "r.created_at DESC",
                    "rating": RATING_ORDER_SQL,
                    "title": "m.title ASC",
                }
                order = sort_sql.get(sort, "r.created_at DESC")

                columns = SUMMARY_COLUMNS if view == "summary" else REVIEW_COLUMNS
                select_query = (
                    f"SELECT {columns} {base_from} {where} "
                    f"ORDER BY {order} LIMIT %s OFFSET %s"
                )
                params.extend([limit, offset])
                cur.execute(select_query, params)
                rows = cur.fetchall()

                if rows and view != "summary":
                    # Same connection for the related rows: one pool checkout
                    # per request instead of five.
                    review_ids = [r[0] for r in rows]
                    movie_ids = list(set([r[1] for r in rows]))
                    related = (
                        _movies_by_id(cur, movie_ids),
                        _genres_by_movie(cur, movie_ids),
                        _watch_dates_by_review(cur, review_ids),
                        _episode_scores_by_review(cur, review_ids),
                    )

            next(db_gen, None)
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise

        return rows, total, related

    rows, total, related = await asyncio.to_thread(_query)
    
    if not rows:
        result = {"reviews": [], "total": total, "offset": offset, "limit": limit}
        if view == "summary":
            result["view"] = "summary"
        return result

    if view == "summary":
        return {
            "reviews": _assemble_summaries(rows),
            "total": total,
            "offset": offset,
            "limit": limit,
            "view": "summary",
        }
        
    results = assemble_reviews(rows, *related)
    return {"reviews": results, "total": total, "offset": offset, "limit": limit}


@router.get("/catalog")
async def review_catalog():
    """Lightweight acquisition-order catalogue for stable display numbering."""

    def _query() -> list[dict]:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, created_at,
                           ROW_NUMBER() OVER (ORDER BY created_at ASC, id ASC) AS catalog_number
                    FROM reviews
                    WHERE is_deleted = FALSE
                    ORDER BY created_at ASC, id ASC
                    """
                )
                return [
                    {
                        "id": row[0],
                        "created_at": row[1],
                        "catalog_number": int(row[2]),
                    }
                    for row in cur.fetchall()
                ]
        finally:
            try:
                next(db_gen, None)
            except Exception:
                pass

    items = await asyncio.to_thread(_query)
    return {"items": items, "total": len(items)}


@router.get("/deleted")
async def list_deleted_reviews(_admin: str = Depends(verify_admin)):
    """Admin-only trash listing used by the existing restore workflow."""

    def _query() -> list[dict]:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {REVIEW_COLUMNS} FROM reviews r "
                    "WHERE r.is_deleted = TRUE ORDER BY r.updated_at DESC"
                )
                return [_build_review_response(row, conn) for row in cur.fetchall()]
        finally:
            try:
                next(db_gen, None)
            except Exception:
                pass

    reviews = await asyncio.to_thread(_query)
    return {"reviews": reviews, "total": len(reviews)}


@router.get("/search")
async def search_reviews_endpoint(
    request: Request,
    q: str = QueryParam(..., min_length=2, max_length=200, description="Search query"),
    mode: Literal["standard", "ai"] = QueryParam("standard"),
    limit: int = QueryParam(20, ge=1, le=100)
):
    """Dual-mode search for reviews."""
    from services.gemini import semantic_search
    AI_SEARCH_MAX_REVIEWS = 150
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(status_code=422, detail="Search query is too short")

    def _get_ai_index() -> list[dict]:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT r.id, m.title, COALESCE(m.overview, '')
                    FROM reviews r
                    JOIN movies m ON m.id = r.movie_id
                    WHERE r.is_deleted = FALSE
                    ORDER BY r.created_at DESC
                    LIMIT %s
                    """,
                    (AI_SEARCH_MAX_REVIEWS + 1,),
                )
                return [
                    {"id": row[0], "title": row[1], "overview": row[2]}
                    for row in cur.fetchall()
                ]
        finally:
            try:
                next(db_gen, None)
            except Exception:
                pass

    def _get_reviews_by_ids(review_ids: list[int]) -> list[dict]:
        if not review_ids:
            return []
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {REVIEW_COLUMNS} FROM reviews r "
                    "WHERE r.id = ANY(%s) AND r.is_deleted = FALSE",
                    (review_ids,),
                )
                rows = cur.fetchall()
            by_id = {row[0]: _build_review_response(row, conn) for row in rows}
            return [by_id[review_id] for review_id in review_ids if review_id in by_id]
        finally:
            try:
                next(db_gen, None)
            except Exception:
                pass

    if mode == "ai":
        # Public endpoint → protect the Gemini free-tier quota from spam/bots.
        # Per-IP limit for honest users + a global backstop that holds even if
        # X-Forwarded-For is spoofed to dodge the per-IP bucket.
        if not check_rate_limit(
            client_ip(request), scope="ai_search"
        ) or not check_global_rate_limit(scope="ai_search"):
            raise HTTPException(
                status_code=429,
                detail="AI 搜尋太頻繁，請稍候約一分鐘再試，或改用一般搜尋。",
            )
        ai_index = await asyncio.to_thread(_get_ai_index)
        if len(ai_index) > AI_SEARCH_MAX_REVIEWS:
            raise HTTPException(
                status_code=422,
                detail=f"AI search is unavailable when review count exceeds {AI_SEARCH_MAX_REVIEWS}. Use standard search."
            )
        limit = min(limit, 50)
        relevant_ids = await semantic_search(q, ai_index)
        sorted_results = await asyncio.to_thread(_get_reviews_by_ids, relevant_ids[:limit])
        
        return {
            "results": sorted_results,
            "mode": "ai",
            "total": len(sorted_results),
            "query": q
        }
    else:
        # Standard search (ILIKE on title, overview, review_text)
        def _standard_search():
            db_gen = get_db()
            conn = next(db_gen)
            try:
                with conn.cursor() as cur:
                    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    search_term = f"%{escaped}%"
                    title_prefix = f"{escaped}%"
                    base_from = "FROM reviews r JOIN movies m ON r.movie_id = m.id"
                    where = (
                        "WHERE r.is_deleted = FALSE AND ("
                        "m.title ILIKE %s ESCAPE '\\' OR m.overview ILIKE %s ESCAPE '\\' "
                        "OR r.review_text ILIKE %s ESCAPE '\\')"
                    )

                    cur.execute(f"SELECT COUNT(*) {base_from} {where}", (search_term, search_term, search_term))
                    total = cur.fetchone()[0]

                    # Relevance: title-starts-with first, then title-contains,
                    # then plot/review-text matches; newest first within each tier.
                    order_by = (
                        "ORDER BY CASE "
                        "WHEN m.title ILIKE %s ESCAPE '\\' THEN 0 "
                        "WHEN m.title ILIKE %s ESCAPE '\\' THEN 1 "
                        "ELSE 2 END, r.created_at DESC"
                    )
                    cur.execute(
                        f"SELECT {REVIEW_COLUMNS} {base_from} {where} {order_by} LIMIT %s",
                        (search_term, search_term, search_term, title_prefix, search_term, limit)
                    )
                    rows = cur.fetchall()
                    return [_build_review_response(r, conn) for r in rows], total
            finally:
                try:
                    next(db_gen, None)
                except Exception:
                    pass

        results, total = await asyncio.to_thread(_standard_search)
        return {
            "results": results,
            "mode": "standard",
            "total": total,
            "query": q
        }


@router.get("/featured")
async def get_featured_reviews():
    """Return ALL manually-featured reviews for the hero carousel.

    Ordered most-recently-watched first; empty list if none are pinned.
    Declared before /{review_id} so the literal path wins; the int path
    converter would reject "featured" anyway, but this keeps it explicit.
    """

    def _query() -> list[dict]:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {REVIEW_COLUMNS} FROM reviews r "
                    "LEFT JOIN (SELECT review_id, MAX(watched_date) AS lw "
                    "FROM watch_history GROUP BY review_id) wh ON wh.review_id = r.id "
                    "WHERE r.is_featured = TRUE AND r.is_deleted = FALSE "
                    "ORDER BY wh.lw DESC NULLS LAST, r.created_at DESC"
                )
                rows = cur.fetchall()
                result = [_build_review_response(row, conn) for row in rows]
            next(db_gen, None)
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return result

    return await asyncio.to_thread(_query)


@router.post("/{review_id}/feature")
async def toggle_featured(review_id: int, _admin: str = Depends(verify_admin)):
    """Toggle whether a review is featured on the hero carousel.

    Multiple reviews may be featured at once — this simply flips the one
    review's flag; it does not affect any others.
    """

    def _toggle() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT is_featured FROM reviews WHERE id = %s AND is_deleted = FALSE",
                    (review_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Review not found")
                new_state = not bool(row[0])
                cur.execute(
                    "UPDATE reviews SET is_featured = %s WHERE id = %s",
                    (new_state, review_id),
                )
            next(db_gen, None)
        except HTTPException:
            raise
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return {"is_featured": new_state}

    result = await asyncio.to_thread(_toggle)
    library_cache.invalidate()
    return result


@router.get("/{review_id}")
async def get_review(review_id: int):
    """Get a single review with full movie data, genres, watch history, and computed scores."""

    def _query() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {REVIEW_COLUMNS} FROM reviews r "
                    "WHERE r.id = %s AND r.is_deleted = FALSE",
                    (review_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Review not found")
                result = _extend_review_response(_build_review_response(row, conn), conn)
            next(db_gen, None)
        except HTTPException:
            raise
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return result

    return await asyncio.to_thread(_query)


@router.post("", status_code=201)
async def create_review(body: ReviewCreate, background_tasks: BackgroundTasks, _admin: str = Depends(verify_admin)):
    """Create a new review. Upserts the movie/TV title from TMDB first."""
    # 1. Fetch movie/TV details from TMDB
    try:
        movie_data = await tmdb_service.get_media_details(body.tmdb_id, body.media_type or "movie")
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Title not found on TMDB") from exc

    # 2. Upsert movie + genres
    movie_id = await asyncio.to_thread(_upsert_movie_sync, movie_data)

    stored_colors = await asyncio.to_thread(ensure_poster_colors, movie_id)
    if body.color_override and not poster_colors.is_allowed_override(body.color_override, stored_colors):
        raise HTTPException(status_code=422, detail="color_override must be one of the film's swatches")

    # Trigger background task for palette (using poster as main visual)
    backdrop_url = movie_data.get("poster_path")
    if backdrop_url and not backdrop_url.startswith('http'):
        backdrop_url = f"https://image.tmdb.org/t/p/w500{backdrop_url}"
    background_tasks.add_task(
        _extract_and_save_movie_palette,
        movie_id=movie_id,
        backdrop_url=backdrop_url
    )

    # 3. Insert review + watch dates
    def _insert() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO reviews (
                        movie_id, review_text, review_font,
                        spotify_track_id, spotify_track_name, spotify_artist_name,
                        emotion, pacing, acting, cinematography, soundtrack, story,
                        cast_info, ai_recommendation, custom_backdrop_url, ai_related_movies,
                        directors_info, writers_info, overall_score, season_reviews,
                        color_override, preview
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        movie_id,
                        body.review_text,
                        body.review_font,
                        body.spotify_track_id,
                        body.spotify_track_name,
                        body.spotify_artist_name,
                        body.emotion,
                        body.pacing,
                        body.acting,
                        body.cinematography,
                        body.soundtrack,
                        body.story,
                        json.dumps(body.cast_info) if body.cast_info else json.dumps(movie_data.get("cast", [])),
                        body.ai_recommendation,
                        body.custom_backdrop_url,
                        json.dumps(body.ai_related_movies) if body.ai_related_movies else '[]',
                        json.dumps(body.directors_info) if body.directors_info else json.dumps(movie_data.get("directors", [])),
                        json.dumps(body.writers_info) if body.writers_info else json.dumps(movie_data.get("writers", [])),
                        body.overall_score,
                        json.dumps([s.model_dump() for s in body.season_reviews]) if body.season_reviews else '[]',
                        body.color_override,
                        Json(body.preview.model_dump()) if body.preview else None,
                    ),
                )
                review_id: int = cur.fetchone()[0]

                for wd in body.watch_dates:
                    cur.execute(
                        "INSERT INTO watch_history (review_id, watched_date) VALUES (%s, %s)",
                        (review_id, wd),
                    )

                _save_episode_scores(cur, review_id, body.episode_scores)

                # Fetch full review
                cur.execute(
                    f"SELECT {REVIEW_COLUMNS} FROM reviews r WHERE r.id = %s",
                    (review_id,),
                )
                row = cur.fetchone()
                result = _extend_review_response(_build_review_response(row, conn), conn)

            next(db_gen, None)
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return result

    result = await asyncio.to_thread(_insert)
    library_cache.invalidate()
    return result


@router.put("/{review_id}")
async def update_review(review_id: int, body: ReviewUpdate, _admin: str = Depends(verify_admin)):
    """Update review fields and set updated_at = NOW()."""

    # Auto-fetch cast info if missing in DB and empty in body
    cast_to_save = body.cast_info
    if not cast_to_save:
        def _get_tmdb_id_and_cast():
            db_gen = get_db()
            conn = next(db_gen)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT m.tmdb_id, r.cast_info FROM reviews r JOIN movies m ON r.movie_id = m.id WHERE r.id = %s",
                        (review_id,)
                    )
                    row = cur.fetchone()
                    return row if row else None
            finally:
                try:
                    next(db_gen, None)
                except Exception:
                    pass
        row_info = await asyncio.to_thread(_get_tmdb_id_and_cast)
        if row_info:
            tmdb_id, current_cast = row_info
            # Check if current_cast is empty
            is_empty = False
            if not current_cast:
                is_empty = True
            elif isinstance(current_cast, list) and len(current_cast) == 0:
                is_empty = True
            elif isinstance(current_cast, str) and (current_cast == '[]' or current_cast == ''):
                is_empty = True

            if is_empty:
                try:
                    movie_data = await tmdb_service.get_movie_details(tmdb_id)
                    cast_to_save = movie_data.get("cast", [])
                except Exception:
                    pass

    def _update() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                # Build dynamic SET clause
                fields: list[str] = []
                values: list[Any] = []

                field_map = {
                    "review_text": body.review_text,
                    "review_font": body.review_font,
                    "spotify_track_id": body.spotify_track_id,
                    "spotify_track_name": body.spotify_track_name,
                    "spotify_artist_name": body.spotify_artist_name,
                    "emotion": body.emotion,
                    "pacing": body.pacing,
                    "acting": body.acting,
                    "cinematography": body.cinematography,
                    "soundtrack": body.soundtrack,
                    "story": body.story,
                    "ai_recommendation": body.ai_recommendation,
                    "custom_backdrop_url": body.custom_backdrop_url,
                    "ai_related_movies": json.dumps(body.ai_related_movies) if body.ai_related_movies is not None else None,
                    "cast_info": json.dumps(cast_to_save) if cast_to_save else None,
                    "directors_info": json.dumps(body.directors_info) if body.directors_info else None,
                    "writers_info": json.dumps(body.writers_info) if body.writers_info else None,
                    "season_reviews": json.dumps([s.model_dump() for s in body.season_reviews]) if body.season_reviews is not None else None,
                }

                for col, val in field_map.items():
                    if val is not None:
                        fields.append(f"{col} = %s")
                        values.append(val)

                if body.review_text is not None:
                    fields.extend(["tldr_summary = NULL", "tldr_generated_at = NULL"])

                # These three tell "omitted" (keep the stored value) from an
                # explicit null (clear it). The original editor always sends
                # overall_score, so a series can still switch back to the
                # auto season-average total on edit.
                provided = body.model_fields_set
                if "overall_score" in provided:
                    fields.append("overall_score = %s")
                    values.append(body.overall_score)
                if "color_override" in provided:
                    if body.color_override is not None:
                        cur.execute(
                            "SELECT m.poster_colors, r.color_override FROM reviews r "
                            "JOIN movies m ON m.id = r.movie_id "
                            "WHERE r.id = %s AND r.is_deleted = FALSE",
                            (review_id,),
                        )
                        current = cur.fetchone()
                        if current and not poster_colors.is_allowed_override(
                            body.color_override, current[0], current[1]
                        ):
                            raise HTTPException(
                                status_code=422,
                                detail="color_override must be one of the film's swatches",
                            )
                    fields.append("color_override = %s")
                    values.append(body.color_override)
                if "preview" in provided:
                    fields.append("preview = %s")
                    values.append(Json(body.preview.model_dump()) if body.preview else None)

                fields.append("updated_at = NOW()")
                values.append(review_id)

                cur.execute(
                    f"UPDATE reviews SET {', '.join(fields)} WHERE id = %s AND is_deleted = FALSE RETURNING id",
                    values,
                )
                updated = cur.fetchone()
                if not updated:
                    raise HTTPException(status_code=404, detail="Review not found")

                if body.watch_dates is not None:
                    _replace_watch_dates(cur, review_id, body.watch_dates)

                if body.episode_scores is not None:
                    _save_episode_scores(cur, review_id, body.episode_scores)

                # The saved review supersedes any autosaved draft of it.
                cur.execute("DELETE FROM review_drafts WHERE key = %s", (f"review:{review_id}",))

                cur.execute(
                    f"SELECT {REVIEW_COLUMNS} FROM reviews r WHERE r.id = %s",
                    (review_id,),
                )
                row = cur.fetchone()
                result = _extend_review_response(_build_review_response(row, conn), conn)

            next(db_gen, None)
        except HTTPException:
            raise
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return result

    result = await asyncio.to_thread(_update)
    library_cache.invalidate()
    return result


@router.delete("/{review_id}")
async def delete_review(review_id: int, _admin: str = Depends(verify_admin)):
    """Soft delete a review (set is_deleted = true)."""

    def _delete() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE reviews SET is_deleted = TRUE, is_featured = FALSE, updated_at = NOW() "
                    "WHERE id = %s AND is_deleted = FALSE RETURNING id",
                    (review_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Review not found")
            next(db_gen, None)
        except HTTPException:
            raise
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return {"success": True, "id": review_id}

    result = await asyncio.to_thread(_delete)
    library_cache.invalidate()
    return result


@router.post("/{review_id}/restore")
async def restore_review(review_id: int, _admin: str = Depends(verify_admin)):
    """Restore a soft-deleted review."""

    def _restore() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE reviews SET is_deleted = FALSE, updated_at = NOW() "
                    "WHERE id = %s AND is_deleted = TRUE RETURNING id",
                    (review_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Review not found")
            next(db_gen, None)
        except HTTPException:
            raise
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return {"success": True, "id": review_id}

    result = await asyncio.to_thread(_restore)
    library_cache.invalidate()
    return result


@router.post("/{review_id}/watch")
async def add_watch_date(review_id: int, body: WatchDateAdd, _admin: str = Depends(verify_admin)):
    """Add a watch date to a review."""

    def _add() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                # Verify review exists
                cur.execute(
                    "SELECT id FROM reviews WHERE id = %s AND is_deleted = FALSE",
                    (review_id,),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=404, detail="Review not found")

                cur.execute(
                    "INSERT INTO watch_history (review_id, watched_date) VALUES (%s, %s) RETURNING id, watched_date",
                    (review_id, body.watched_date),
                )
                watch_row = cur.fetchone()

            next(db_gen, None)
        except HTTPException:
            raise
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return {"id": watch_row[0], "watched_date": str(watch_row[1])}

    result = await asyncio.to_thread(_add)
    library_cache.invalidate()
    return result


@router.delete("/{review_id}/watch/{watch_id}")
async def remove_watch_date(review_id: int, watch_id: int, _admin: str = Depends(verify_admin)):
    """Remove a watch date from a review."""

    def _remove() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM watch_history WHERE id = %s AND review_id = %s RETURNING id",
                    (watch_id, review_id),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Watch date not found")
            next(db_gen, None)
        except HTTPException:
            raise
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return {"success": True}

    result = await asyncio.to_thread(_remove)
    library_cache.invalidate()
    return result


def _edit_watch(review_id: int, watch_id: int, body: WatchEdit) -> dict:
    """Rewrite one watch record; returns it as it now reads.

    The rules are the ones logging follows, so an edited library looks like
    one that was logged that way from the start: a film has one record a day,
    and a series' runs of one season that touch or overlap on a day are one
    record. Moving a run onto such a day therefore joins them, and a record of
    that day that names no episodes is taken over.
    """
    has_run = body.season is not None
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT m.media_type FROM reviews r JOIN movies m ON m.id = r.movie_id "
            "WHERE r.id = %s AND r.is_deleted = FALSE",
            (review_id,),
        )
        found = cur.fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="Review not found")
        is_series = (found[0] or "movie") == "tv"
        if has_run and not is_series:
            raise HTTPException(status_code=422, detail="season and episodes only apply to a series")

        cur.execute(
            "SELECT id, watched_date, season_number, episode_from, episode_to FROM watch_history "
            "WHERE review_id = %s ORDER BY id FOR UPDATE",
            (review_id,),
        )
        rows = cur.fetchall()
        target = next((row for row in rows if row[0] == watch_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Watch date not found")
        same_day = [row for row in rows if row[0] != watch_id and row[1] == body.watched_date]

        absorbed: list[int] = []
        if not has_run:
            if target[2] is not None:
                raise HTTPException(status_code=422, detail="This record names its episodes; send them with the edit")
            if same_day:
                raise HTTPException(status_code=409, detail="That day already has a record")
            first = last = None
        else:
            first, last = body.episode_from, body.episode_to
            joined = [
                row for row in same_day
                if row[2] == body.season and row[3] <= last + 1 and row[4] >= first - 1
            ]
            if joined:
                first = min(first, *(row[3] for row in joined))
                last = max(last, *(row[4] for row in joined))
            absorbed = [row[0] for row in joined] + [row[0] for row in same_day if row[2] is None]

        cur.execute(
            "UPDATE watch_history SET watched_date = %s, season_number = %s, episode_from = %s, episode_to = %s "
            "WHERE id = %s",
            (body.watched_date, body.season, first, last, watch_id),
        )
        if absorbed:
            cur.execute("DELETE FROM watch_history WHERE id = ANY(%s)", (absorbed,))
    return {
        "id": watch_id, "watched_date": str(body.watched_date),
        "season": body.season, "episode_from": first, "episode_to": last,
        "joined": len(absorbed),
    }


@router.put("/{review_id}/watch/{watch_id}")
async def edit_watch(review_id: int, watch_id: int, body: WatchEdit, _admin: str = Depends(verify_admin)):
    """Admin-only: change the day, and for a series the episodes, of one watch record."""
    result = await asyncio.to_thread(_edit_watch, review_id, watch_id, body)
    library_cache.invalidate()
    return result
