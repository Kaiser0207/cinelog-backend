"""The colours a film is shown in, derived from its poster.

Two stages, kept separate so the stored data survives a change of rules:

* ``extract_pair`` reads a poster and returns its two characteristic colours
  (body and foot), the same hue-bucketed sampling the shelf has always used.
  That pair is what ``movies.poster_colors`` stores.
* ``vivid`` turns a pair into the full colour object the API returns. It runs
  on every read, so the look can be retuned without touching stored rows.
"""
from __future__ import annotations

import io
import json
import logging
import math
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image

from services.color_analytics import (
    MAX_SOURCE_PIXELS,
    _download_image_bytes,
    extract_palette_from_url,
)

logger = logging.getLogger(__name__)

VERSION = 1
INK = "#0d0d0d"
PAPER = "#f6f5f1"
SWATCH_COUNT = 6
SAMPLE_SIZE = (20, 30)
# The filter whose 20x30 thumbnails agree best with the browser canvas the
# reviewed colours were sampled from.
SAMPLE_FILTER = Image.Resampling.BOX
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_POSTER_PATH_RE = re.compile(r"^/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)$")
_SEED_FILE = Path(__file__).resolve().parent.parent / "data" / "poster_pairs_seed.json"

RGB = tuple[int, int, int]


def _round(value: float) -> int:
    """Round half up, as the browser code this was ported from does."""
    return math.floor(value + 0.5)


