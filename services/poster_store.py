"""Persist poster colours for films that do not have them yet."""
from __future__ import annotations

import json

from psycopg2.extras import Json

from database import db_conn
from services import library_cache, poster_colors


_COMPUTED_MAX = 64
_computed: dict[str, tuple[dict, list | None]] = {}


def preview_poster_colors(tmdb_id, poster_path, palette=None) -> tuple[dict | None, list | None]:
    """Work out ``(poster_colors, palette)`` for a poster without storing them.

    Successful results are remembered briefly so the swatch preview an editor
    just looked at and the save that follows agree without a second download.
    """
    seeded = poster_colors.seed_pair(tmdb_id) if tmdb_id is not None else None
    if seeded:
        return poster_colors.build(*seeded, palette), palette
    if poster_path in _computed:
        return _computed[poster_path]
    value, palette = poster_colors.compute(poster_path, palette)
    if value is not None:
        if len(_computed) >= _COMPUTED_MAX:
            _computed.pop(next(iter(_computed)))
        _computed[poster_path] = (value, palette)
    return value, palette


def ensure_poster_colors(movie_id: int) -> dict | None:
    """Return a film's stored poster colours, computing them on first use.

    Films with a reviewed pair in the seed file use it; anything else is
    sampled from its poster. No database connection is held while the poster
    downloads, and an existing value is never overwritten.
    """
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT tmdb_id, poster_path, poster_colors, color_palette FROM movies WHERE id = %s",
            (movie_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    tmdb_id, poster_path, stored, palette = row
    if stored:
        return stored

    value, palette = preview_poster_colors(tmdb_id, poster_path, palette)
    if value is None:
        return None

    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE movies SET poster_colors = %s, "
            "color_palette = COALESCE(color_palette, %s::jsonb) "
            "WHERE id = %s AND poster_colors IS NULL",
            (Json(value), json.dumps(palette) if palette else None, movie_id),
        )
        cur.execute("SELECT poster_colors FROM movies WHERE id = %s", (movie_id,))
        stored = cur.fetchone()[0]
    library_cache.invalidate()
    return stored
