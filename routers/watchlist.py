"""The watchlist: titles to watch that are not in the library yet.

One row per title (TMDB id + media type). A row is added by hand or by
adopting a visitor's suggestion, and goes away once the title is logged.
Reading is public; every change is admin-only. What the catalogue says about a
title is copied into its row when it is added, so the public page never waits
on TMDB.

The suggestions and library routers keep the watchlist in step through the
helpers at the end of this module.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import psycopg2.extras
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from database import db_conn
from models import WatchlistCreate, WatchlistNoteUpdate
from routers.auth import verify_admin
from services import stats
from services import tmdb as tmdb_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])

# How long adopting a suggestion may wait for the catalogue before the entry is
# created from the suggestion alone.
ADOPT_LOOKUP_TIMEOUT = 6.0

# Whether a title has a visible entry in the library. movies.tmdb_id is unique
# across films and series, so the media type has to match as well.
_LOGGED_SQL = """EXISTS (
    SELECT 1 FROM movies m JOIN reviews r ON r.movie_id = m.id
    WHERE m.tmdb_id = {tmdb_id} AND COALESCE(m.media_type, 'movie') = {media_type}
      AND r.is_deleted = FALSE)"""
_ENTRY_LOGGED = _LOGGED_SQL.format(tmdb_id="w.tmdb_id", media_type="w.media_type")
_PARAM_LOGGED = _LOGGED_SQL.format(tmdb_id="%(tmdb_id)s", media_type="%(media_type)s")

# Columns in the order _entry() expects.
_ENTRY_SQL = """
SELECT w.id, w.tmdb_id, w.media_type, w.title, w.title_zh, w.title_en, w.original_title,
       w.poster_path, w.release_year, w.directors, w.overview, w.note,
       w.suggestion_id, s.public_credit, s.submitter_name, s.note, w.created_at
FROM watchlist w
LEFT JOIN suggestions s ON s.id = w.suggestion_id
"""

# The checks live in the statement so that a title logged, or added by another
# request, since the caller last looked cannot slip in a second time.
_INSERT_SQL = f"""
INSERT INTO watchlist (tmdb_id, media_type, title, title_zh, title_en, original_title,
                       poster_path, release_year, directors, overview, note, suggestion_id)
SELECT %(tmdb_id)s, %(media_type)s, %(title)s, %(title_zh)s, %(title_en)s, %(original_title)s,
       %(poster_path)s, %(release_year)s, %(directors)s, %(overview)s, %(note)s, %(suggestion_id)s
