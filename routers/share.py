"""What other sites see of a review: the link-preview image, a meta-tag page
for social crawlers, and the RSS feed.

Crawlers do not run the single-page client, so the frontend host forwards
their requests for ``/review/<id>`` to ``/share/review/<id>`` here.
"""
from __future__ import annotations

import asyncio
import html
import os
from collections import OrderedDict
from email.utils import format_datetime
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from database import db_conn
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip
from routers.reviews import has_review_text, resolve_scores
from services import og_image, poster_colors
from services.color_analytics import _download_image_bytes

router = APIRouter(tags=["share"])

SITE_NAME = "CINEROOMS"
SITE_URL = (os.getenv("SITE_URL") or "https://cinerooms.vercel.app").rstrip("/")
FEED_SIZE = 30
EXCERPT_CHARS = 140
_IMAGE_CACHE_MAX = 64
_image_cache: OrderedDict[tuple, bytes] = OrderedDict()

_CARD_SQL = """
SELECT r.id, r.review_text, r.season_reviews, r.created_at, r.updated_at, r.color_override,
       r.emotion, r.pacing, r.acting, r.cinematography, r.soundtrack, r.story, r.overall_score,
       m.media_type, m.title, m.title_zh, m.title_en, m.original_title,
       m.poster_path, m.release_date, m.overview, m.poster_colors,
       (SELECT COUNT(*) FROM reviews o
         WHERE o.is_deleted = FALSE AND (o.created_at, o.id) <= (r.created_at, r.id))
FROM reviews r
JOIN movies m ON m.id = r.movie_id
WHERE r.is_deleted = FALSE
"""
_HAS_TEXT_SQL = """
(btrim(COALESCE(r.review_text, '')) <> '' OR EXISTS (
    SELECT 1 FROM jsonb_array_elements(
        CASE WHEN jsonb_typeof(r.season_reviews) = 'array' THEN r.season_reviews ELSE '[]'::jsonb END
    ) season WHERE btrim(COALESCE(season->>'review_text', '')) <> ''))
"""


