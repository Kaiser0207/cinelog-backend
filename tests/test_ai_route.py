import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from routers import ai


def _request():
    return Request({"type": "http", "method": "POST", "path": "/api/ai/tldr", "headers": [], "client": ("127.0.0.1", 1)})


def test_public_tldr_requires_review_id(monkeypatch):
    monkeypatch.setattr(ai, "check_rate_limit", lambda *a, **k: True)
    monkeypatch.setattr(ai, "check_global_rate_limit", lambda *a, **k: True)
    body = ai.TLDRRequest(review_text="x" * 100, movie_title="Anything")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(ai.tldr_summary(body, _request(), None))

    assert exc.value.status_code == 400
    assert exc.value.detail == "review_id is required"


def test_cached_tldr_does_not_call_provider(monkeypatch):
    monkeypatch.setattr(ai, "check_rate_limit", lambda *a, **k: True)
    monkeypatch.setattr(ai, "check_global_rate_limit", lambda *a, **k: True)
    monkeypatch.setattr(ai, "_load_tldr_source", lambda review_id: ("x" * 100, "Film", "cached"))

    async def fail(*args, **kwargs):
        raise AssertionError("provider should not be called")

    monkeypatch.setattr(ai.gemini_service, "generate_tldr", fail)
    result = asyncio.run(ai.tldr_summary(ai.TLDRRequest(review_id=8), _request(), None))
    assert result == {"tldr": "cached", "cached": True, "review_id": 8}
