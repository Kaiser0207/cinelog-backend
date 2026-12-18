"""Lists: a name, a line of description and titles from the library in a
chosen order.

Only titles in the library can be listed, so an item is a review id and one
line about it. Reading is public, but a list with nothing to show is kept from
visitors: a new list is empty until it is filled, and one can become empty
when its reviews are deleted. Every change is admin-only.
"""
from __future__ import annotations

import asyncio

import psycopg2.extras
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from database import db_conn
from models import ListCreate, ListOrder, ListReplace
from routers.auth import is_admin_authorization, verify_admin
from services import stats

router = APIRouter(prefix="/api/lists", tags=["lists"])

# One row per list. The item of a deleted review keeps its row and is only
# left out here, so restoring the review puts it back in its lists.
_LISTS_SQL = """
SELECT l.id, l.title, l.description, l.updated_at,
       (SELECT COALESCE(json_agg(json_build_array(li.review_id, li.note)
                                 ORDER BY li.position, li.review_id), '[]'::json)
          FROM list_items li
          JOIN reviews r ON r.id = li.review_id
         WHERE li.list_id = l.id AND r.is_deleted = FALSE)
FROM lists l
"""


def _list(row: tuple) -> dict:
    list_id, title, description, updated_at, items = row
    return {
        "id": list_id,
        "title": title,
        "description": description,
        "updated_on": updated_at.astimezone(stats.TAIPEI).date().isoformat(),
        "items": [{"review_id": review_id, "note": note} for review_id, note in items],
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


@router.put("/{list_id}")
async def replace_list(list_id: int, body: ListReplace, _admin: str = Depends(verify_admin)):
    """Admin-only: save a list as it now reads: name, description and items in order."""
    review_ids = [item.review_id for item in body.items]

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
            # Items of deleted reviews are not in what the editor sent because
            # it never saw them; they stay so a restore still brings them back.
            cur.execute(
                "DELETE FROM list_items li USING reviews r "
                "WHERE li.list_id = %s AND r.id = li.review_id AND r.is_deleted = FALSE",
                (list_id,),
            )
            psycopg2.extras.execute_values(
                cur,
                "INSERT INTO list_items (list_id, review_id, position, note) VALUES %s",
                [(list_id, item.review_id, index, item.note) for index, item in enumerate(body.items)],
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
