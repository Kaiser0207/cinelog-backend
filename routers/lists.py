"""Lists: a name, a line of description and titles in a chosen order.

An item is a review from the library, or a title that is not logged (seen but
never written up), each with one line about it. What TMDB says about such a
title is copied in when it is put on the list, with its poster colours, so the
public page never waits on TMDB; once the title is logged it reads as its
review, in the same place and with the same line. Reading is public, but a
list with nothing to show is kept from visitors: a new list is empty until it
is filled, and one can become empty when its reviews are deleted. Every change
is admin-only.
"""
from __future__ import annotations

import asyncio

import psycopg2.extras
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from database import db_conn
from models import ListCreate, ListOrder, ListReplace
from routers.auth import is_admin_authorization, verify_admin
from routers.watchlist import catalogue_fields
from services import poster_colors, poster_store, stats
from services import tmdb as tmdb_service

router = APIRouter(prefix="/api/lists", tags=["lists"])

# What a title that is not logged keeps, in the order of the list_titles columns.
_CATALOGUE = (
    "title", "title_zh", "title_en", "original_title", "poster_path", "backdrop_path",
    "release_year", "directors", "genres", "poster_colors",
)
_JSON_COLUMNS = {"directors", "genres", "poster_colors"}
_CATALOGUE_PAIRS = ", ".join(f"'{column}', lt.{column}" for column in _CATALOGUE)

# One row per list. The item of a deleted review keeps its row and is only
# left out here, so restoring the review puts it back in its lists. A title
# that is not logged comes with the review it now has, if any (movies.tmdb_id
# is unique across films and series, so the media type has to match too).
_LISTS_SQL = f"""
SELECT l.id, l.title, l.description, l.updated_at,
       (SELECT COALESCE(json_agg(json_build_array(li.review_id, li.note, li.position)
                                 ORDER BY li.position, li.review_id), '[]'::json)
          FROM list_items li
          JOIN reviews r ON r.id = li.review_id
         WHERE li.list_id = l.id AND r.is_deleted = FALSE),
       (SELECT COALESCE(json_agg(json_build_object(
                   'tmdb_id', lt.tmdb_id, 'media_type', lt.media_type,
                   {_CATALOGUE_PAIRS},
                   'position', lt.position, 'note', lt.note,
                   'review_id', (SELECT r.id FROM movies m JOIN reviews r ON r.movie_id = m.id
                                  WHERE m.tmdb_id = lt.tmdb_id
                                    AND COALESCE(m.media_type, 'movie') = lt.media_type
                                    AND r.is_deleted = FALSE
                                  ORDER BY r.id LIMIT 1)
               ) ORDER BY lt.position), '[]'::json)
          FROM list_titles lt
         WHERE lt.list_id = l.id)
FROM lists l
"""


def _film(entry: dict) -> dict:
    """A title that is not logged, as the API shows it."""
    return {
        "tmdb_id": entry["tmdb_id"],
        "media_type": entry["media_type"],
        **{column: entry[column] for column in _CATALOGUE if column != "poster_colors"},
        "colors": poster_colors.colors_for(entry["poster_colors"]),
    }


def _list(row: tuple) -> dict:
    list_id, title, description, updated_at, reviews, titles = row
    placed = [(position, {"review_id": review_id, "note": note}) for review_id, note, position in reviews]
    for entry in titles:
        if entry["review_id"] is not None:
            placed.append((entry["position"], {"review_id": entry["review_id"], "note": entry["note"]}))
        else:
            placed.append((entry["position"], {"film": _film(entry), "note": entry["note"]}))
    # Stable: at a shared place (only after a restore) the review comes first.
    placed.sort(key=lambda pair: pair[0])
    items, seen = [], set()
    for _, item in placed:
        review_id = item.get("review_id")
        if review_id is not None:
            # A title logged since the last save may now be a review the list
            # also holds; it is shown once, at the first of its places.
            if review_id in seen:
                continue
            seen.add(review_id)
        items.append(item)
    return {
        "id": list_id,
        "title": title,
        "description": description,
        "updated_on": updated_at.astimezone(stats.TAIPEI).date().isoformat(),
        "items": items,
    }


def _one(cur, list_id: int) -> dict | None:
    cur.execute(_LISTS_SQL + "WHERE l.id = %s", (list_id,))
    row = cur.fetchone()
    return _list(row) if row else None