def _card(row: tuple) -> dict:
    (
        review_id, review_text, season_reviews, created_at, updated_at, color_override,
        emotion, pacing, acting, cinematography, soundtrack, story, overall_score,
        media_type, title, title_zh, title_en, original_title,
        poster_path, release_date, overview, stored_colors, catalog_number,
    ) = row
    _, _, score = resolve_scores(
        media_type, emotion, pacing, acting, cinematography, soundtrack, story, overall_score
    )
    return {
        "id": review_id,
        "title": title_zh or title or "",
        "latin_title": og_image.latin_text(title_en, title, original_title),
        "year": (release_date or "")[:4] or None,
        "score": score,
        "text": review_text if has_review_text(review_text, season_reviews) else None,
        "overview": overview,
        "poster_path": poster_path,
        "colors": poster_colors.colors_for(stored_colors, color_override),
        "catalog_number": int(catalog_number),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _load_card(review_id: int) -> dict | None:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(_CARD_SQL + " AND r.id = %s", (review_id,))
        row = cur.fetchone()
    return _card(row) if row else None


def _excerpt(text: str | None) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= EXCERPT_CHARS else flat[:EXCERPT_CHARS].rstrip() + "…"


def _review_url(review_id: int) -> str:
    return f"{SITE_URL}/review/{review_id}"


def _own_base_url(request: Request) -> str:
    """This API's public origin, for absolute image URLs in meta tags."""
    configured = os.getenv("PUBLIC_API_URL") or os.getenv("RENDER_EXTERNAL_URL")
    return (configured or str(request.base_url)).rstrip("/")


def _render_image(card: dict) -> bytes:
    poster = None
    if poster_colors.is_poster_path(card["poster_path"]):
        try:
            poster = _download_image_bytes(poster_colors.poster_url(card["poster_path"], "w500"))
        except Exception:
            poster = None  # the card is still worth serving without the poster
    return og_image.render(
        colors=card["colors"],
        title=card["latin_title"],
        catalog_number=card["catalog_number"],
        year=card["year"],
        score=card["score"],
        poster=poster,
    )


@router.get("/og/review/{review_id}.png")
async def review_image(review_id: int, request: Request):
    """Public: the 1200x630 link-preview image of a review."""
    if not check_rate_limit(
        client_ip(request), scope="og_image", max_requests=30, window=60
    ) or not check_global_rate_limit(scope="og_image", max_requests=300, window=60):
        raise HTTPException(status_code=429, detail="Too many image requests; try again shortly")
    card = await asyncio.to_thread(_load_card, review_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Review not found")

    # Everything the picture depends on; an edit or a new colour makes a new key.
    key = (
        card["id"], card["updated_at"], tuple(sorted(card["colors"].items())),
        card["score"], card["latin_title"], card["catalog_number"], card["poster_path"],
    )
    image = _image_cache.get(key)
    if image is None:
        image = await asyncio.to_thread(_render_image, card)
        _image_cache[key] = image
        while len(_image_cache) > _IMAGE_CACHE_MAX:
            _image_cache.popitem(last=False)
    else:
        _image_cache.move_to_end(key)
    return Response(content=image, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@router.get("/share/review/{review_id}", response_class=HTMLResponse)
async def review_share_page(review_id: int, request: Request):
    """Public: a page that is only meta tags, for crawlers that build link
    previews. Served directly with 200; it does not redirect."""
    card = await asyncio.to_thread(_load_card, review_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Review not found")

    title = card["title"] or SITE_NAME
    if card["score"] is not None:
        title = f"{title} · {card['score']:.1f}"
    description = _excerpt(card["text"] or card["overview"]) or SITE_NAME
    url = _review_url(review_id)
    version = int(card["updated_at"].timestamp()) if card["updated_at"] else 0
    image = f"{_own_base_url(request)}/og/review/{review_id}.png?v={version}"
    e = lambda value: html.escape(str(value), quote=True)  # noqa: E731
    page = f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<title>{e(title)} | {SITE_NAME}</title>
<link rel="canonical" href="{e(url)}">
<meta name="description" content="{e(description)}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="{SITE_NAME}">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:url" content="{e(url)}">
<meta property="og:image" content="{e(image)}">
<meta property="og:image:width" content="{og_image.SIZE[0]}">
<meta property="og:image:height" content="{og_image.SIZE[1]}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{e(title)}">
<meta name="twitter:description" content="{e(description)}">
<meta name="twitter:image" content="{e(image)}">
</head>
<body>
<p><a href="{e(url)}">{e(title)}</a></p>
</body>
</html>
"""
    return HTMLResponse(content=page, headers={"Cache-Control": "public, max-age=300"})


def _load_feed() -> list[dict]:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            _CARD_SQL + " AND " + _HAS_TEXT_SQL + " ORDER BY r.created_at DESC, r.id DESC LIMIT %s",
            (FEED_SIZE,),
        )
        return [_card(row) for row in cur.fetchall()]


@router.get("/rss.xml")
async def rss_feed():
    """Public: the newest written reviews as RSS 2.0."""
    cards = await asyncio.to_thread(_load_feed)
    items = []
    for card in cards:
        url = xml_escape(_review_url(card["id"]))
        published = format_datetime(card["created_at"]) if card["created_at"] else ""
        items.append(
            "<item>"
            f"<title>{xml_escape(card['title'])}</title>"
            f"<link>{url}</link>"
            f'<guid isPermaLink="true">{url}</guid>'
            f"<pubDate>{published}</pubDate>"
            f"<description>{xml_escape(_excerpt(card['text']))}</description>"
            "</item>"
        )
    feed = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel>'
        f"<title>{SITE_NAME}</title>"
        f"<link>{xml_escape(SITE_URL)}</link>"
        "<description>Film reviews and a viewing diary</description>"
        "<language>zh-Hant</language>"
        + "".join(items)
        + "</channel></rss>\n"
    )
    return Response(
        content=feed.encode("utf-8"),
        media_type="application/rss+xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=600"},
    )
