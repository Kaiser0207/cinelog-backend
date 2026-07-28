"""Emoji reactions on reviews — anonymous, public-write.

Each visitor gets a random `client_id` stored in their browser's
localStorage. The UNIQUE(review_id, client_id) constraint enforces "one
reaction per person per review": posting a different emoji switches it,
posting the same emoji again removes it (toggle off). Counts are public.

Nothing here calls Gemini or needs admin auth; the per-IP rate limiter is
reused purely as a light anti-spam guard.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from database import db_conn
from models import ReactionCreate, ReactionSummary
from notify import send_discord_alert
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip

logger = logging.getLogger(__name__)

# Shares the /api/reviews prefix; paths are distinct from the reviews router.
router = APIRouter(prefix="/api/reviews", tags=["reactions"])

# Fixed palette — only these emoji are accepted, so the table can't be used
# as free-form text storage. Exposed via /reactions/palette so the frontend
# reads its set from here (the single source of truth) and the two can't drift.
ALLOWED_EMOJI = ["😍", "😂", "🥵", "😑", "😭", "💩"]
_ALLOWED = set(ALLOWED_EMOJI)


def _summarize(cur, review_id: int, client_id: str | None) -> dict:
    """Build the public counts + this visitor's current pick."""
    cur.execute(
        "SELECT emoji, COUNT(*) FROM review_reactions WHERE review_id = %s GROUP BY emoji",
        (review_id,),
    )
    counts = {emoji: int(n) for emoji, n in cur.fetchall()}
    your = None
    if client_id:
        cur.execute(
            "SELECT emoji FROM review_reactions WHERE review_id = %s AND client_id = %s",
            (review_id, client_id),
        )
        row = cur.fetchone()
        your = row[0] if row else None
    return {"counts": counts, "total": sum(counts.values()), "your_reaction": your}


@router.get("/reactions/palette")
async def reaction_palette() -> dict:
    """Public: the accepted emoji set. Single source of truth for the frontend
    so its palette can never drift out of sync with what the API will accept."""
    return {"emoji": ALLOWED_EMOJI}


@router.get("/{review_id}/reactions", response_model=ReactionSummary)
async def get_reactions(review_id: int, request: Request, client_id: str | None = None):
    """Public: reaction counts for a review (+ this visitor's pick, if any)."""
    if not check_rate_limit(
        client_ip(request), scope="reaction_read", max_requests=120, window=60
    ) or not check_global_rate_limit(
        scope="reaction_read", max_requests=3000, window=60
    ):
        raise HTTPException(status_code=429, detail="Too many requests")
    safe_client_id = (client_id or "").strip()[:64] or None

    def _query() -> dict:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM reviews WHERE id = %s AND is_deleted = FALSE",
                (review_id,),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="Review not found")
            return _summarize(cur, review_id, safe_client_id)

    return await asyncio.to_thread(_query)


@router.post("/{review_id}/reactions", response_model=ReactionSummary)
async def set_reaction(
    review_id: int, body: ReactionCreate, request: Request, background_tasks: BackgroundTasks
):
    """Public: set / switch / toggle-off this visitor's reaction on a review."""
    if not check_rate_limit(
        client_ip(request), scope="reaction_write", max_requests=30, window=60
    ) or not check_global_rate_limit(
        scope="reaction_write", max_requests=600, window=60
    ):
        raise HTTPException(status_code=429, detail="太快了，請稍候再試。")

    if body.emoji not in _ALLOWED:
        raise HTTPException(status_code=400, detail="Unsupported emoji")
    client_id = (body.client_id or "").strip()[:64]
    if not client_id:
        raise HTTPException(status_code=400, detail="Missing client_id")

    def _apply() -> dict:
        with db_conn() as conn, conn.cursor() as cur:
            # Resolve the movie title (also guards against a missing review).
            cur.execute(
                "SELECT m.title FROM reviews r JOIN movies m ON m.id = r.movie_id "
                "WHERE r.id = %s AND r.is_deleted = FALSE",
                (review_id,),
            )
            title_row = cur.fetchone()
            if title_row is None:
                raise HTTPException(status_code=404, detail="Review not found")
            movie_title = title_row[0]

            cur.execute(
                "SELECT emoji FROM review_reactions WHERE review_id = %s AND client_id = %s",
                (review_id, client_id),
            )
            existing = cur.fetchone()
            if existing is not None and existing[0] == body.emoji:
                # Same emoji again → toggle off.
                cur.execute(
                    "DELETE FROM review_reactions WHERE review_id = %s AND client_id = %s",
                    (review_id, client_id),
                )
                action = "removed"
            else:
                # Add or switch — done as an atomic upsert so two fast taps from
                # the same client can't both INSERT and trip the unique key (500).
                cur.execute(
                    """
                    INSERT INTO review_reactions (review_id, emoji, client_id)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (review_id, client_id) DO UPDATE SET emoji = EXCLUDED.emoji
                    """,
                    (review_id, body.emoji, client_id),
                )
                action = "added" if existing is None else "switched"
            summary = _summarize(cur, review_id, client_id)
        return {"summary": summary, "action": action, "title": movie_title}

    result = await asyncio.to_thread(_apply)

    # Ping Discord only on a brand-new reaction — not on switch/toggle-off — so
    # fiddling with the picker doesn't spam the channel.
    if result["action"] == "added":
        background_tasks.add_task(
            send_discord_alert,
            title="👍 新的影評表情",
            description=f"有人在《{result['title']}》按了 {body.emoji}",
        )

    return result["summary"]