def _visible_lists(is_admin: bool) -> list[dict]:
    """Every list in display order; visitors only get those with something in them."""
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(_LISTS_SQL + "ORDER BY l.sort_order, l.id")
        lists = [_list(row) for row in cur.fetchall()]
    return lists if is_admin else [item for item in lists if item["items"]]


@router.get("")
async def get_lists(authorization: str | None = Header(None)):
    """Public: the lists, oldest first. A valid admin token also shows the empty ones."""
    lists = await asyncio.to_thread(_visible_lists, is_admin_authorization(authorization))
    return {"items": lists}


@router.get("/{list_id}")
async def get_list(list_id: int, authorization: str | None = Header(None)):
    """Public: one list, with where it stands among the lists this caller can see."""
    lists = await asyncio.to_thread(_visible_lists, is_admin_authorization(authorization))
    for index, item in enumerate(lists):
        if item["id"] == list_id:
            return {**item, "position": index + 1, "total": len(lists)}
    raise HTTPException(status_code=404, detail="List not found")


@router.post("")
async def create_list(body: ListCreate, _admin: str = Depends(verify_admin)):
    """Admin-only: start an empty list, placed after the existing ones."""

    def _create() -> dict:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO lists (title, description, sort_order) "
                "SELECT %s, %s, COALESCE(MAX(sort_order), 0) + 1 FROM lists RETURNING id",
                (body.title, body.description),
            )
            return _one(cur, cur.fetchone()[0])

    return JSONResponse(status_code=201, content=await asyncio.to_thread(_create))


# Declared before "/{list_id}" so "order" is not read as a list id.
@router.put("/order")
async def reorder_lists(body: ListOrder, _admin: str = Depends(verify_admin)):
    """Admin-only: set the order the lists are shown in.

    ``ids`` must name every list exactly once, so a page that was open while a
    list was added or deleted elsewhere cannot leave one without a place.
    Answers with every list, in the new order, as an admin reads them.
    """

    def _reorder() -> list[dict]:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM lists FOR UPDATE")
            existing = {row[0] for row in cur.fetchall()}
            if set(body.ids) != existing:
                raise HTTPException(status_code=409, detail="The order must name every list exactly once")
            psycopg2.extras.execute_values(
                cur,
                "UPDATE lists SET sort_order = v.place FROM (VALUES %s) AS v(id, place) WHERE lists.id = v.id",
                [(list_id, place) for place, list_id in enumerate(body.ids, start=1)],
            )
        return _visible_lists(True)

    return {"items": await asyncio.to_thread(_reorder)}


_STALE_EDITOR = "This list holds titles that are not logged, which this page does not show; reload it to edit the list"


async def _from_tmdb(tmdb_id: int, media_type: str) -> dict:
    """What a title that is not logged keeps, read from TMDB and its poster."""
    try:
        movie_data = await tmdb_service.get_media_details(tmdb_id, media_type)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Could not read this title from TMDB") from exc
    fields = catalogue_fields(movie_data)
    genres = movie_data.get("genres")
    colours, _ = await asyncio.to_thread(poster_store.preview_poster_colors, tmdb_id, fields["poster_path"])
    return {
        **{column: fields.get(column) for column in _CATALOGUE},
        "title": fields["title"] or "",
        "backdrop_path": movie_data.get("backdrop_path") or None,
        "genres": [
            genre["name"]
            for genre in (genres if isinstance(genres, list) else [])
            if isinstance(genre, dict) and genre.get("name")
        ],
        "poster_colors": colours,
    }


