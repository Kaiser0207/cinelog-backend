"""Track previews: candidates for the editor, and repair of expired URLs."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import Query as QueryParam
from psycopg2.extras import Json
from pydantic import ValidationError

from database import db_conn
from models import PreviewTrack
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip
from routers.auth import verify_admin
from services import itunes

router = APIRouter(tags=["music"])


@router.get("/api/music/preview-search")
async def preview_search(
    name: str = QueryParam(..., min_length=1, max_length=300),
    artist: str = QueryParam("", max_length=300),
    _admin: str = Depends(verify_admin),
):
    """Admin-only: preview candidates for a track, to audition in the editor."""
    try:
        candidates = await itunes.search_previews(name.strip(), artist.strip())
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="Preview search is unavailable right now") from exc
    return {"candidates": candidates}


def _load_preview(review_id: int):
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT preview FROM reviews WHERE id = %s AND is_deleted = FALSE", (review_id,))
        return cur.fetchone()


def _store_preview(review_id: int, old_url: str, preview: dict) -> None:
    with db_conn() as conn, conn.cursor() as cur:
        # Only replace the exact URL that was checked, in case an edit landed meanwhile.
        cur.execute(
            "UPDATE reviews SET preview = %s "
            "WHERE id = %s AND is_deleted = FALSE AND preview->>'url' = %s",
            (Json(preview), review_id, old_url),
        )


@router.post("/api/reviews/{review_id}/preview/refresh")
async def refresh_preview(review_id: int, request: Request):
    """Public: called by a player whose preview failed to load.

    Preview URLs expire now and then. The stored one is replaced only when it
    is confirmed dead and the track's id still resolves to a preview; in every
    other case the stored value is returned untouched.
    """
    if not check_rate_limit(
        client_ip(request), scope="preview_refresh", max_requests=10, window=60
    ) or not check_global_rate_limit(scope="preview_refresh", max_requests=60, window=60):
        raise HTTPException(status_code=429, detail="Too many refresh requests; try again shortly")

    row = await asyncio.to_thread(_load_preview, review_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Review not found")
    preview = row[0] or None
    unchanged = {"preview": preview, "refreshed": False}
    if not isinstance(preview, dict) or not preview.get("itunes_id"):
        return unchanged
    try:
        # Never request a stored address that is not an Apple media URL.
        current = PreviewTrack(**preview)
    except (ValidationError, TypeError):
        return unchanged
    if not await itunes.preview_is_gone(current.url):
        return unchanged

    fresh = await itunes.lookup_preview(current.itunes_id, current.apple_url)
    if not fresh or fresh["url"] == current.url:
        return unchanged
    await asyncio.to_thread(_store_preview, review_id, current.url, fresh)
    return {"preview": fresh, "refreshed": True}
