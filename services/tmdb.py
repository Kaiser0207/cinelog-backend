import os
from typing import Any

import httpx
from dotenv import load_dotenv

from models import MovieSearchResult, MovieDetail, GenreOut

load_dotenv()

TMDB_API_KEY = os.getenv("TMDB_API_KEY", "")
TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"


def poster_url(path: str | None, size: str = "w500") -> str | None:
    if not path:
        return None
    return f"{TMDB_IMAGE_BASE}/{size}{path}"


def backdrop_url(path: str | None, size: str = "w1280") -> str | None:
    if not path:
        return None
    return f"{TMDB_IMAGE_BASE}/{size}{path}"


def image_url(path: str | None, size: str = "original") -> str | None:
    if not path:
        return None
    return f"{TMDB_IMAGE_BASE}/{size}{path}"


async def search_movies(query: str) -> list[dict[str, Any]]:
    """Search TMDB for movies matching *query*. Returns up to 10 results."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{TMDB_BASE_URL}/search/movie",
            params={"api_key": TMDB_API_KEY, "query": query, "page": 1, "language": "zh-TW"},
        )
        resp.raise_for_status()
        data = resp.json()

    results: list[dict[str, Any]] = []
    for item in data.get("results", [])[:10]:
        results.append(
            MovieSearchResult(
                tmdb_id=item["id"],
                title=item.get("title", ""),
                poster_path=item.get("poster_path"),
                backdrop_path=item.get("backdrop_path"),
                release_date=item.get("release_date"),
                overview=item.get("overview"),
                genre_ids=item.get("genre_ids", []),
            ).model_dump()
        )
    return results


async def get_movie_details(tmdb_id: int) -> dict[str, Any]:
    """Fetch full movie details (including genres) from TMDB."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{TMDB_BASE_URL}/movie/{tmdb_id}",
            params={"api_key": TMDB_API_KEY, "append_to_response": "credits,images,translations", "language": "zh-TW", "include_image_language": "en,null"},
        )
        resp.raise_for_status()
        data = resp.json()

    TMDB_GENRE_TW_MAP = {
        28: "動作", 12: "冒險", 16: "動畫", 35: "喜劇", 80: "犯罪",
        99: "紀錄", 18: "劇情", 10751: "家庭", 14: "奇幻", 36: "歷史",
        27: "恐怖", 10402: "音樂", 9648: "懸疑", 10749: "愛情", 878: "科幻",
        10770: "電視電影", 53: "驚悚", 10752: "戰爭", 37: "西部"
    }

    genres = [
        GenreOut(id=g["id"], name=TMDB_GENRE_TW_MAP.get(g["id"], g["name"]))
        for g in data.get("genres", [])
    ]

    asian_langs = {"zh", "ja", "ko", "th", "hi", "vi", "ms", "id", "cn"}
    original_lang = data.get("original_language")
    is_asian = original_lang in asian_langs

    credits_data = data.get("credits", {})
    if not is_asian:
        # Fetch English credits for non-Asian movies to get English names (e.g. Greek directors -> English)
        async with httpx.AsyncClient(timeout=15) as client:
            credits_resp = await client.get(
                f"{TMDB_BASE_URL}/movie/{tmdb_id}/credits",
                params={"api_key": TMDB_API_KEY, "language": "en-US"},
            )
            if credits_resp.status_code == 200:
                credits_data = credits_resp.json()

    cast_data = credits_data.get("cast", [])[:6]
    cast = [
        {
            "id": c.get("id"),
            "name": c.get("name"),
            "character": c.get("character"),
            "profile_path": c.get("profile_path"),
        }
        for c in cast_data
    ]

    crew_data = credits_data.get("crew", [])
    directors = [
        {"id": c.get("id"), "name": c.get("name")}
        for c in crew_data if c.get("job") == "Director"
    ]
    writers = [
        {"id": c.get("id"), "name": c.get("name")}
        for c in crew_data if c.get("job") in ("Screenplay", "Writer", "Story")
    ]

    backdrops_data = data.get("images", {}).get("backdrops", [])[:10]
    backdrops = [b.get("file_path") for b in backdrops_data if b.get("file_path")]

    overview = data.get("overview")
    if not overview:
        for t in data.get("translations", {}).get("translations", []):
            if t.get("iso_639_1") == "en":
                overview = t.get("data", {}).get("overview", "")
                break

    # Determine title based on original_language
    final_title = data.get("title", "")
    if not is_asian:
        # For non-Asian movies, try to get English title
        for t in data.get("translations", {}).get("translations", []):
            if t.get("iso_639_1") == "en":
                en_title = t.get("data", {}).get("title", "")
                if en_title:
                    final_title = en_title
                break
        # Fallback to original_title if English title not found
        if final_title == data.get("title", "") and data.get("original_title"):
            final_title = data.get("original_title")

    detail = MovieDetail(
        tmdb_id=data["id"],
        title=final_title,
        poster_path=data.get("poster_path"),
        backdrop_path=data.get("backdrop_path"),
        release_date=data.get("release_date"),
        overview=overview,
        runtime=data.get("runtime"),
        genres=genres,
        cast=cast,
        backdrops=backdrops,
        directors=directors,
        writers=writers,
    )
    return detail.model_dump()


async def get_recommendations(tmdb_id: int) -> list[dict]:
    """Get similar/recommended movies from TMDB."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{TMDB_BASE_URL}/movie/{tmdb_id}/recommendations",
            params={"api_key": TMDB_API_KEY, "language": "zh-TW", "page": 1},
        )
        resp.raise_for_status()
        data = resp.json()

    results = []
    for item in data.get("results", [])[:8]:
        results.append({
            "tmdb_id": item["id"],
            "title": item.get("title", ""),
            "poster_path": item.get("poster_path"),
            "release_date": item.get("release_date"),
            "vote_average": item.get("vote_average"),
        })
    return results

async def get_movie_overview_en(tmdb_id: int) -> dict[str, str]:
    """Get english overview for a movie."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{TMDB_BASE_URL}/movie/{tmdb_id}",
            params={"api_key": TMDB_API_KEY, "language": "en-US"},
        )
        if resp.status_code != 200:
            return {"overview": ""}
        data = resp.json()
    return {"overview": data.get("overview", "")}
