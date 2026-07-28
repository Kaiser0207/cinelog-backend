"""Best-effort movie-poster palette extraction using httpx and Pillow."""
from __future__ import annotations

import io
import logging
from urllib.parse import urlsplit

import httpx
from PIL import Image

logger = logging.getLogger(__name__)

# Quality filters (0-255 scale), preserved from the previous KMeans version.
MIN_SATURATION = 50
MIN_VALUE = 20
MAX_VALUE = 235
N_COLORS = 5
IMAGE_RESIZE = (200, 300)
CANDIDATE_COLORS = N_COLORS * 3
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_SOURCE_PIXELS = 40_000_000


def _safe_url_host(image_url: str) -> str:
    try:
        return urlsplit(image_url).hostname or "unknown"
    except ValueError:
        return "unknown"


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def _color_distance(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    return sum((a - b) ** 2 for a, b in zip(rgb1, rgb2)) ** 0.5


def _is_quality_color(rgb: tuple[int, int, int]) -> bool:
    """Filter colors that are too dark, too bright, or nearly grey."""
    value = max(rgb)
    saturation = value - min(rgb) if value > 0 else 0
    return MIN_VALUE < value < MAX_VALUE and saturation >= MIN_SATURATION


def _download_image_bytes(
    image_url: str,
    *,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    client: httpx.Client | None = None,
) -> bytes:
    """Download an image with a hard byte cap; content-type is not trusted."""
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    owns_client = client is None
    http_client = client or httpx.Client(
        timeout=httpx.Timeout(8.0, connect=5.0),
        follow_redirects=True,
    )
    try:
        with http_client.stream("GET", image_url) as response:
            response.raise_for_status()
            content_length = response.headers.get("content-length")
            if content_length is not None:
                try:
                    declared_size = int(content_length)
                except ValueError as exc:
                    raise ValueError("invalid Content-Length") from exc
                if declared_size < 0 or declared_size > max_bytes:
                    raise ValueError("image response is too large")

            content = bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > max_bytes:
                    raise ValueError("image response is too large")
            if not content:
                raise ValueError("empty image response")
            return bytes(content)
    finally:
        if owns_client:
            http_client.close()


def _extract_palette_from_image(image: Image.Image) -> list[str]:
    """Quantize an already-decoded image and rank its colors deterministically."""
    rgb_image = image.convert("RGB")
    rgb_image.thumbnail(IMAGE_RESIZE, Image.Resampling.LANCZOS)
    if rgb_image.width < 1 or rgb_image.height < 1:
        raise ValueError("empty image")

    quantized = rgb_image.quantize(
        colors=CANDIDATE_COLORS,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    color_counts = quantized.getcolors(maxcolors=CANDIDATE_COLORS)
    palette_data = quantized.getpalette()
    if not color_counts or not palette_data:
        raise ValueError("image quantization produced no colors")

    candidates: list[tuple[float, int, tuple[int, int, int]]] = []
    total_pixels = sum(count for count, _ in color_counts)
    for count, palette_index in color_counts:
        offset = palette_index * 3
        rgb = tuple(palette_data[offset : offset + 3])
        if len(rgb) != 3:
            continue
        value = max(rgb)
        saturation = value - min(rgb) if value > 0 else 0
        size_norm = count / total_pixels
        sat_norm = saturation / 255.0
        value_norm = value / 255.0
        brightness_factor = 1.0 - abs(value_norm - 0.5)
        score = size_norm + 2.0 * sat_norm * brightness_factor
        candidates.append((score, count, rgb))

    # Explicit tie-breakers keep output stable across runs and Pillow builds.
    candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))

    selected: list[str] = []
    selected_rgbs: list[tuple[int, int, int]] = []
    for _, _, rgb in candidates:
        if _is_quality_color(rgb) and all(
            _color_distance(rgb, existing) > 60 for existing in selected_rgbs
        ):
            selected.append(_rgb_to_hex(rgb))
            selected_rgbs.append(rgb)
        if len(selected) == N_COLORS:
            return selected

    # Preserve the old fallback: relax quality, then distance, to return useful
    # colors for unusually dark, pale, or low-saturation posters.
    if len(selected) < N_COLORS:
        for _, _, rgb in candidates:
            hex_color = _rgb_to_hex(rgb)
            if hex_color not in selected and all(
                _color_distance(rgb, existing) > 40 for existing in selected_rgbs
            ):
                selected.append(hex_color)
                selected_rgbs.append(rgb)
            if len(selected) == N_COLORS:
                break

    return selected


def _extract_palette_from_bytes(image_bytes: bytes) -> list[str]:
    """Decode real image bytes, reject unreasonable dimensions, then extract."""
    with Image.open(io.BytesIO(image_bytes)) as probe:
        width, height = probe.size
        if width < 1 or height < 1 or width * height > MAX_SOURCE_PIXELS:
            raise ValueError("image dimensions are unreasonable")
        probe.verify()

    with Image.open(io.BytesIO(image_bytes)) as decoded:
        # JPEG and other supporting decoders can reduce resolution during decode,
        # avoiding a full-size RGB allocation before the 200x300 thumbnail.
        decoded.draft("RGB", IMAGE_RESIZE)
        return _extract_palette_from_image(decoded)


def extract_palette_from_url(
    image_url: str,
    *,
    client: httpx.Client | None = None,
) -> list[str] | None:
    """Download and extract up to five colors; return None on any failure."""
    try:
        image_bytes = _download_image_bytes(image_url, client=client)
        palette = _extract_palette_from_bytes(image_bytes)
        if not palette:
            logger.warning(
                "color_analytics: no colors found host=%s",
                _safe_url_host(image_url),
            )
            return None
        return palette[:N_COLORS]
    except Exception as exc:  # best-effort background enrichment
        logger.warning(
            "color_analytics: extraction failed host=%s error=%s",
            _safe_url_host(image_url),
            type(exc).__name__,
        )
        return None
