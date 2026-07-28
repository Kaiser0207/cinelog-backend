import asyncio

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from database import db_conn
from services import gemini as gemini_service
from models import AIScores
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip
from routers.auth import is_admin_authorization, verify_admin

router = APIRouter(prefix="/api/ai", tags=["ai"])


class PredictRequest(BaseModel):
    review_text: str = Field(min_length=20, max_length=10000)


@router.post("/predict", response_model=AIScores)
async def predict_scores(body: PredictRequest, _admin: str = Depends(verify_admin)):
    """Send review text to Gemini and return predicted scores."""
    scores = await gemini_service.predict_scores(body.review_text)
    return scores


class TLDRRequest(BaseModel):
    review_id: int | None = Field(None, gt=0)
    # Legacy fields remain accepted for authenticated admin/editor callers only.
    review_text: str | None = Field(None, max_length=10000)
    movie_title: str = Field("", max_length=300)


def _load_tldr_source(review_id: int) -> tuple[str, str, str | None] | None:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT r.review_text, m.title, r.tldr_summary
            FROM reviews r
            JOIN movies m ON m.id = r.movie_id
            WHERE r.id = %s AND r.is_deleted = FALSE
            """,
            (review_id,),
        )
        return cur.fetchone()


def _cache_tldr(review_id: int, summary: str) -> None:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE reviews
            SET tldr_summary = %s, tldr_generated_at = NOW()
            WHERE id = %s AND is_deleted = FALSE
            """,
            (summary, review_id),
        )

@router.post("/tldr")
async def tldr_summary(
    body: TLDRRequest,
    request: Request,
    authorization: str | None = Header(None),
):
    """Generate/cache a TL;DR for an existing public review.

    Public callers must supply ``review_id``. The legacy arbitrary-text payload
    is accepted only with a valid admin Bearer token, so this cannot be used as
    a free generic Gemini proxy.
    """
    scope = "tldr"
    allowed = check_rate_limit(
        client_ip(request), scope=scope, max_requests=8, window=300
    ) and check_global_rate_limit(scope=scope, max_requests=40, window=300)
    if not allowed:
        raise HTTPException(status_code=429, detail="AI summary limit reached; try again later")

    review_text: str | None
    movie_title: str
    if body.review_id is not None:
        row = await asyncio.to_thread(_load_tldr_source, body.review_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Review not found")
        review_text, movie_title, cached = row
        if cached:
            return {"tldr": cached, "cached": True, "review_id": body.review_id}
    elif is_admin_authorization(authorization):
        review_text, movie_title = body.review_text, body.movie_title
    else:
        raise HTTPException(status_code=400, detail="review_id is required")

    if not review_text or len(review_text.strip()) < 50:
        raise HTTPException(status_code=400, detail="Review text too short to summarize")
    summary = await gemini_service.generate_tldr(review_text, movie_title)
    if body.review_id is not None:
        await asyncio.to_thread(_cache_tldr, body.review_id, summary)
    return {"tldr": summary, "cached": False, "review_id": body.review_id}
