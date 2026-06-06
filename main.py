import sys
import os

# Ensure the backend directory is on sys.path so relative imports work
# when running with `uvicorn main:app` from the backend folder.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import logging
import traceback
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from database import init_db
from routers import auth, movies, reviews, ai, upload
from routers import spotify as spotify_router
from fastapi.responses import FileResponse, JSONResponse
from notify import send_discord_alert

load_dotenv()

logger = logging.getLogger("cinelog")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup / shutdown lifecycle."""
    # Startup: create tables (gracefully handle DB connection failure)
    try:
        init_db()
        print("[OK] Database tables initialized successfully.")
    except Exception as e:
        print(f"[WARN] Database initialization failed: {e}")
        print("   The server will start anyway. Tables will be created on first successful connection.")
    yield
    # Shutdown: nothing special needed


app = FastAPI(
    title="CineLog API",
    description="Backend for the CineLog movie review application",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS — explicit origin whitelist (set ALLOWED_ORIGINS in the environment as a
# comma-separated list, e.g. "https://your-site.vercel.app,http://localhost:5173").
# allow_credentials is False because auth uses the X-Admin-Password header, not
# cookies — and a "*" origin combined with credentials is rejected by browsers anyway.
_allowed_origins = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173").split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register routers
app.include_router(auth.router)
app.include_router(movies.router)
app.include_router(reviews.router)
app.include_router(ai.router)
app.include_router(spotify_router.router)
app.include_router(upload.router)

@app.get("/uploads/{filename}")
async def get_uploaded_file(filename: str):
    # Strip path components to prevent directory traversal
    safe_filename = os.path.basename(filename)
    file_path = os.path.join("uploads", safe_filename)
    if os.path.exists(file_path) and os.path.isfile(file_path):
        return FileResponse(file_path)
    return {"error": "File not found"}

@app.get("/health")
async def health():
    """Ultra-light liveness probe for keep-alive / uptime monitors.

    Intentionally does NOT touch the database — pinging this every few
    minutes keeps Render's free instance awake without any DB load.
    """
    return {"ok": True}


@app.get("/__boom")
async def _boom(key: str = ""):
    """TEMPORARY: deliberately raise to verify the Discord alert pipeline.
    Remove after testing. Guarded by a key so it can't be spammed."""
    if key != "cinerooms-test-9f3a":
        return {"detail": "nope"}
    raise RuntimeError("Discord alert test — this is a deliberate test error, not a real bug.")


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
    tb = traceback.format_exc()
    logger.error("Unhandled exception on %s %s: %s", request.method, request.url.path, exc)
    await send_discord_alert(
        title=f"🔴 API Error: {type(exc).__name__}",
        description=(
            f"**{request.method} {request.url.path}**\n"
            f"```\n{tb[-1500:]}\n```"
        ),
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
