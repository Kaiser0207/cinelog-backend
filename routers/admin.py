"""Admin-only maintenance endpoints.

``GET /api/admin/export`` downloads every content table as one JSON file so the
site owner can keep an offline backup. ``scripts/restore_export.py`` loads that
file back into an empty database.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from database import db_conn
from routers.auth import verify_admin
from services.backup import export_database

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/export")
async def export_all_data(request: Request, _admin: str = Depends(verify_admin)):
    """Admin-only: download a full backup of the site's content tables."""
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
