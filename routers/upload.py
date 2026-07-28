"""Validated admin image uploads with durable Supabase Storage support."""
from __future__ import annotations

import asyncio
import io
import os
import re
import tempfile
import warnings
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from PIL import Image, ImageOps, UnidentifiedImageError

from routers.auth import verify_admin
from runtime import is_production_environment

router = APIRouter(prefix="/api/upload", tags=["upload"])

BACKEND_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(BACKEND_DIR / "uploads"))).resolve()
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(8 * 1024 * 1024)))
MAX_IMAGE_PIXELS = int(os.getenv("MAX_IMAGE_PIXELS", "40000000"))
MAX_IMAGE_DIMENSION = int(os.getenv("MAX_IMAGE_DIMENSION", "12000"))
_CHUNK_SIZE = 1024 * 1024
_SAFE_LOCAL_NAME = re.compile(r"^[0-9a-f]{32}\.webp$")
_ACCEPTED_FORMATS = {"JPEG", "PNG", "WEBP"}


async def _read_limited(file: UploadFile) -> bytes:
    data = bytearray()
    while True:
        chunk = await file.read(_CHUNK_SIZE)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Image is too large")
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload")
    return bytes(data)


def _validate_and_encode(data: bytes) -> bytes:
    """Decode the image and re-encode it, stripping metadata and active payloads."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as probe:
                if probe.format not in _ACCEPTED_FORMATS:
                    raise ValueError("unsupported format")
                width, height = probe.size
                if (
                    width < 1
                    or height < 1
                    or width > MAX_IMAGE_DIMENSION
                    or height > MAX_IMAGE_DIMENSION
                    or width * height > MAX_IMAGE_PIXELS
                ):
                    raise ValueError("image dimensions are too large")
                probe.verify()

            with Image.open(io.BytesIO(data)) as source:
                source.seek(0)
                source.load()
                image = ImageOps.exif_transpose(source)
                if image.mode not in ("RGB", "RGBA"):
                    image = image.convert("RGBA" if "transparency" in image.info else "RGB")
                encoded = io.BytesIO()
                image.save(encoded, format="WEBP", quality=88, method=4)
                return encoded.getvalue()
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise HTTPException(status_code=400, detail="Invalid or unsupported image") from exc


def _supabase_config() -> tuple[str, str, str] | None:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    bucket = os.getenv("SUPABASE_STORAGE_BUCKET", "").strip()
    values = (url, key, bucket)
    if all(values):
        return values
    if any(values):
        raise HTTPException(status_code=503, detail="Object storage is incompletely configured")
    return None


async def _store_supabase(filename: str, content: bytes, config: tuple[str, str, str]) -> str:
    base_url, service_key, bucket = config
    object_path = f"review-images/{filename}"
    endpoint = (
        f"{base_url}/storage/v1/object/"
        f"{quote(bucket, safe='')}/{quote(object_path, safe='/')}"
    )
    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": "image/webp",
        "x-upsert": "false",
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(endpoint, headers=headers, content=content)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Image storage is temporarily unavailable") from exc

    public_base = os.getenv("SUPABASE_STORAGE_PUBLIC_URL", "").strip().rstrip("/")
    if public_base:
        return f"{public_base}/{quote(object_path, safe='/')}"
    return (
        f"{base_url}/storage/v1/object/public/"
        f"{quote(bucket, safe='')}/{quote(object_path, safe='/')}"
    )


def _store_local(filename: str, content: bytes) -> str:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    destination = UPLOAD_DIR / filename
    with tempfile.NamedTemporaryFile(dir=UPLOAD_DIR, delete=False) as temp:
        temp.write(content)
        temp_path = Path(temp.name)
    os.replace(temp_path, destination)
    return f"/uploads/{filename}"


def get_local_upload_path(filename: str) -> Path | None:
    """Resolve a local development upload without allowing path traversal."""
    if not _SAFE_LOCAL_NAME.fullmatch(filename):
        return None
    candidate = (UPLOAD_DIR / filename).resolve()
    if candidate.parent != UPLOAD_DIR or not candidate.is_file():
        return None
    return candidate


@router.post("")
async def upload_image(
    file: UploadFile = File(...),
    _admin: str = Depends(verify_admin),
):
    if file.content_type and not file.content_type.lower().startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image")

    raw = await _read_limited(file)
    encoded = await asyncio.to_thread(_validate_and_encode, raw)
    filename = f"{uuid4().hex}.webp"
    storage = _supabase_config()
    if storage:
        url = await _store_supabase(filename, encoded, storage)
        backend = "supabase"
    else:
        environment = os.getenv("ENV", "development").lower()
        if is_production_environment() or environment not in {"development", "dev", "test"}:
            raise HTTPException(status_code=503, detail="Durable image storage is not configured")
        url = await asyncio.to_thread(_store_local, filename, encoded)
        backend = "local"

    return JSONResponse(content={"url": url, "storage": backend})
