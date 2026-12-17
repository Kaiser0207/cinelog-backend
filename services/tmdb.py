import os
from typing import Any

import httpx
from dotenv import load_dotenv

from models import MovieSearchResult, MovieDetail, GenreOut, SeasonOut

load_dotenv()

TMDB_API_KEY = os.getenv("TMDB_API_KEY", "")
# Overridable so tests and local setups can point at a stand-in server.
TMDB_BASE_URL = (os.getenv("TMDB_BASE_URL") or "https://api.themoviedb.org/3").rstrip("/")
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"

# Movie genre ids → 繁中. TV uses a partly different set (10759 動作冒險, 10765
# 科幻奇幻, etc.); 16 (動畫) is shared, which is all anime detection needs.
TMDB_GENRE_TW_MAP = {
    28: "動作", 12: "冒險", 16: "動畫", 35: "喜劇", 80: "犯罪",
    99: "紀錄", 18: "劇情", 10751: "家庭", 14: "奇幻", 36: "歷史",
    27: "恐怖", 10402: "音樂", 9648: "懸疑", 10749: "愛情", 878: "科幻",
    10770: "電視電影", 53: "驚悚", 10752: "戰爭", 37: "西部",
}
TMDB_TV_GENRE_TW_MAP = {
    10759: "動作冒險", 16: "動畫", 35: "喜劇", 80: "犯罪", 99: "紀錄",
    18: "劇情", 10751: "家庭", 10762: "兒童", 9648: "懸疑", 10763: "新聞",
    10764: "實境", 10765: "科幻奇幻", 10766: "肥皂劇", 10767: "脫口秀",
    10768: "戰爭政治", 37: "西部",
}

ANIMATION_GENRE_ID = 16


def detect_anime(genre_ids, origin_country=None, original_language=None) -> bool:
    """Anime = Animation genre AND Japanese origin (per the user's rule)."""
    has_animation = ANIMATION_GENRE_ID in (genre_ids or [])
    is_japanese = ("JP" in (origin_country or [])) or (original_language == "ja")
    return bool(has_animation and is_japanese)


_CHINESE_LANGUAGES = {"zh", "cn"}


def localized_titles(data: dict[str, Any], *, title_key: str, original_key: str) -> dict[str, str | None]:
    """Pick the Traditional Chinese, English and original titles of a title.

    ``data`` is a zh-TW detail response with ``translations`` appended;
    ``title_key`` is ``title`` for films and ``name`` for series. Each value is
    None when TMDB has nothing suitable. Simplified Chinese is never used: a
    missing Taiwan title falls back to Hong Kong, then to nothing.
    """
    translations = data.get("translations", {}).get("translations", [])

    def translated(language: str, regions: tuple[str | None, ...]) -> str | None:
        for region in regions:
            for entry in translations:
                if entry.get("iso_639_1") != language:
                    continue
                if region is not None and entry.get("iso_3166_1") != region:
                    continue
                value = ((entry.get("data") or {}).get(title_key) or "").strip()
                if value:
                    return value
        return None

    original = (data.get(original_key) or "").strip() or None
    listed = (data.get(title_key) or "").strip() or None
    original_language = data.get("original_language")
    title_en = translated("en", ("US", None)) or (original if original_language == "en" else None)

    title_zh = translated("zh", ("TW",))
    if title_zh is None:
        if original_language in _CHINESE_LANGUAGES:
            title_zh = original
        elif listed and listed not in (original, title_en):
            title_zh = listed
        else:
            # The zh-TW response only echoed another language's title.
            title_zh = translated("zh", ("HK",))
    return {"title_zh": title_zh, "title_en": title_en, "original_title": original}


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

    genres = [
        GenreOut(id=g["id"], name=TMDB_GENRE_TW_MAP.get(g["id"], g["name"]))
        for g in data.get("genres", [])
    ]
    genre_ids = [g["id"] for g in data.get("genres", [])]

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
        media_type="movie",
        is_anime=detect_anime(genre_ids, original_language=original_lang),
        **localized_titles(data, title_key="title", original_key="original_title"),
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


# ---------------------------------------------------------------------------
# TV / anime
# ---------------------------------------------------------------------------

