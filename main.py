import sys
import os

# Ensure the backend directory is on sys.path so relative imports work
# when running with `uvicorn main:app` from the backend folder.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import logging
import asyncio
import json
import re
import time
import uuid
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from database import close_pool, database_ready, init_db
from routers import auth, movies, reviews, ai, upload, suggestions, reactions, admin
from routers import drafts, library, lists, music, share, watchlist
from routers import spotify as spotify_router
from fastapi.responses import FileResponse, JSONResponse
from routers.upload import get_local_upload_path
from notify import send_discord_alert
from runtime import is_production_environment

load_dotenv()
IS_PRODUCTION = is_production_environment()
APP_VERSION = "1.1.0"

class JsonFormatter(logging.Formatter):
    """Compact JSON logs that Render can search without leaking responses."""

    def format(self, record: logging.LogRecord) -> str:
        event = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in ("request_id", "method", "path", "status_code", "duration_ms"):
            value = getattr(record, field, None)
            if value is not None:
                event[field] = value
        if record.exc_info:
            event["exception_type"] = record.exc_info[0].__name__
        return json.dumps(event, ensure_ascii=False)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    app_logger = logging.getLogger("cinelog")
    app_logger.handlers.clear()
    app_logger.addHandler(handler)
    app_logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    app_logger.propagate = False


configure_logging()
logger = logging.getLogger("cinelog")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup / shutdown lifecycle."""
    # A failed migration must fail the deployment rather than leave a partially
    # compatible application accepting traffic.
    auth.validate_runtime_config()
    await asyncio.to_thread(init_db)
    logger.info("Database schema ready")
    try:
        yield
    finally:
        close_pool()
        logger.info("Database pool closed")


app = FastAPI(
    title="CineLog API",
    description="Backend for the CineLog movie review application",
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
)

# CORS — explicit origin whitelist (set ALLOWED_ORIGINS in the environment as a
# comma-separated list, e.g. "https://your-site.vercel.app,http://localhost:5173").
# allow_credentials is False because admin auth uses an Authorization Bearer
# token, not cookies. A "*" origin with credentials is rejected by browsers.
_allowed_origins = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173").split(",")
    if o.strip()
]


def _allowed_origin_regex() -> str | None:
    """Optional ALLOWED_ORIGIN_REGEX for origins that cannot be listed ahead of
    time, such as per-deployment preview URLs. The whole Origin must match."""
    pattern = os.getenv("ALLOWED_ORIGIN_REGEX", "").strip()
    if not pattern:
        return None
    try:
        re.compile(pattern)
    except re.error as exc:
        raise RuntimeError(
            f"ALLOWED_ORIGIN_REGEX is not a valid regular expression: {exc}"
        ) from exc
    return pattern


app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_origin_regex=_allowed_origin_regex(),
    allow_credentials=False,
    allow_methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def request_logging(request: Request, call_next):
    request_id = request.headers.get("x-request-id", "")[:64]
    if not request_id or not all(ch.isalnum() or ch in "-_." for ch in request_id):
        request_id = uuid.uuid4().hex
    request.state.request_id = request_id
    started = time.perf_counter()
    response = await call_next(request)
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["X-Frame-Options"] = "DENY"
    logger.info(
        "request_completed",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
        },
    )
    return response

# Register routers
app.include_router(auth.router)
app.include_router(movies.router)
app.include_router(reviews.router)
app.include_router(ai.router)
app.include_router(spotify_router.router)
app.include_router(upload.router)
app.include_router(suggestions.router)
app.include_router(reactions.router)
app.include_router(admin.router)
app.include_router(library.router)
app.include_router(drafts.router)
app.include_router(music.router)
app.include_router(share.router)
app.include_router(watchlist.router)
app.include_router(lists.router)

@app.get("/uploads/{filename}")
async def get_uploaded_file(filename: str):
    file_path = get_local_upload_path(filename)
    if file_path is not None:
        return FileResponse(file_path)
    return JSONResponse(status_code=404, content={"detail": "File not found"})

@app.get("/health")
async def health():
    """Ultra-light liveness probe for keep-alive / uptime monitors.

    Accepts HEAD as well as GET because most uptime monitors (UptimeRobot,
    etc.) default to HEAD — a GET-only route answers HEAD with 405 and the
    monitor wrongly reports the site as down.

    Intentionally does NOT touch the database — pinging this every few
    minutes keeps Render's free instance awake without any DB load.
    """
    return {"ok": True}


@app.head("/health", include_in_schema=False)
async def health_head():
    return JSONResponse(content=None)


@app.get("/ready")
async def readiness():
    """Readiness probe: only healthy when PostgreSQL accepts a query."""
    ready = await asyncio.to_thread(database_ready)
    if not ready:
        return JSONResponse(status_code=503, content={"ok": False})
    return {"ok": True}


@app.get("/version")
async def version():
    """Expose only deployment identity needed for rollout verification."""
    commit = os.getenv("RENDER_GIT_COMMIT", "local").strip() or "local"
    return {"version": APP_VERSION, "commit": commit[:64]}


@app.get("/")
async def root():
    return {"status": "CineLog API is running"}


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Catch genuinely unexpected errors (real 500s).

    Intentional HTTPExceptions (404/403/etc.) are handled by FastAPI's own
    handlers and never reach here, so this only fires on actual bugs. We
    push the traceback to Discord (best-effort) and return a clean 500.

    Bonus: because this handler returns a normal response, the CORS
    middleware still adds its headers — without it, browsers would surface
    a confusing CORS error instead of the real 500.
    """
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    logger.exception(
        "unhandled_exception",
        extra={"request_id": request_id, "method": request.method, "path": request.url.path},
    )
    await send_discord_alert(
        title=f"🔴 API Error: {type(exc).__name__}",
        description=f"**{request.method} {request.url.path}**\nRequest ID: `{request_id}`",
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": request_id},
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
