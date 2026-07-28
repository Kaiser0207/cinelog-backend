import asyncio
import io
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image

from routers import upload


def _png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (12, 8), (200, 20, 30)).save(output, format="PNG")
    return output.getvalue()


def test_image_is_decoded_and_reencoded_as_webp():
    encoded = upload._validate_and_encode(_png_bytes())
    with Image.open(io.BytesIO(encoded)) as image:
        assert image.format == "WEBP"
        assert image.size == (12, 8)


def test_invalid_image_is_rejected():
    with pytest.raises(HTTPException) as exc:
        upload._validate_and_encode(b"not-an-image")
    assert exc.value.status_code == 400


def test_decompression_bomb_warning_is_returned_as_400(monkeypatch):
    def raise_warning(*args, **kwargs):
        raise Image.DecompressionBombWarning("suspicious image")

    monkeypatch.setattr(upload.Image, "open", raise_warning)
    with pytest.raises(HTTPException) as exc:
        upload._validate_and_encode(_png_bytes())
    assert exc.value.status_code == 400


def test_production_requires_durable_storage(monkeypatch):
    for name in (
        "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_STORAGE_BUCKET"
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENV", "production")
    assert upload._supabase_config() is None


def test_render_runtime_never_falls_back_to_local_storage(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("RENDER", "true")
    for name in (
        "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_STORAGE_BUCKET"
    ):
        monkeypatch.delenv(name, raising=False)

    async def fake_read(_file):
        return _png_bytes()

    monkeypatch.setattr(upload, "_read_limited", fake_read)
    monkeypatch.setattr(
        upload,
        "_store_local",
        lambda *args: pytest.fail("Render must never use ephemeral local storage"),
    )

    file = SimpleNamespace(content_type="image/png")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(upload.upload_image(file, "admin"))
    assert exc.value.status_code == 503