@router.put("/{list_id}")
async def replace_list(list_id: int, body: ListReplace, _admin: str = Depends(verify_admin)):
    """Admin-only: save a list as it now reads: name, description and items in order.

    A title that is logged by the time of the save is kept as its review. One
    the list already holds keeps what TMDB said about it then; a new one is
    read from TMDB first, and if that fails nothing is saved.
    """
    titles = [(item.tmdb_id, item.media_type) for item in body.items if item.tmdb_id is not None]

    def _look() -> tuple[set, dict]:
        """The titles the list holds now, and the review of each asked-for title that has one."""
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM lists WHERE id = %s", (list_id,))
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="List not found")
            cur.execute("SELECT tmdb_id, media_type FROM list_titles WHERE list_id = %s", (list_id,))
            held = {tuple(row) for row in cur.fetchall()}
            logged = {}
            if titles:
                cur.execute(
                    "SELECT DISTINCT ON (m.tmdb_id, COALESCE(m.media_type, 'movie')) "
                    "       m.tmdb_id, COALESCE(m.media_type, 'movie'), r.id "
                    "FROM movies m JOIN reviews r ON r.movie_id = m.id "
                    "WHERE r.is_deleted = FALSE AND (m.tmdb_id, COALESCE(m.media_type, 'movie')) IN %s "
                    "ORDER BY m.tmdb_id, COALESCE(m.media_type, 'movie'), r.id",
                    (tuple(titles),),
                )
                logged = {(tmdb_id, media_type): review_id for tmdb_id, media_type, review_id in cur.fetchall()}
            return held, logged

    held, logged = await asyncio.to_thread(_look)
    if held and not body.with_titles:
        raise HTTPException(status_code=409, detail=_STALE_EDITOR)

    # In order, each place as ("review", review_id, note) or ("title", key, note).
    places, seen = [], set()
    for item in body.items:
        if item.review_id is not None:
            review_id = item.review_id
        else:
            key = (item.tmdb_id, item.media_type)
            review_id = logged.get(key)
            if review_id is None:
                places.append(("title", key, item.note))
                continue
        if review_id not in seen:
            seen.add(review_id)
            places.append(("review", review_id, item.note))

    new = [key for kind, key, _ in places if kind == "title" and key not in held]
    fetched = dict(zip(new, await asyncio.gather(*(_from_tmdb(*key) for key in new))))
    review_ids = [value for kind, value, _ in places if kind == "review"]

    def _replace() -> dict:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE lists SET title = %s, description = %s, updated_at = NOW() WHERE id = %s",
                (body.title, body.description, list_id),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="List not found")
            cur.execute("SELECT id FROM reviews WHERE id = ANY(%s) AND is_deleted = FALSE", (review_ids,))
            unknown = sorted(set(review_ids) - {row[0] for row in cur.fetchall()})
            if unknown:
                raise HTTPException(
                    status_code=422,
                    detail="Not in the library: review " + ", ".join(map(str, unknown)),
                )
            # What the titles the list holds said when they were put on it, read
            # again under lock: another save since the look above changes the plan.
            cur.execute(
                f"SELECT tmdb_id, media_type, {', '.join(_CATALOGUE)} FROM list_titles "
                "WHERE list_id = %s FOR UPDATE",
                (list_id,),
            )
            kept = {(row[0], row[1]): dict(zip(_CATALOGUE, row[2:])) for row in cur.fetchall()}
            if set(kept) != held:
                raise HTTPException(status_code=409, detail="The list changed while it was being saved; try again")
            # Items of deleted reviews are not in what the editor sent because
            # it never saw them; they stay so a restore still brings them back.
            cur.execute(
                "DELETE FROM list_items li USING reviews r "
                "WHERE li.list_id = %s AND r.id = li.review_id AND r.is_deleted = FALSE",
                (list_id,),
            )
            cur.execute("DELETE FROM list_titles WHERE list_id = %s", (list_id,))
            reviews, others = [], []
            for position, (kind, value, note) in enumerate(places):
                if kind == "review":
                    reviews.append((list_id, value, position, note))
                    continue
                catalogue = kept.get(value) or fetched[value]
                others.append((
                    list_id, *value,
                    *(psycopg2.extras.Json(catalogue[column]) if column in _JSON_COLUMNS and catalogue[column] is not None
                      else catalogue[column] for column in _CATALOGUE),
                    position, note,
                ))
            if reviews:
                psycopg2.extras.execute_values(
                    cur, "INSERT INTO list_items (list_id, review_id, position, note) VALUES %s", reviews
                )
            if others:
                psycopg2.extras.execute_values(
                    cur,
                    f"INSERT INTO list_titles (list_id, tmdb_id, media_type, {', '.join(_CATALOGUE)}, position, note) "
                    "VALUES %s",
                    others,
                )
            return _one(cur, list_id)

    return await asyncio.to_thread(_replace)


@router.delete("/{list_id}", status_code=204)
async def delete_list(list_id: int, _admin: str = Depends(verify_admin)):
    """Admin-only: delete a list. The reviews in it are not affected."""

    def _delete() -> int:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM lists WHERE id = %s", (list_id,))
            return cur.rowcount

    if await asyncio.to_thread(_delete) == 0:
        raise HTTPException(status_code=404, detail="List not found")
