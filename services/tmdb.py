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
            params={"api_key": TMDB_API_KEY, "query": query, "page": 1},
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
            params={"api_key": TMDB_API_KEY},
        )
        resp.raise_for_status()
        data = resp.json()

    genres = [
        GenreOut(id=g["id"], name=g["name"])
        for g in data.get("genres", [])
    ]

    detail = MovieDetail(
        tmdb_id=data["id"],
        title=data.get("title", ""),
        poster_path=data.get("poster_path"),
        backdrop_path=data.get("backdrop_path"),
        release_date=data.get("release_date"),
        overview=data.get("overview"),
        runtime=data.get("runtime"),
        genres=genres,
    )
    return detail.model_dump()
