import sys
import os

# Ensure the backend directory is on sys.path so relative imports work
# when running with `uvicorn main:app` from the backend folder.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from database import init_db
from routers import auth, movies, reviews, ai
from routers import spotify as spotify_router

load_dotenv()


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

# CORS — allow everything for Vercel frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register routers
app.include_router(auth.router)
app.include_router(movies.router)
app.include_router(reviews.router)
app.include_router(ai.router)
app.include_router(spotify_router.router)


@app.get("/")
async def root():
    return {"status": "CineLog API is running"}
