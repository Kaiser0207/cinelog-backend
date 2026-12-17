"""30-second track previews from the public iTunes Search API."""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from typing import Any, Iterable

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


# Words that make a recording another version of the song rather than the song itself.
_VERSION_WORDS = frozenset((
    "instrumental", "karaoke", "cover", "live", "remix", "mix", "acoustic", "demo", "edit", "version",
    "remaster", "remastered", "reprise", "piano", "orchestral", "tribute", "extended", "radio",
))
# What may follow a song's name without making it another version: who else is on it, where it is from.
_CREDIT_WORDS = frozenset(("feat", "ft", "featuring", "with", "from", "original"))


def _words(text: str | None) -> list[str]:
    """Lower-case Latin words and numbers of a name; accents folded, everything else dropped."""
    # An apostrophe joins a word ("Muad'Dib", "Widow's"), straight or curly.
    joined = re.sub(r"['’‘`]", "", text or "")
    folded = unicodedata.normalize("NFKD", joined).encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", folded)


def _same_song(wanted: list[str], offered: list[str]) -> bool:
    """Whether two names are one song: equal, or one only adds a credit ("feat. X", "from Y")."""
    if not wanted or not offered:
        return False
    short, long = sorted((wanted, offered), key=len)
    if long[:len(short)] != short:
        return False
    extra = long[len(short):]
    return not extra or (extra[0] in _CREDIT_WORDS and not _VERSION_WORDS.intersection(extra))


def _names_film(album: list[str], film_titles: Iterable[str | None]) -> bool:
    padded = f" {' '.join(album)} "
    for title in film_titles:
        words = _words(title)
        # A title of a word or two letters ("Up", "It") would be found in anything.
        if len("".join(words)) >= 3 and f" {' '.join(words)} " in padded:
            return True
    return False


def confident_match(
    candidates: list[dict[str, Any]], song: str, film_titles: Iterable[str | None] = (),
) -> dict[str, Any] | None:
    """The one candidate that is safely this song, or None when a person should choose.

    Several recordings share a name (another film's cue, an instrumental, a
    cover), so a name alone is not enough: the candidate must carry the song's
    name and sit on an album that names the film. When more than one does, they
    must be the same recording (the same name on the same album, as two
    storefronts list it); otherwise nothing is picked.
    """
    wanted = _words(song)
    titles = list(film_titles)
    fits = [
        candidate for candidate in candidates
        if _same_song(wanted, _words(candidate.get("name"))) and _names_film(_words(candidate.get("album")), titles)
    ]
    if not fits:
        return None
    exact = [candidate for candidate in fits if _words(candidate.get("name")) == wanted]
    pool = exact or fits
    recordings = {(tuple(_words(candidate.get("name"))), tuple(_words(candidate.get("album")))) for candidate in pool}
    return pool[0] if len(recordings) == 1 else None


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
