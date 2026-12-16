import importlib

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

import main

SITE = "https://cinerooms.vercel.app"
PREVIEW = "https://cinerooms-git-redesign-example-team.vercel.app"
PREVIEW_REGEX = r"https://cinerooms-[a-z0-9-]+-example-team\.vercel\.app"


@pytest.fixture
def build_app(monkeypatch):
    """Re-import main under a chosen CORS environment; restore it afterwards."""

    def build(origin_regex=None):
        monkeypatch.setenv("ALLOWED_ORIGINS", SITE)
        if origin_regex is None:
            monkeypatch.delenv("ALLOWED_ORIGIN_REGEX", raising=False)
        else:
            monkeypatch.setenv("ALLOWED_ORIGIN_REGEX", origin_regex)
        return importlib.reload(main).app

    yield build
    monkeypatch.undo()
    importlib.reload(main)


def cors_options(app):
    (middleware,) = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    return middleware.kwargs


def allowed_origin(app, origin):
    response = TestClient(app).get("/health", headers={"Origin": origin})
    assert response.status_code == 200
    return response.headers.get("access-control-allow-origin")


def preflight(app, origin):
    return TestClient(app).options(
        "/api/admin/export",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )


def test_cors_without_origin_regex_is_unchanged(build_app):
    app = build_app()
    assert cors_options(app) == {
        "allow_origins": [SITE],
        "allow_origin_regex": None,
        "allow_credentials": False,
        "allow_methods": ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        "allow_headers": ["Authorization", "Content-Type"],
    }
    assert allowed_origin(app, SITE) == SITE
    assert allowed_origin(app, PREVIEW) is None
    assert preflight(app, SITE).status_code == 200
    assert preflight(app, PREVIEW).status_code == 400


def test_blank_origin_regex_counts_as_unset(build_app):
    app = build_app(origin_regex="   ")
    assert cors_options(app)["allow_origin_regex"] is None
    assert allowed_origin(app, PREVIEW) is None


def test_origin_regex_allows_only_matching_origins(build_app):
    app = build_app(origin_regex=PREVIEW_REGEX)

    assert allowed_origin(app, PREVIEW) == PREVIEW
    assert allowed_origin(app, SITE) == SITE
    allowed = preflight(app, PREVIEW)
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == PREVIEW

    for origin in (
        "https://cinerooms-evil.vercel.app",
        "https://cinerooms-x-other-team.vercel.app",
        # The whole origin must match, not just a prefix.
        PREVIEW + ".attacker.example",
        "http://cinerooms-git-redesign-example-team.vercel.app",
    ):
        assert allowed_origin(app, origin) is None
        assert preflight(app, origin).status_code == 400


def test_invalid_origin_regex_fails_startup(build_app):
    with pytest.raises(RuntimeError, match="ALLOWED_ORIGIN_REGEX is not a valid regular expression"):
        build_app(origin_regex="https://(unclosed")
