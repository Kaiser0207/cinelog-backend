"""Admin-only maintenance endpoints.

``GET /api/admin/export`` downloads every content table as one JSON file so the
site owner can keep an offline backup. ``scripts/restore_export.py`` loads that
file back into an empty database. ``GET /api/admin/export/scheduled`` hands the
same file to a daily backup job that holds a key of its own (``BACKUP_TOKEN``).

The backfill endpoints fill columns added after a film was saved. Nothing runs
on its own: the owner reads the status, previews the changes with a dry run,
and only then applies them. A backfill only ever writes a column that is still
empty, so it can be repeated and can never replace an existing value.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import Query as QueryParam
from fastapi.responses import Response
from psycopg2.extras import Json

from database import db_conn
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip
from routers.auth import verify_admin
from routers.music import search_terms
from services import itunes, library_cache
from services import tmdb as tmdb_service
from services.backup import export_database
from services.poster_store import preview_poster_colors

router = APIRouter(prefix="/api/admin", tags=["admin"])


# A key shorter than this is treated as not set: it would be guessable.
_BACKUP_TOKEN_MIN = 32


@router.get("/export")
async def export_all_data(request: Request, _admin: str = Depends(verify_admin)):
    """Admin-only: download a full backup of the site's content tables."""
    return await _export_response(request)


@router.get("/export/scheduled")
async def export_for_schedule(request: Request):
    """The same backup, for a scheduled job that is not the owner signing in.

    The job sends ``X-Backup-Token``; it must equal the ``BACKUP_TOKEN``
    environment variable. That key opens this one address and nothing else: it
    cannot write, and it is not an admin session. While the variable is unset
    (or too short to be a secret) the address answers 404, so a deployment that
    never asked for scheduled backups has nothing to guess at.
    """
    expected = os.environ.get("BACKUP_TOKEN", "")
    if len(expected) < _BACKUP_TOKEN_MIN:
        raise HTTPException(status_code=404, detail="Not found")
    if not check_rate_limit(
        client_ip(request), scope="scheduled_backup", max_requests=6, window=3600
    ) or not check_global_rate_limit(scope="scheduled_backup", max_requests=12, window=3600):
        raise HTTPException(status_code=429, detail="Too many backup requests; try again later")
    given = request.headers.get("x-backup-token", "")
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=403, detail="Not authorized")
    return await _export_response(request)


