import os
import time
from typing import Any

import httpx
from dotenv import load_dotenv

from models import SpotifyTrack

load_dotenv()

SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")

_cached_token: str | None = None
_token_expires_at: float = 0.0


async def _get_access_token() -> str:
    """Obtain a Spotify access token using Client Credentials flow, with caching."""
    global _cached_token, _token_expires_at

    if _cached_token and time.time() < _token_expires_at - 60:
        return _cached_token

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(
            "https://accounts.spotify.com/api/token",
            data={
                "grant_type": "client_credentials",
                "client_id": SPOTIFY_CLIENT_ID,
                "client_secret": SPOTIFY_CLIENT_SECRET,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        data = resp.json()

    _cached_token = data["access_token"]
    _token_expires_at = time.time() + data.get("expires_in", 3600)
    return _cached_token  # type: ignore[return-value]


async def search_tracks(query: str) -> list[dict[str, Any]]:
    """Search Spotify for tracks matching *query*. Returns up to 5 results."""
    token = await _get_access_token()

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            "https://api.spotify.com/v1/search",
            params={"q": query, "type": "track", "limit": 5},
            headers={"Authorization": f"Bearer {token}"},
        )
        resp.raise_for_status()
        data = resp.json()

    tracks: list[dict[str, Any]] = []
    for item in data.get("tracks", {}).get("items", []):
        artists = item.get("artists", [])
        images = item.get("album", {}).get("images", [])
        tracks.append(
            SpotifyTrack(
                track_id=item["id"],
                name=item.get("name", ""),
                artist=artists[0]["name"] if artists else "Unknown",
                album_art_url=images[0]["url"] if images else None,
                preview_url=item.get("preview_url"),
            ).model_dump()
        )
    return tracks
