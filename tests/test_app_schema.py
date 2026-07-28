import asyncio

from fastapi.responses import JSONResponse
from starlette.requests import Request

import main
from main import app, request_logging


def test_openapi_schema_contains_hardened_routes():
    paths = app.openapi()["paths"]
    assert "/api/reviews/catalog" in paths
    assert "/api/reviews/deleted" in paths
    assert "/api/ai/tldr" in paths
    assert "/ready" in paths
    assert "/version" in paths


def test_request_middleware_sets_security_headers():
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "client": ("127.0.0.1", 1)})

    async def call_next(_request):
        return JSONResponse({"ok": True})

    response = asyncio.run(request_logging(request, call_next))
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert response.headers["x-frame-options"] == "DENY"


def test_version_reports_render_commit_without_other_environment(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    result = asyncio.run(main.version())
    assert result == {"version": main.APP_VERSION, "commit": "a" * 40}