async def _export_response(request: Request) -> Response:
    exported_at = datetime.now(timezone.utc)
    app_version = request.app.version

    def _export() -> dict:
        with db_conn() as conn:
            return export_database(conn, app_version=app_version, exported_at=exported_at)

    payload = await asyncio.to_thread(_export)
    filename = f"cinerooms-backup-{exported_at:%Y%m%d-%H%M}.json"
    return Response(
        content=json.dumps(payload, ensure_ascii=False, allow_nan=False),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Backfill
# ---------------------------------------------------------------------------

BACKFILL_FIELDS = ("titles", "backdrops", "colors", "previews")
TITLE_COLUMNS = ("title_zh", "title_en", "original_title")
_PREVIEW_SEED_FILE = Path(__file__).resolve().parent.parent / "data" / "preview_seed.json"
_EMPTY_BACKDROPS_SQL = "(m.backdrops IS NULL OR m.backdrops = '[]'::jsonb)"


@lru_cache(maxsize=1)
def _preview_seed() -> dict[str, dict]:
    """Hand-checked previews keyed by Spotify track id."""
    try:
        entries = json.loads(_PREVIEW_SEED_FILE.read_text(encoding="utf-8"))["entries"]
    except (OSError, ValueError, KeyError):
        return {}
    return {entry["spotify_track_id"]: entry["preview"] for entry in entries if entry.get("spotify_track_id")}


# How many songs one run looks up in the music catalogue: it answers about twenty
# requests a minute, and each song takes one per storefront.
PREVIEW_LOOKUPS_PER_RUN = 10
_CLIP_MATCH_TTL = 30 * 60
# {spotify_track_id: (when, preview or None)}: what a dry run found, so the write
# that follows stores exactly what was shown and asks the catalogue nothing more.
_clip_matches: dict[str, tuple[float, dict | None]] = {}


async def _matched_clip(row: dict) -> tuple[dict | None, bool]:
    """The clip that is safely this row's song, and whether the catalogue was asked just now."""
    now = time.monotonic()
    for key in [key for key, (when, _) in _clip_matches.items() if now - when > _CLIP_MATCH_TTL]:
        del _clip_matches[key]
    known = _clip_matches.get(row["spotify_track_id"])
    if known is not None:
        return known[1], False
    name, artist = search_terms(row["track_name"], row["track_artist"] or "")
    candidates = await itunes.search_previews(name, artist)
    match = itunes.confident_match(candidates, row["track_name"], (row["title"], row["title_en"], row["original_title"]))
    preview = itunes.as_preview(match) if match else None
    _clip_matches[row["spotify_track_id"]] = (now, preview)
    return preview, True


@router.get("/backfill/status")
async def backfill_status(_admin: str = Depends(verify_admin)):
    """Admin-only: how many visible films still lack each backfilled column."""

    def _query() -> tuple:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE m.title_zh IS NULL),
                       COUNT(*) FILTER (WHERE m.title_en IS NULL),
                       COUNT(*) FILTER (WHERE m.original_title IS NULL),
                       COUNT(*) FILTER (WHERE {_EMPTY_BACKDROPS_SQL}),
                       COUNT(*) FILTER (WHERE m.poster_colors IS NULL),
                       COUNT(*) FILTER (WHERE r.preview IS NULL)
                FROM reviews r JOIN movies m ON m.id = r.movie_id
                WHERE r.is_deleted = FALSE
                """
            )
            return cur.fetchone()

    total, title_zh, title_en, original_title, backdrops, colors, preview = await asyncio.to_thread(_query)
    return {
        "total": total,
        "missing": {
            "title_zh": title_zh,
            "title_en": title_en,
            "original_title": original_title,
            "backdrops": backdrops,
            "poster_colors": colors,
            "preview": preview,
        },
    }


def _backfill_rows() -> list[dict]:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT r.id, r.spotify_track_id, r.preview,
                   m.id, m.tmdb_id, m.media_type, m.title, m.poster_path,
                   m.title_zh, m.title_en, m.original_title, m.backdrops,
                   m.poster_colors, m.color_palette,
                   r.spotify_track_name, r.spotify_artist_name
            FROM reviews r JOIN movies m ON m.id = r.movie_id
            WHERE r.is_deleted = FALSE
            ORDER BY r.id DESC
            """
        )
        keys = (
            "review_id", "spotify_track_id", "preview",
            "movie_id", "tmdb_id", "media_type", "title", "poster_path",
            "title_zh", "title_en", "original_title", "backdrops",
            "poster_colors", "color_palette",
            "track_name", "track_artist",
        )
        return [dict(zip(keys, row)) for row in cur.fetchall()]


def _apply_backfill(writes: list[tuple[str, tuple]]) -> None:
    with db_conn() as conn, conn.cursor() as cur:
        for statement, params in writes:
            cur.execute(statement, params)


