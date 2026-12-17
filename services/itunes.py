"""30-second track previews from the public iTunes Search API."""
from __future__ import annotations

import logging
import os
import re
from typing import Any

import httpx

logger = logging.getLogger(__name__)

ITUNES_BASE_URL = (os.getenv("ITUNES_BASE_URL") or "https://itunes.apple.com").rstrip("/")
# Taiwan first: it is the storefront the site's readers use; the US catalogue
# fills in soundtracks that are not sold there.
COUNTRIES = ("tw", "us")
MAX_CANDIDATES = 12
_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_STOREFRONT_RE = re.compile(r"^https://music\.apple\.com/([a-z]{2})/")


def _candidate(item: dict[str, Any], country: str) -> dict[str, Any]:
    return {
        "itunes_id": item.get("trackId"),
        "name": item.get("trackName"),
        "artist": item.get("artistName"),
        "album": item.get("collectionName"),
        "url": item.get("previewUrl"),
        "apple_url": item.get("trackViewUrl"),
        "artwork": item.get("artworkUrl100"),
        "duration_ms": item.get("trackTimeMillis"),
        "country": country,
    }


def as_preview(candidate: dict[str, Any]) -> dict[str, Any]:
    """The stored ``preview`` object for a candidate."""
    keys = ("url", "itunes_id", "name", "artist", "album", "apple_url", "artwork")
    return {key: candidate.get(key) for key in keys}


async def search_previews(name: str, artist: str = "") -> list[dict[str, Any]]:
    """Tracks matching a title and artist that have a preview, without
    duplicates. Raises when no storefront could be queried at all."""
    term = f"{name} {artist}".strip()
    candidates: list[dict[str, Any]] = []
    seen: set[Any] = set()
    failures = 0
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        for country in COUNTRIES:
            try:
                response = await client.get(
                    f"{ITUNES_BASE_URL}/search",
                    params={"term": term, "country": country, "media": "music", "entity": "song", "limit": 25},
                )
                response.raise_for_status()
                items = response.json().get("results", [])
            except (httpx.HTTPError, ValueError) as exc:
                failures += 1
                logger.warning("itunes: search failed country=%s error=%s", country, type(exc).__name__)
                continue
            for item in items:
                url, track_id = item.get("previewUrl"), item.get("trackId")
                if not url or not track_id or url in seen or track_id in seen:
                    continue
                seen.update((url, track_id))
                candidates.append(_candidate(item, country))
    if failures == len(COUNTRIES):
        raise RuntimeError("iTunes Search is unavailable")
    return candidates[:MAX_CANDIDATES]


async def lookup_preview(itunes_id: int, apple_url: str | None = None) -> dict[str, Any] | None:
    """The current preview for a known track id, or None if it has none.

    Looked up by id only, never by searching again: a search could silently
    swap in a different recording of the same title.
    """
    match = _STOREFRONT_RE.match(apple_url or "")
    countries = list(dict.fromkeys(([match.group(1)] if match else []) + list(COUNTRIES)))
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        for country in countries:
            try:
                response = await client.get(
                    f"{ITUNES_BASE_URL}/lookup", params={"id": itunes_id, "country": country}
                )
                response.raise_for_status()
                items = response.json().get("results", [])
            except (httpx.HTTPError, ValueError):
                continue
            for item in items:
                if item.get("trackId") == itunes_id and item.get("previewUrl"):
                    return as_preview(_candidate(item, country))
    return None


async def preview_is_gone(url: str) -> bool:
    """Whether a preview URL has definitely stopped working.

    Only an explicit 403/404/410 counts. Timeouts and server errors say
    nothing about the file, so they must not trigger a replacement.
    """
    gone = {403, 404, 410}
    async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False) as client:
        try:
            response = await client.head(url)
            if response.status_code < 300:
                return False
            if response.status_code not in gone | {405}:
                return False
            # Some CDNs refuse HEAD; ask for a single byte before deciding.
            response = await client.get(url, headers={"Range": "bytes=0-0"})
            return response.status_code in gone
        except httpx.HTTPError:
            return False
