"""Link-preview image for a review: 1200x630, drawn with Pillow.

The card is the film's colour block with its poster, a score sticker when the
film has a score, and the site name. Only Latin text is drawn, so one small
display font (Big Shoulders Display, SIL Open Font License, in
``assets/fonts``) is all that has to ship; titles in other scripts are simply
left off the image and still appear in the page's ``og:title``.
"""
from __future__ import annotations

import io
import math
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from services.poster_colors import INK, parse_hex

SIZE = (1200, 630)
SITE_NAME = "CINEROOMS"
STICKER_COLOUR = "#ffe61a"
STICKER_EDGE = "#fbfbf7"
STICKER_POINTS = 10

_FONT_FILE = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "BigShouldersDisplay.ttf"
_MARGIN = 64
_POSTER_BOX = (760, 45, 1120, 585)
_TEXT_WIDTH = _POSTER_BOX[0] - _MARGIN - 56
_PUNCTUATION = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "..."})


@lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(_FONT_FILE), size)
    font.set_variation_by_axes([900])
    return font


def latin_text(*candidates: str | None) -> str | None:
    """The first candidate the display font can draw, or None."""
    for candidate in candidates:
        text = " ".join((candidate or "").translate(_PUNCTUATION).split())
        if text and all(" " <= char <= "ɏ" for char in text):
            return text
    return None


def _wrap(draw: ImageDraw.ImageDraw, text: str, width: int, max_lines: int) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """Largest size at which ``text`` fits ``width`` in at most ``max_lines``."""
    words = text.upper().split()
    for size in range(132, 43, -8):
        font = _font(size)
        lines, current = [], ""
        for word in words:
            trial = f"{current} {word}".strip()
            if not current or draw.textlength(trial, font=font) <= width:
                current = trial
            else:
                lines.append(current)
                current = word
        lines.append(current)
        if len(lines) <= max_lines and all(draw.textlength(line, font=font) <= width for line in lines):
            return font, lines
    return font, lines[:max_lines]


def _star(centre: tuple[float, float], radius: float, rotation: float) -> list[tuple[float, float]]:
    points = []
    for index in range(STICKER_POINTS * 2):
        angle = math.radians(rotation + index * 180 / STICKER_POINTS)
        r = radius if index % 2 == 0 else radius * 0.84
        points.append((centre[0] + r * math.sin(angle), centre[1] - r * math.cos(angle)))
    return points


def _sticker(image: Image.Image, score: float, centre: tuple[int, int]) -> None:
    scale = 3  # drawn large and reduced, for smooth edges
    side = 260 * scale
    layer = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    middle = (side / 2, side / 2)
    draw.polygon(_star((middle[0], middle[1] + 5 * scale), 118 * scale, -11), fill=(0, 0, 0, 90))
    draw.polygon(_star(middle, 118 * scale, -11), fill=STICKER_EDGE)
    draw.polygon(_star(middle, 108 * scale, -11), fill=STICKER_COLOUR)
    label = f"{score:.1f}"
    draw.text(middle, label, font=_font((104 if len(label) <= 3 else 86) * scale), fill=INK, anchor="mm")
    layer = layer.rotate(11, resample=Image.Resampling.BICUBIC)
    layer = layer.resize((260, 260), Image.Resampling.LANCZOS)
    image.paste(layer, (centre[0] - 130, centre[1] - 130), layer)


def render(
    *,
    colors: dict,
    title: str | None,
    catalog_number: int | None,
    year: str | None,
    score: float | None,
    poster: bytes | None,
) -> bytes:
    """Draw the card and return it as PNG bytes."""
    image = Image.new("RGB", SIZE, parse_hex(colors["c"]))
    draw = ImageDraw.Draw(image)
    text_colour, foot, foot_text = colors["ct"], colors["cf"], colors["cft"]

    # Foot band, as on the spine of the case.
    draw.rectangle((0, SIZE[1] - 96, SIZE[0], SIZE[1]), fill=parse_hex(foot))
    draw.text((_MARGIN, SIZE[1] - 48), SITE_NAME, font=_font(52), fill=foot_text, anchor="lm")

    if catalog_number is not None:
        draw.text((_MARGIN, 56), f"No. {catalog_number:03d}", font=_font(44), fill=text_colour, anchor="lt")
    if year and year.isdigit():
        draw.text((_POSTER_BOX[0] - 56, 56), year, font=_font(44), fill=text_colour, anchor="rt")

    if title:
        font, lines = _wrap(draw, title, _TEXT_WIDTH, 3)
        line_height = int(font.size * 0.92)
        top = 132 + max(0, (SIZE[1] - 96 - 132 - 40 - line_height * len(lines)) // 2)
        for index, line in enumerate(lines):
            draw.text((_MARGIN, top + index * line_height), line, font=font, fill=text_colour, anchor="lt")

    left, top, right, bottom = _POSTER_BOX
    # A hard-edged offset block in the accent colour instead of a soft shadow.
    draw.rectangle((left + 18, top + 18, right + 18, bottom + 18), fill=parse_hex(colors["ca"]))
    if poster:
        try:
            with Image.open(io.BytesIO(poster)) as decoded:
                art = decoded.convert("RGB")
            box_w, box_h = right - left, bottom - top
            ratio = max(box_w / art.width, box_h / art.height)
            art = art.resize((math.ceil(art.width * ratio), math.ceil(art.height * ratio)), Image.Resampling.LANCZOS)
            x, y = (art.width - box_w) // 2, (art.height - box_h) // 2
            image.paste(art.crop((x, y, x + box_w, y + box_h)), (left, top))
        except Exception:
            poster = None
    if not poster:
        draw.rectangle(_POSTER_BOX, fill=parse_hex(foot))

    if score is not None:
        _sticker(image, score, (left + 6, bottom - 70))

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()