WHERE NOT {_PARAM_LOGGED}
ON CONFLICT (tmdb_id, media_type) DO NOTHING
RETURNING id
"""


def _entry(row: tuple) -> dict:
    (
        entry_id, tmdb_id, media_type, title, title_zh, title_en, original_title,
        poster_path, release_year, directors, overview, note,
        suggestion_id, public_credit, from_name, from_note, created_at,
    ) = row
    return {
        "id": entry_id,
        "tmdb_id": tmdb_id,
        "media_type": media_type,
        "title": title,
        "title_zh": title_zh,
        "title_en": title_en,
        "original_title": original_title,
        "poster_path": poster_path,
        "release_year": release_year,
        "directors": directors if isinstance(directors, list) else [],
        "overview": overview,
        "note": note,
        "from_suggestion": suggestion_id is not None,
        # Only a visitor who was told the name and note would be shown gets
        # them shown; suggestions sent before the form said so stay private.
        "from_name": from_name if public_credit else None,
        "from_note": from_note if public_credit else None,
        "created_on": created_at.astimezone(stats.TAIPEI).date().isoformat(),
    }


def catalogue_fields(movie_data: dict[str, Any]) -> dict[str, Any]:
    """The columns filled from TMDB; all empty when ``movie_data`` is.
    A title put on a list that is not logged keeps the same (routers/lists.py)."""
    year = (movie_data.get("release_date") or "")[:4]
    directors = movie_data.get("directors")
    return {
        "title": movie_data.get("title") or None,
        "title_zh": movie_data.get("title_zh") or None,
        "title_en": movie_data.get("title_en") or None,
        "original_title": movie_data.get("original_title") or None,
        "poster_path": movie_data.get("poster_path") or None,
        "release_year": int(year) if year.isdecimal() else None,
        "directors": [
            person["name"]
            for person in (directors if isinstance(directors, list) else [])
            if isinstance(person, dict) and person.get("name")
        ],
        "overview": movie_data.get("overview") or None,
    }


def _state(cur, tmdb_id: int, media_type: str) -> tuple[bool, dict | None]:
    """Whether the title is logged, and its watchlist entry if it has one."""
    key = {"tmdb_id": tmdb_id, "media_type": media_type}
    cur.execute(f"SELECT {_PARAM_LOGGED}", key)
    logged = cur.fetchone()[0]
    cur.execute(_ENTRY_SQL + "WHERE w.tmdb_id = %(tmdb_id)s AND w.media_type = %(media_type)s", key)
    row = cur.fetchone()
    return logged, _entry(row) if row else None


def _insert(cur, fields: dict[str, Any]) -> bool:
    cur.execute(_INSERT_SQL, {**fields, "directors": psycopg2.extras.Json(fields["directors"])})
    return cur.fetchone() is not None


def _entry_by_id(cur, entry_id: int) -> dict | None:
    cur.execute(_ENTRY_SQL + "WHERE w.id = %s", (entry_id,))
    row = cur.fetchone()
    return _entry(row) if row else None


@router.get("")
async def get_watchlist():
    """Public: what is waiting to be watched, newest first.

    A title that has been logged since it was added is left out rather than
    removed here: only the quick log clears its row, and one logged through
    the full editor comes back if that entry is later deleted.
    """

    def _query() -> list[dict]:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(f"{_ENTRY_SQL} WHERE NOT {_ENTRY_LOGGED} ORDER BY w.created_at DESC, w.id DESC")
            return [_entry(row) for row in cur.fetchall()]

    return {"items": await asyncio.to_thread(_query)}


@router.post("")
async def add_to_watchlist(body: WatchlistCreate, _admin: str = Depends(verify_admin)):
    """Admin-only: add a title. 201 with the new entry; 200 with the existing
    one, untouched, when the title is already waiting."""

    def _look() -> tuple[bool, dict | None]:
        with db_conn() as conn, conn.cursor() as cur:
            return _state(cur, body.tmdb_id, body.media_type)

    logged, entry = await asyncio.to_thread(_look)
    if logged:
        raise HTTPException(status_code=409, detail="This title is already in the library")
    if entry is not None:
        return entry

    try:
        movie_data = await tmdb_service.get_media_details(body.tmdb_id, body.media_type)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Could not read this title from TMDB") from exc
    fields = {
        **catalogue_fields(movie_data),
        "tmdb_id": body.tmdb_id,
        "media_type": body.media_type,
        "note": body.note or None,
        "suggestion_id": None,
    }
    fields["title"] = fields["title"] or ""

    def _add() -> tuple[bool, bool, dict | None]:
        with db_conn() as conn, conn.cursor() as cur:
            created = _insert(cur, fields)
            return (created, *_state(cur, body.tmdb_id, body.media_type))

    created, logged, entry = await asyncio.to_thread(_add)
    if created:
        return JSONResponse(status_code=201, content=entry)
    # Lost a race: the title was logged, or added, while TMDB was answering.
    if logged or entry is None:
        raise HTTPException(status_code=409, detail="This title is already in the library")
    return entry


@router.patch("/{entry_id}")
async def update_watchlist_note(
    entry_id: int,
    body: WatchlistNoteUpdate,
    _admin: str = Depends(verify_admin),
):
    """Admin-only: set the note; an empty one clears it."""

    def _update() -> dict | None:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE watchlist SET note = %s WHERE id = %s", (body.note or None, entry_id))
            return _entry_by_id(cur, entry_id)

    entry = await asyncio.to_thread(_update)
    if entry is None:
        raise HTTPException(status_code=404, detail="Watchlist entry not found")
    return entry


@router.delete("/{entry_id}", status_code=204)
async def remove_from_watchlist(entry_id: int, _admin: str = Depends(verify_admin)):
    """Admin-only: take a title off the watchlist.

    Removing one that a suggestion brought in is turning that suggestion down
    after all, so the suggestion is marked dismissed.
    """

    def _delete() -> bool:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM watchlist WHERE id = %s RETURNING suggestion_id", (entry_id,))
            row = cur.fetchone()
            if row is None:
                return False
            if row[0] is not None:
                cur.execute("UPDATE suggestions SET status = 'dismissed' WHERE id = %s", (row[0],))
            return True

    if not await asyncio.to_thread(_delete):
        raise HTTPException(status_code=404, detail="Watchlist entry not found")


# ---------------------------------------------------------------------------
# Used by the suggestions and library routers
# ---------------------------------------------------------------------------

def _adoption_target(suggestion_id: int) -> dict | None:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT tmdb_id, COALESCE(media_type, 'movie'), title, poster_path "
            "FROM suggestions WHERE id = %s",
            (suggestion_id,),
        )
        row = cur.fetchone()
        if row is None or row[0] is None:
            return None
        tmdb_id, media_type, title, poster_path = row
        logged, entry = _state(cur, tmdb_id, media_type)
        if logged or entry is not None:
            return None
    return {"tmdb_id": tmdb_id, "media_type": media_type, "title": title, "poster_path": poster_path}


async def adoption_fields(suggestion_id: int) -> dict | None:
    """What adopting this suggestion would add to the watchlist, or None when
    it adds nothing: no TMDB id, the title is logged, or it is already waiting.

    Pass the result to ``add_for_suggestion`` in the transaction that marks
    the suggestion adopted. The catalogue lookup is best effort: adopting
    matters more than the details, so a failure leaves them empty and the
    title and poster come from the suggestion itself.
    """
    target = await asyncio.to_thread(_adoption_target, suggestion_id)
    if target is None:
        return None
    try:
        movie_data = await asyncio.wait_for(
            tmdb_service.get_media_details(target["tmdb_id"], target["media_type"]),
            timeout=ADOPT_LOOKUP_TIMEOUT,
        )
    except Exception:  # noqa: BLE001 - best effort by design
        movie_data = {}
    fields = catalogue_fields(movie_data)
    return {
        **fields,
        "tmdb_id": target["tmdb_id"],
        "media_type": target["media_type"],
        "title": fields["title"] or target["title"],
        "poster_path": fields["poster_path"] or target["poster_path"],
        "note": None,
        "suggestion_id": suggestion_id,
    }


def add_for_suggestion(cur, fields: dict[str, Any]) -> None:
    """Add the entry prepared by ``adoption_fields``, linked to its suggestion.

    A title that was logged or added in the meantime is left as it is.
    """
    _insert(cur, fields)


def release_suggestion(cur, suggestion_id: int) -> None:
    """Call when a suggestion stops being adopted, or just before it is deleted.

    The title it brought in leaves the watchlist with it, unless another
    adopted suggestion names the same title: the entry then passes to the
    earliest of those instead.
    """
    cur.execute("SELECT id, tmdb_id, media_type FROM watchlist WHERE suggestion_id = %s", (suggestion_id,))
    for entry_id, tmdb_id, media_type in cur.fetchall():
        cur.execute(
            "SELECT id FROM suggestions "
            "WHERE tmdb_id = %s AND COALESCE(media_type, 'movie') = %s "
            "AND status = 'adopted' AND id <> %s "
            "ORDER BY created_at, id LIMIT 1",
            (tmdb_id, media_type, suggestion_id),
        )
        heir = cur.fetchone()
        if heir is None:
            cur.execute("DELETE FROM watchlist WHERE id = %s", (entry_id,))
        else:
            cur.execute("UPDATE watchlist SET suggestion_id = %s WHERE id = %s", (heir[0], entry_id))


def remove_title(tmdb_id: int, media_type: str) -> None:
    """A title that has been logged is no longer waiting to be watched.

    The suggestion that brought it in, if any, keeps its status. Called after
    the watch itself is stored, so a failure here is only logged: the watch
    must not be reported as failed, and the list already leaves out any title
    that has a library entry.
    """
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM watchlist WHERE tmdb_id = %s AND media_type = %s",
                (tmdb_id, media_type),
            )
    except Exception:  # noqa: BLE001 - tidying up, never the caller's failure
        logger.warning("Could not clear %s %s from the watchlist", media_type, tmdb_id, exc_info=True)
