"""Visitor "推薦箱" — anyone can recommend a title for Kaiser to watch/review.

Submissions are public-write (no admin auth) but throttled by the shared
per-IP + global rate limiter so the inbox can't be spammed. Each new entry
fires a best-effort Discord ping. Reading and managing the inbox is
admin-only, reusing the same verify_admin dependency as the rest of the API.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi import Query as QueryParam

from database import get_db
from models import SuggestionCreate, SuggestionResponse, SuggestionStatusUpdate
from notify import send_discord_alert
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip
from routers.auth import verify_admin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/suggestions", tags=["suggestions"])

_ALLOWED_STATUS = {"new", "adopted", "dismissed"}

# Columns in the order _row_to_suggestion() expects.
_COLS = "id, tmdb_id, title, media_type, poster_path, note, submitter_name, status, created_at"


def _row_to_suggestion(row) -> dict:
    return {
        "id": row[0],
        "tmdb_id": row[1],
        "title": row[2],
        "media_type": row[3] or "movie",
        "poster_path": row[4],
        "note": row[5],
        "submitter_name": row[6],
        "status": row[7],
        "created_at": row[8],
    }


@router.post("", response_model=SuggestionResponse, status_code=201)
async def create_suggestion(
    body: SuggestionCreate,
    request: Request,
    background_tasks: BackgroundTasks,
):
    """Public: a visitor recommends a title. Throttled to keep spam out."""
    ip = client_ip(request)
    if not check_rate_limit(ip, max_requests=5, window=60) or not check_global_rate_limit(
        max_requests=60, window=60
    ):
        raise HTTPException(status_code=429, detail="太多投稿了，請稍候再試。")

    title = (body.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title is required")
    if len(title) > 300:
        raise HTTPException(status_code=400, detail="Title too long")
    note = (body.note or "").strip()[:1000] or None
    name = (body.submitter_name or "").strip()[:60] or None
    media_type = body.media_type if body.media_type in ("movie", "tv") else "movie"

    def _insert() -> dict:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO suggestions
                        (tmdb_id, title, media_type, poster_path, note, submitter_name, submitter_ip)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING {_COLS}
                    """,
                    (body.tmdb_id, title, media_type, body.poster_path, note, name, ip),
                )
                result = _row_to_suggestion(cur.fetchone())
            next(db_gen, None)
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return result

    suggestion = await asyncio.to_thread(_insert)

    # Best-effort Discord ping so Kaiser sees new suggestions immediately.
    who = name or "匿名訪客"
    desc = f"**{title}** ({media_type})\n推薦人：{who}"
    if note:
        desc += f"\n留言：{note}"
    background_tasks.add_task(send_discord_alert, title="🎬 新的電影推薦投稿", description=desc)

    return suggestion


@router.get("", response_model=list[SuggestionResponse])
async def list_suggestions(
    _admin: str = Depends(verify_admin),
    status: str | None = QueryParam(None, description="Filter by status"),
):
    """Admin-only: the recommendation inbox, newest first."""
    if status is not None and status not in _ALLOWED_STATUS:
        raise HTTPException(status_code=400, detail="Invalid status filter")

    def _query() -> list[dict]:
        db_gen = get_db()
        conn = next(db_gen)
        try:
            with conn.cursor() as cur:
                if status:
                    cur.execute(
                        f"SELECT {_COLS} FROM suggestions WHERE status = %s ORDER BY created_at DESC",
                        (status,),
                    )
                else:
                    cur.execute(f"SELECT {_COLS} FROM suggestions ORDER BY created_at DESC")
                rows = [_row_to_suggestion(r) for r in cur.fetchall()]
            next(db_gen, None)
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return rows

    return await asyncio.to_thread(_query)


@router.patch("/{suggestion_id}", response_model=SuggestionResponse)
async def update_suggestion_status(
    suggestion_id: int,
    body: SuggestionStatusUpdate,
    _admin: str = Depends(verify_admin),
):
    """Admin-only: mark a suggestion adopted / dismissed / new."""
    if body.status not in _ALLOWED_STATUS:
        raise HTTPException(status_code=400, detail="Invalid status")

    def _update() -> dict | None:
        db_gen = get_db()
        conn = next(db_gen)
        result: dict | None = None
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE suggestions SET status = %s WHERE id = %s RETURNING {_COLS}",
                    (body.status, suggestion_id),
                )
                row = cur.fetchone()
                result = _row_to_suggestion(row) if row else None
            next(db_gen, None)
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return result

    updated = await asyncio.to_thread(_update)
    if updated is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    return updated


@router.delete("/{suggestion_id}", status_code=204)
async def delete_suggestion(suggestion_id: int, _admin: str = Depends(verify_admin)):
    """Admin-only: remove a suggestion from the inbox."""

    def _delete() -> int:
        db_gen = get_db()
        conn = next(db_gen)
        deleted = 0
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM suggestions WHERE id = %s", (suggestion_id,))
                deleted = cur.rowcount
            next(db_gen, None)
        except StopIteration:
            pass
        except Exception:
            try:
                next(db_gen, None)
            except Exception:
                pass
            raise
        return deleted

    if await asyncio.to_thread(_delete) == 0:
        raise HTTPException(status_code=404, detail="Suggestion not found")