def _clamp(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def to_hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def parse_hex(value: str) -> RGB:
    number = int(value[1:], 16)
    return (number >> 16) & 255, (number >> 8) & 255, number & 255


def normalize_hex(value) -> str | None:
    """Return ``value`` as lower-case ``#rrggbb``, or None when it is not one."""
    if isinstance(value, str) and _HEX_RE.match(value.strip()):
        return value.strip().lower()
    return None


def _hsl(rgb) -> tuple[float, float, float]:
    r, g, b = (channel / 255 for channel in rgb)
    high, low = max(r, g, b), min(r, g, b)
    lightness = (high + low) / 2
    delta = high - low
    if not delta:
        return 0.0, 0.0, lightness
    saturation = delta / (1 - abs(2 * lightness - 1))
    if high == r:
        hue = math.fmod((g - b) / delta, 6)
    elif high == g:
        hue = (b - r) / delta + 2
    else:
        hue = (r - g) / delta + 4
    return math.fmod(hue * 60 + 360, 360), saturation, lightness


def _from_hsl(hue: float, saturation: float, lightness: float) -> RGB:
    """HSL to RGB after rounding to whole degrees and percent, i.e. the colour
    a browser paints for ``hsl(H S% L%)`` written with integers."""
    h = _round(hue)
    s = _round(saturation * 100) / 100
    lt = _round(lightness * 100) / 100
    spread = s * min(lt, 1 - lt)

    def channel(n: int) -> int:
        k = (n + h / 30) % 12
        return _round(255 * (lt - spread * max(-1, min(k - 3, 9 - k, 1))))

    return channel(0), channel(8), channel(4)


def _hue_gap(a: float, b: float) -> float:
    gap = abs(a - b) % 360
    return min(gap, 360 - gap)


def _finish(c: RGB, ct: str, ca: RGB | None, cat: str, hue: float, *, lone_accent: str = INK) -> dict:
    """Add the spine-foot pair. Without a real accent colour the foot is a
    darkened body; with one, the foot is the accent."""
    if ca is None:
        foot, foot_text = to_hex(tuple(_round(channel * 0.58) for channel in c)), PAPER
        accent = lone_accent
    else:
        accent = to_hex(ca)
        foot, foot_text = accent, cat
    return {
        "c": to_hex(c),
        "ct": ct,
        "ca": accent,
        "cat": cat,
        "cf": foot,
        "cft": foot_text,
        "h": _round(hue) % 360,
        "manual": False,
    }


NEUTRAL = _finish((0xD9, 0xD7, 0xD2), INK, None, PAPER, 0)


def vivid(body, foot) -> dict:
    """The colour object for a poster's body/foot pair.

    The hue comes from the pair; saturation and lightness are pulled into one
    bright band so every film's block has the same weight. Skin and wood tones
    (orange-brown, not very saturated) lose to the other colour when it is
    nearly as strong, because they describe faces rather than the poster.
    """
    pair = [_hsl(body), _hsl(foot)]

    def weight(colour) -> float:
        hue, saturation, lightness = colour
        chroma = saturation * (1 - abs(2 * lightness - 1))
        return chroma * (0.4 if 12 < hue < 50 and saturation < 0.62 else 1)

    main, other = (pair[1], pair[0]) if weight(pair[1]) > weight(pair[0]) * 1.1 else pair
    if main[1] < 0.14:
        accent = _from_hsl(other[0], 0.8, 0.42) if other[1] >= 0.14 else None
        return _finish(_from_hsl(main[0], 0.06, 0.84), INK, accent, PAPER, main[0])
    two_colours = other[1] >= 0.14 and _hue_gap(main[0], other[0]) >= 45
    accent = (
        _from_hsl(other[0], _clamp(other[1] * 1.5, 0.6, 0.95), _clamp(other[2], 0.16, 0.28))
        if two_colours
        else None
    )
    c = _from_hsl(main[0], _clamp(main[1] * 1.45, 0.68, 0.9), _clamp(main[2], 0.55, 0.63))
    return _finish(c, INK, accent, PAPER, main[0])


def _tuned_main(body) -> RGB:
    """The gentler alternative offered as the second swatch: the body colour
    with only its saturation and lightness tidied."""
    hue, saturation, lightness = _hsl(body)
    if saturation < 0.14:
        return _from_hsl(hue, min(saturation, 0.06), 0.86 if lightness > 0.5 else 0.14)
    saturation = _clamp(saturation * 1.3, 0.42, 0.8)
    lightness = _clamp(lightness, 0.2, 0.3) if lightness < 0.38 else _clamp(lightness, 0.54, 0.68)
    return _from_hsl(hue, saturation, lightness)


def with_override(colour: str, body=None, foot=None) -> dict:
    """The colour object when ``colour`` was picked by hand as the main colour.

    The pick is used exactly as chosen. Text flips to light on a dark pick, and
    the accent is whichever of the poster's two colours is a clearly different
    hue, lightened or darkened to stand against the pick.
    """
    rgb = parse_hex(colour)
    hue, saturation, lightness = _hsl(rgb)
    grey = saturation < 0.14
    dark = lightness < 0.45
    text, on_accent = (PAPER, INK) if dark else (INK, PAPER)

    best = None
    for candidate in (body, foot):
        if candidate is None:
            continue
        other = _hsl(candidate)
        if other[1] < 0.14:
            continue
        gap = 180.0 if grey else _hue_gap(hue, other[0])
        if gap >= 45 and (best is None or gap > best[0]):
            best = (gap, other)
    accent = None
    if best is not None:
        other = best[1]
        accent = _from_hsl(
            other[0],
            _clamp(other[1] * 1.5, 0.62, 0.95),
            _clamp(other[2], 0.62, 0.76) if dark else _clamp(other[2], 0.2, 0.32),
        )
    result = _finish(rgb, text, accent, on_accent, hue, lone_accent=PAPER if dark else INK)
    result["manual"] = True
    return result


def _pair(poster_colors) -> tuple[RGB, RGB] | None:
    try:
        body, foot = poster_colors["body"], poster_colors["foot"]
        if len(body) == 3 and len(foot) == 3:
            return tuple(int(v) for v in body), tuple(int(v) for v in foot)
    except (KeyError, TypeError, ValueError):
        pass
    return None


def colors_for(poster_colors, override=None) -> dict:
    """The API colour object for stored ``poster_colors`` and an optional
    hand-picked main colour. Films without poster colours get the neutral set."""
    pair = _pair(poster_colors)
    override = normalize_hex(override)
    if pair is None:
        return with_override(override) if override else dict(NEUTRAL)
    auto = vivid(*pair)
    if not override:
        return auto
    if override == auto["c"]:
        return {**auto, "manual": True}
    return with_override(override, *pair)


def swatches(body, foot, palette=None) -> list[str]:
    """Up to six main-colour choices: the automatic one first, then the tuned
    body colour, then the poster palette; the raw pair fills any gap."""
    auto = vivid(body, foot)
    candidates = [auto["c"], to_hex(_tuned_main(body))]
    candidates += [normalize_hex(colour) for colour in palette or []]
    if auto["ca"] != INK:
        candidates.append(auto["ca"])
    candidates += [to_hex(body), to_hex(foot)]
    unique = list(dict.fromkeys(colour for colour in candidates if colour))
    return unique[:SWATCH_COUNT]


def build(body, foot, palette=None) -> dict:
    """The value stored in ``movies.poster_colors``."""
    return {
        "v": VERSION,
        "body": [int(v) for v in body],
        "foot": [int(v) for v in foot],
        "swatches": swatches(body, foot, palette),
    }


def swatch_list(poster_colors) -> list[str]:
    """Stored swatches, recomputed from the pair for rows that lack them."""
    stored = [normalize_hex(colour) for colour in (poster_colors or {}).get("swatches") or []]
    stored = [colour for colour in stored if colour]
    if stored:
        return stored
    pair = _pair(poster_colors)
    return swatches(*pair) if pair else []


def is_allowed_override(colour: str, poster_colors, current=None) -> bool:
    """A hand-picked colour must be one of the film's swatches. The value
    already saved stays acceptable so unrelated edits never get rejected."""
    return colour == normalize_hex(current) or colour in swatch_list(poster_colors)


def _shade(rgb, factor: float) -> RGB:
    return tuple(
        _round(v + (255 - v) * factor if factor > 0 else v * (1 + factor)) for v in rgb
    )


def _luminance(rgb) -> float:
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255


def pair_from_pixels(pixels) -> tuple[RGB, RGB] | None:
    """Pick the body and foot colours from an iterable of ``(r, g, b)``.

    Pixels are bucketed by hue (30 degrees each, greys together) and weighted
    by saturation, so the answer is what the poster is about rather than the
    brown mud a plain average of any poster gives. The foot is the heaviest
    bucket at least 60 degrees away from the body.
    """
    bins: dict[int, list[float]] = {}
    for r, g, b in pixels:
        high, low = max(r, g, b), min(r, g, b)
        delta = high - low
        if high / 255 < 0.12:
            continue  # near-black carries no hue
        saturation = delta / high if high else 0.0
        if delta:
            if high == r:
                hue = math.fmod((g - b) / delta, 6)
            elif high == g:
                hue = (b - r) / delta + 2
            else:
                hue = (r - g) / delta + 4
            hue *= 60
            if hue < 0:
                hue += 360
        else:
            hue = 0.0
        key = -1 if saturation < 0.16 else int(hue // 30)
        weight = 0.15 + saturation * 1.8
        acc = bins.setdefault(key, [0.0, 0.0, 0.0, 0.0])
        acc[0] += r * weight
        acc[1] += g * weight
        acc[2] += b * weight
        acc[3] += weight
    if not bins:
        return None

    ranked = sorted(bins.items(), key=lambda item: -item[1][3])
    colours = [
        (key, tuple(_round(total / acc[3]) for total in acc[:3])) for key, acc in ranked
    ]
    primary_key, primary = colours[0]
    secondary = None
    for key, colour in colours[1:]:
        if key == -1 or primary_key == -1:
            secondary = colour
            break
        distance = abs(key - primary_key)
        if min(distance, 12 - distance) >= 2:
            secondary = colour
            break
    if secondary is None:
        # A one-colour poster: push the body the other way in lightness so the
        # two still read as a pair.
        secondary = _shade(primary, -0.6 if _luminance(primary) > 0.5 else 0.55)
    return primary, secondary


def extract_pair(image_bytes: bytes) -> tuple[RGB, RGB] | None:
    """Body and foot colours of a poster image, or None for an empty image."""
    with Image.open(io.BytesIO(image_bytes)) as probe:
        width, height = probe.size
        if width < 1 or height < 1 or width * height > MAX_SOURCE_PIXELS:
            raise ValueError("image dimensions are unreasonable")
        probe.verify()
    with Image.open(io.BytesIO(image_bytes)) as decoded:
        sample = decoded.convert("RGB").resize(SAMPLE_SIZE, SAMPLE_FILTER)
        data = sample.tobytes()
        return pair_from_pixels(zip(data[0::3], data[1::3], data[2::3]))


def is_poster_path(value) -> bool:
    return isinstance(value, str) and bool(_POSTER_PATH_RE.match(value))


def poster_url(poster_path: str, size: str = "w92") -> str:
    return f"{TMDB_IMAGE_BASE}/{size}{poster_path}"


@lru_cache(maxsize=1)
def _seed_pairs() -> dict:
    try:
        return json.loads(_SEED_FILE.read_text(encoding="utf-8"))["pairs"]
    except (OSError, ValueError, KeyError):
        logger.warning("poster_colors: seed file is missing or unreadable")
        return {}


def seed_pair(tmdb_id) -> tuple[RGB, RGB] | None:
    """The reviewed pair for a film that predates stored colours, if any."""
    return _pair(_seed_pairs().get(str(tmdb_id)))


def compute(poster_path, palette=None) -> tuple[dict | None, list[str] | None]:
    """Download a poster and build its ``poster_colors`` value.

    Returns ``(poster_colors, palette)``. ``palette`` is extracted too when the
    caller has none yet, so swatches are stable from the first save. Any
    failure yields ``(None, palette)``; colours are an enhancement and must
    never block saving a film.
    """
    if not is_poster_path(poster_path):
        return None, palette
    try:
        pair = extract_pair(_download_image_bytes(poster_url(poster_path)))
    except Exception as exc:
        logger.warning("poster_colors: extraction failed error=%s", type(exc).__name__)
        return None, palette
    if pair is None:
        return None, palette
    if not palette:
        palette = extract_palette_from_url(poster_url(poster_path, "w500"))
    return build(*pair, palette), palette