async def search_multi(query: str) -> list[dict[str, Any]]:
    """Search TMDB across movies AND TV. Each result is tagged with media_type
    ('movie'/'tv') and is_anime. People results are dropped."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{TMDB_BASE_URL}/search/multi",
            params={"api_key": TMDB_API_KEY, "query": query, "page": 1, "language": "zh-TW"},
        )
        resp.raise_for_status()
        data = resp.json()

    results: list[dict[str, Any]] = []
    for item in data.get("results", []):
        media_type = item.get("media_type")
        if media_type not in ("movie", "tv"):
            continue
        title = item.get("title") or item.get("name") or ""
        release_date = item.get("release_date") or item.get("first_air_date")
        genre_ids = item.get("genre_ids", [])
        is_anime = detect_anime(
            genre_ids,
            origin_country=item.get("origin_country"),
            original_language=item.get("original_language"),
        )
        results.append(
            MovieSearchResult(
                tmdb_id=item["id"],
                title=title,
                poster_path=item.get("poster_path"),
                backdrop_path=item.get("backdrop_path"),
                release_date=release_date,
                overview=item.get("overview"),
                genre_ids=genre_ids,
                media_type=media_type,
                is_anime=is_anime,
            ).model_dump()
        )
        if len(results) >= 10:
            break
    return results


async def get_tv_details(tmdb_id: int) -> dict[str, Any]:
    """Fetch full TV-series details from TMDB, mapped onto the MovieDetail shape
    (title=name, release_date=first_air_date, runtime=episode runtime) plus
    season/episode counts and a per-season breakdown for the heatmap grid."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{TMDB_BASE_URL}/tv/{tmdb_id}",
            params={
                "api_key": TMDB_API_KEY,
                "append_to_response": "credits,images,translations",
                "language": "zh-TW",
                "include_image_language": "en,null",
            },
        )
        resp.raise_for_status()
        data = resp.json()

    genres = [
        GenreOut(id=g["id"], name=TMDB_TV_GENRE_TW_MAP.get(g["id"], g["name"]))
        for g in data.get("genres", [])
    ]
    genre_ids = [g["id"] for g in data.get("genres", [])]

    origin_country = data.get("origin_country") or []
    original_lang = data.get("original_language")
    is_anime = detect_anime(genre_ids, origin_country, original_lang)
    is_asian = original_lang in {"zh", "ja", "ko", "th", "hi", "vi", "ms", "id", "cn"}

    credits_data = data.get("credits", {})
    if not is_asian:
        async with httpx.AsyncClient(timeout=15) as client:
            credits_resp = await client.get(
                f"{TMDB_BASE_URL}/tv/{tmdb_id}/credits",
                params={"api_key": TMDB_API_KEY, "language": "en-US"},
            )
            if credits_resp.status_code == 200:
                credits_data = credits_resp.json()

    cast = [
        {
            "id": c.get("id"),
            "name": c.get("name"),
            "character": c.get("character"),
            "profile_path": c.get("profile_path"),
        }
        for c in credits_data.get("cast", [])[:6]
    ]

    # TV has no single "director" — creators are the closest equivalent.
    directors = [
        {"id": c.get("id"), "name": c.get("name")}
        for c in data.get("created_by", [])
    ]
    crew_data = credits_data.get("crew", [])
    writers = [
        {"id": c.get("id"), "name": c.get("name")}
        for c in crew_data if c.get("job") in ("Writer", "Story", "Screenplay")
    ]

    backdrops = [
        b.get("file_path")
        for b in data.get("images", {}).get("backdrops", [])[:10]
        if b.get("file_path")
    ]

    overview = data.get("overview")
    final_title = data.get("name", "")
    if not is_asian:
        for t in data.get("translations", {}).get("translations", []):
            if t.get("iso_639_1") == "en":
                tdata = t.get("data", {})
                if not overview:
                    overview = tdata.get("overview", "")
                en_title = tdata.get("name", "")
                if en_title:
                    final_title = en_title
                break
        if final_title == data.get("name", "") and data.get("original_name"):
            final_title = data.get("original_name")

    # Per-season breakdown — skip "Season 0" (specials) for the heatmap.
    seasons = [
        SeasonOut(
            season_number=s.get("season_number"),
            name=s.get("name"),
            episode_count=s.get("episode_count", 0),
            air_date=s.get("air_date"),
            poster_path=s.get("poster_path"),
            overview=s.get("overview"),
        )
        for s in data.get("seasons", [])
        if s.get("season_number", 0) >= 1 and s.get("episode_count", 0) > 0
    ]

    episode_run_time = data.get("episode_run_time") or []
    runtime = episode_run_time[0] if episode_run_time else None

    detail = MovieDetail(
        tmdb_id=data["id"],
        title=final_title,
        poster_path=data.get("poster_path"),
        backdrop_path=data.get("backdrop_path"),
        release_date=data.get("first_air_date"),
        overview=overview,
        runtime=runtime,
        genres=genres,
        cast=cast,
        backdrops=backdrops,
        directors=directors,
        writers=writers,
        media_type="tv",
        is_anime=is_anime,
        number_of_seasons=data.get("number_of_seasons"),
        number_of_episodes=data.get("number_of_episodes"),
        seasons=seasons,
        **localized_titles(data, title_key="name", original_key="original_name"),
    )
    return detail.model_dump()


async def get_media_details(tmdb_id: int, media_type: str = "movie") -> dict[str, Any]:
    """Dispatch to the movie or TV detail fetcher based on media_type."""
    if media_type == "tv":
        return await get_tv_details(tmdb_id)
    return await get_movie_details(tmdb_id)