@router.post("/backfill")
async def backfill(
    dry_run: int = QueryParam(1, ge=0, le=1, description="1 only reports what would change"),
    fields: str = QueryParam(",".join(BACKFILL_FIELDS)),
    _admin: str = Depends(verify_admin),
):
    """Admin-only: fill empty title, backdrop, colour and preview columns.

    Every write is an ``UPDATE ... WHERE <column> IS NULL`` (or an empty
    backdrop list) on that one column, never the film upsert, so stored
    titles, posters and anything already filled stay exactly as they are.
    """
    wanted = [name.strip() for name in fields.split(",") if name.strip()]
    unknown = sorted(set(wanted) - set(BACKFILL_FIELDS))
    if unknown or not wanted:
        raise HTTPException(status_code=422, detail=f"fields must be chosen from {', '.join(BACKFILL_FIELDS)}")

    rows = await asyncio.to_thread(_backfill_rows)
    changes: list[dict] = []
    errors: list[dict] = []
    writes: list[tuple[str, tuple]] = []

    def change(row: dict, field: str, value) -> None:
        changes.append({"review_id": row["review_id"], "title": row["title"], "field": field, "value": value})

    # One entry per film: several reviews may share a film row.
    films = list({row["movie_id"]: row for row in reversed(rows)}.values())[::-1]

    needs_tmdb = [name for name in ("titles", "backdrops") if name in wanted]
    if needs_tmdb and not tmdb_service.TMDB_API_KEY:
        for name in needs_tmdb:
            errors.append({"review_id": None, "field": name, "error": "TMDB_API_KEY is not configured"})
        needs_tmdb = []
    if needs_tmdb:
        for row in films:
            missing_titles = "titles" in needs_tmdb and any(row[column] is None for column in TITLE_COLUMNS)
            missing_backdrops = "backdrops" in needs_tmdb and not row["backdrops"]
            if not (missing_titles or missing_backdrops):
                continue
            try:
                details = await tmdb_service.get_media_details(row["tmdb_id"], row["media_type"] or "movie")
            except Exception as exc:
                for name, missing in (("titles", missing_titles), ("backdrops", missing_backdrops)):
                    if missing:
                        errors.append({"review_id": row["review_id"], "field": name, "error": f"TMDB request failed ({type(exc).__name__})"})
                continue
            if missing_titles:
                for column in TITLE_COLUMNS:
                    if row[column] is None and details.get(column):
                        change(row, column, details[column])
                        writes.append((
                            f"UPDATE movies SET {column} = %s WHERE id = %s AND {column} IS NULL",
                            (details[column], row["movie_id"]),
                        ))
            if missing_backdrops and details.get("backdrops"):
                backdrops = details["backdrops"][:10]
                change(row, "backdrops", backdrops)
                writes.append((
                    "UPDATE movies m SET backdrops = %s WHERE m.id = %s AND " + _EMPTY_BACKDROPS_SQL,
                    (Json(backdrops), row["movie_id"]),
                ))
            await asyncio.sleep(0.2)

    if "colors" in wanted:
        for row in films:
            if row["poster_colors"]:
                continue
            value, _ = await asyncio.to_thread(
                preview_poster_colors, row["tmdb_id"], row["poster_path"], row["color_palette"]
            )
            if value is None:
                errors.append({"review_id": row["review_id"], "field": "colors", "error": "could not read the poster"})
                continue
            change(row, "poster_colors", value)
            writes.append((
                "UPDATE movies SET poster_colors = %s WHERE id = %s AND poster_colors IS NULL",
                (Json(value), row["movie_id"]),
            ))

    if "previews" in wanted:
        seed = _preview_seed()
        looked_up = 0
        search_down = False
        for row in rows:
            if row["preview"] is not None or not row["spotify_track_id"]:
                continue
            preview = seed.get(row["spotify_track_id"])
            if not preview and row["track_name"] and not search_down:
                # A song chosen without its clip: take the clip only when one is safely that song.
                if row["spotify_track_id"] not in _clip_matches and looked_up >= PREVIEW_LOOKUPS_PER_RUN:
                    errors.append({"review_id": row["review_id"], "title": row["title"], "field": "previews", "error": "clip lookup postponed to the next run"})
                    continue
                try:
                    preview, fresh = await _matched_clip(row)
                except RuntimeError:
                    search_down = True
                    errors.append({"review_id": None, "field": "previews", "error": "preview search is unavailable"})
                    continue
                if fresh:
                    looked_up += 1
                    await asyncio.sleep(0.3)
                if not preview:
                    errors.append({"review_id": row["review_id"], "title": row["title"], "field": "previews", "error": "no clip is safely this song"})
            if preview:
                change(row, "preview", preview)
                writes.append((
                    "UPDATE reviews SET preview = %s WHERE id = %s AND preview IS NULL",
                    (Json(preview), row["review_id"]),
                ))

    if not dry_run and writes:
        await asyncio.to_thread(_apply_backfill, writes)
        library_cache.invalidate()
    return {"dry_run": bool(dry_run), "changes": changes, "errors": errors}
