import io

import httpx
import pytest
from PIL import Image, ImageDraw

from services import color_analytics


def _striped_image_bytes() -> bytes:
    image = Image.new("RGB", (200, 300), "#D02030")
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 0, 199, 299), fill="#20B050")
    draw.rectangle((150, 0, 199, 299), fill="#2040D0")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_palette_from_bytes_is_deterministic_for_flat_colors():
    image_bytes = _striped_image_bytes()
    first = color_analytics._extract_palette_from_bytes(image_bytes)
    second = color_analytics._extract_palette_from_bytes(image_bytes)

    assert first == second
    assert 1 <= len(first) <= color_analytics.N_COLORS
    assert {"#D02030", "#20B050", "#2040D0"}.issubset(set(first))


def test_invalid_image_is_best_effort_none(monkeypatch):
    monkeypatch.setattr(
        color_analytics,
        "_download_image_bytes",
        lambda *args, **kwargs: b"not an image",
    )
    assert color_analytics.extract_palette_from_url("https://images.example/bad") is None


def test_source_dimensions_over_40m_pixels_are_rejected_before_decode(monkeypatch):
    class OversizedProbe:
        size = (8000, 5001)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def verify(self):
            raise AssertionError("oversized image must be rejected before verify/decode")

    monkeypatch.setattr(color_analytics.Image, "open", lambda *args, **kwargs: OversizedProbe())
    with pytest.raises(ValueError, match="dimensions"):
        color_analytics._extract_palette_from_bytes(b"header only")


def test_download_rejects_declared_oversize_response():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"content-length": "11"},
            content=b"small",
            request=request,
        )
    )
    with httpx.Client(transport=transport) as client:
        with pytest.raises(ValueError, match="too large"):
            color_analytics._download_image_bytes(
                "https://images.example/poster", max_bytes=10, client=client
            )


def test_download_rejects_stream_that_exceeds_limit_without_header():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"123456789", request=request)
    )
    with httpx.Client(transport=transport) as client:
        with pytest.raises(ValueError, match="too large"):
            color_analytics._download_image_bytes(
                "https://images.example/poster", max_bytes=8, client=client
            )


def test_http_error_is_best_effort_none_without_logging_body(caplog):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(503, content=b"provider details", request=request)
    )
    with httpx.Client(transport=transport) as client:
        assert (
            color_analytics.extract_palette_from_url(
                "https://images.example/poster", client=client
            )
            is None
        )
    assert "provider details" not in caplog.text


def test_malformed_url_is_best_effort_none():
    assert color_analytics.extract_palette_from_url("https://[") is None
