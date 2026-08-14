import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from routers import reactions, reviews
from services import gemini


def _request(ip="127.0.0.1"):
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "client": (ip, 1)})


class Cursor:
    def __init__(self, fetchone=None, fetchall=None):
        self.queries = []
        self._fetchone = fetchone
        self._fetchall = fetchall or []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.queries.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self._fetchone

    def fetchall(self):
        return self._fetchall


class Conn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


def _generator(conn):
    yield conn


def test_computed_scores_preserve_one_decimal_precision():
    entertainment, cinematic, total = reviews._compute_scores(
        emotion=8.2,
        pacing=8.4,
        acting=8.1,
        cinematography=8.2,
        soundtrack=8.3,
        story=8.4,
    )

    assert entertainment == 8.3
    assert cinematic == 8.3
    assert total == 8.3


def test_public_review_detail_query_excludes_deleted(monkeypatch):
    cursor = Cursor(fetchone=None)
    monkeypatch.setattr(reviews, "get_db", lambda: _generator(Conn(cursor)))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(reviews.get_review(42))

    assert exc.value.status_code == 404
    assert "r.is_deleted = FALSE" in cursor.queries[0][0]


def test_reaction_read_returns_404_for_deleted_review(monkeypatch):
    cursor = Cursor(fetchone=None)

    @contextmanager
    def fake_db_conn():
        yield Conn(cursor)

    monkeypatch.setattr(reactions, "db_conn", fake_db_conn)
    monkeypatch.setattr(reactions, "check_rate_limit", lambda *a, **k: True)
    monkeypatch.setattr(reactions, "check_global_rate_limit", lambda *a, **k: True)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(reactions.get_reactions(42, _request(), None))

    assert exc.value.status_code == 404
    assert "is_deleted = FALSE" in cursor.queries[0][0]


def test_ai_route_passes_compact_dicts_to_semantic_search(monkeypatch):
    cursor = Cursor(fetchall=[(7, "Film", "Overview")])
    monkeypatch.setattr(reviews, "get_db", lambda: _generator(Conn(cursor)))
    monkeypatch.setattr(reviews, "check_rate_limit", lambda *a, **k: True)
    monkeypatch.setattr(reviews, "check_global_rate_limit", lambda *a, **k: True)
    captured = {}

    async def fake_semantic(query, data):
        captured["data"] = data
        return []

    monkeypatch.setattr(gemini, "semantic_search", fake_semantic)
    response = asyncio.run(
        reviews.search_reviews_endpoint(_request(), q="film", mode="ai", limit=20)
    )

    assert response["results"] == []
    assert captured["data"] == [{"id": 7, "title": "Film", "overview": "Overview"}]


def test_catalog_has_lightweight_numbered_shape(monkeypatch):
    created = datetime(2026, 1, 1, tzinfo=timezone.utc)
    cursor = Cursor(fetchall=[(7, created, 1)])
    monkeypatch.setattr(reviews, "get_db", lambda: _generator(Conn(cursor)))

    response = asyncio.run(reviews.review_catalog())

    assert response == {
        "items": [{"id": 7, "created_at": created, "catalog_number": 1}],
        "total": 1,
    }
    assert "WHERE is_deleted = FALSE" in cursor.queries[0][0]


def test_empty_page_preserves_collection_total_and_summary_view(monkeypatch):
    cursor = Cursor(fetchone=(23,), fetchall=[])
    monkeypatch.setattr(reviews, "get_db", lambda: _generator(Conn(cursor)))

    response = asyncio.run(
        reviews.list_reviews(
            offset=100,
            limit=5,
            sort="newest",
            genre=None,
            media=None,
            view="summary",
        )
    )

    assert response == {
        "reviews": [],
        "total": 23,
        "offset": 100,
        "limit": 5,
        "view": "summary",
    }
