import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Depends, Request

from database import get_db
from services import library_cache
from services import tmdb as tmdb_service
from routers.auth import verify_admin
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip

router = APIRouter(prefix="/api/movies", tags=["movies"])


def _limit_external(request: Request, scope: str, *, per_ip: int = 30, global_max: int = 600):
    if not check_rate_limit(
        client_ip(request), scope=scope, max_requests=per_ip, window=60
    ) or not check_global_rate_limit(
        scope=scope, max_requests=global_max, window=60
    ):
        raise HTTPException(status_code=429, detail="External search limit reached; try again shortly")


def _upsert_movie_and_genres(movie_data: dict[str, Any]) -> int:
    """Upsert a movie and its genres into the DB. Returns the internal movie id."""
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            # Upsert movie (also TV/anime: media_type + season/episode counts)
            cur.execute(
                """
                INSERT INTO movies (
                    tmdb_id, title, runtime, backdrop_path, poster_path, release_date, overview,
                    media_type, is_anime, number_of_seasons, number_of_episodes, seasons
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                    seasons = EXCLUDED.seasons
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
                ),
            )
            movie_id: int = cur.fetchone()[0]

            # Upsert genres and link them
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
                    """
                    INSERT INTO movie_genres (movie_id, genre_id)
                    VALUES (%s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    (movie_id, genre_id),
                )

        # Commit via the generator
        next(db_gen, None)
    except StopIteration:
        pass
    except Exception:
        try:
            next(db_gen, None)
        except Exception:
            pass
        raise

    return movie_id


@router.get("/search")
async def search_movies(
    request: Request,
    query: str = Query(..., min_length=2, max_length=100),
):
    """Search TMDB across movies AND TV (each result tagged media_type/is_anime)."""
    _limit_external(request, "tmdb_search", per_ip=30, global_max=500)
    results = await tmdb_service.search_multi(query.strip())
    return results


@router.get("/{tmdb_id}/recommendations")
async def get_recommendations(tmdb_id: int, request: Request):
    """Get TMDB recommended movies for a given movie."""
    _limit_external(request, "tmdb_recommendations", per_ip=20, global_max=400)
    try:
        results = await tmdb_service.get_recommendations(tmdb_id)
        return {"results": results}
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Could not fetch recommendations") from exc


@router.get("/{tmdb_id}/en")
async def get_movie_en(tmdb_id: int, request: Request):
    """Fetch movie English overview from TMDB."""
    _limit_external(request, "tmdb_overview", per_ip=30, global_max=600)
    try:
        return await tmdb_service.get_movie_overview_en(tmdb_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Movie not found on TMDB") from exc


@router.get("/{tmdb_id}")
async def get_movie(
    tmdb_id: int,
    request: Request,
    media_type: str = Query("movie", pattern="^(movie|tv)$"),
):
    """Fetch movie/TV details from TMDB without mutating the database."""
    _limit_external(request, "tmdb_detail", per_ip=20, global_max=400)
    try:
        details = await tmdb_service.get_media_details(tmdb_id, media_type)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Title not found on TMDB") from exc

    return details

@router.post("/migrate-zh")
async def migrate_zh(_admin: str = Depends(verify_admin)):
    """Migrate all movies to zh-TW."""
    def _get_all():
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT tmdb_id FROM movies")
                return [r[0] for r in cur.fetchall()]
        finally:
            try:
                next(db_gen, None)
            except Exception:
                pass
                
    tmdb_ids = await asyncio.to_thread(_get_all)
    count = 0
    for tmdb_id in tmdb_ids:
        try:
            details = await tmdb_service.get_movie_details(tmdb_id)
            await asyncio.to_thread(_upsert_movie_and_genres, details)
            count += 1
            await asyncio.sleep(0.2)
        except Exception:
            pass

    library_cache.invalidate()
    return {"status": "ok", "migrated": count, "total": len(tmdb_ids)}


@router.post("/migrate-crew")
async def migrate_crew(_admin: str = Depends(verify_admin)):
    """Migrate all existing reviews to include directors_info and writers_info."""
    def _get_reviews_to_update():
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT r.id, m.tmdb_id FROM reviews r JOIN movies m ON r.movie_id = m.id"
                )
                return cur.fetchall()
        finally:
            try:
                next(db_gen, None)
            except Exception:
                pass
                
    def _update_review(rev_id, directors, writers, cast):
        import json
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE reviews SET directors_info = %s, writers_info = %s, cast_info = %s WHERE id = %s",
                    (json.dumps(directors), json.dumps(writers), json.dumps(cast), rev_id)
                )
        finally:
            try:
                next(db_gen, None)
            except Exception:
                pass

    reviews = await asyncio.to_thread(_get_reviews_to_update)
    count = 0
    for rev_id, tmdb_id in reviews:
        try:
            details = await tmdb_service.get_movie_details(tmdb_id)
            directors = details.get("directors", [])
            writers = details.get("writers", [])
            cast = details.get("cast", [])
            await asyncio.to_thread(_update_review, rev_id, directors, writers, cast)
            count += 1
            await asyncio.sleep(0.2)
        except Exception:
            pass

    library_cache.invalidate()
    return {"status": "ok", "migrated": count, "total": len(reviews)}
