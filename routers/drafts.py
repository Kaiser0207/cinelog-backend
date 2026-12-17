"""Server-side autosave for the review editor, so a draft survives a closed tab
and can be picked up on another device. Admin-only throughout."""
from __future__ import annotations

import asyncio
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from psycopg2.extras import Json

from database import db_conn
from models import DraftBody
from routers.auth import verify_admin

router = APIRouter(prefix="/api/drafts", tags=["drafts"], dependencies=[Depends(verify_admin)])

MAX_DRAFT_BYTES = 300 * 1024
# review:<review id> for an existing review, new:<tmdb id> for one not saved yet.
_KEY_RE = re.compile(r"^(?:review|new):[1-9]\d{0,17}$")


def _checked(key: str) -> str:
    if not _KEY_RE.match(key):
        raise HTTPException(status_code=422, detail="Draft key must be review:<id> or new:<tmdb_id>")
    return key


@router.get("")
async def list_drafts():
    def _query() -> list[dict]:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT key, updated_at FROM review_drafts ORDER BY updated_at DESC, key")
            return [{"key": row[0], "updated_at": row[1]} for row in cur.fetchall()]

    return await asyncio.to_thread(_query)


@router.get("/{key}")
async def get_draft(key: str):
    _checked(key)

    def _query():
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT key, payload, updated_at FROM review_drafts WHERE key = %s", (key,))
            return cur.fetchone()

    row = await asyncio.to_thread(_query)
    if row is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return {"key": row[0], "payload": row[1], "updated_at": row[2]}


@router.put("/{key}")
async def save_draft(key: str, body: DraftBody):
    _checked(key)
    if len(json.dumps(body.payload, ensure_ascii=False).encode("utf-8")) > MAX_DRAFT_BYTES:
        raise HTTPException(status_code=413, detail="Draft is larger than 300 KB")

    def _save():
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO review_drafts (key, payload) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET payload = EXCLUDED.payload, updated_at = NOW() "
                "RETURNING key, updated_at",
                (key, Json(body.payload)),
            )
            return cur.fetchone()

    row = await asyncio.to_thread(_save)
    return {"key": row[0], "updated_at": row[1]}


@router.delete("/{key}", status_code=204)
async def delete_draft(key: str):
    _checked(key)

    def _delete() -> None:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM review_drafts WHERE key = %s", (key,))

    await asyncio.to_thread(_delete)
    return Response(status_code=204)
