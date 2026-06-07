from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# TMDB
# ---------------------------------------------------------------------------

class MovieSearchResult(BaseModel):
    tmdb_id: int
    title: str
    poster_path: Optional[str] = None
    backdrop_path: Optional[str] = None
    release_date: Optional[str] = None
    overview: Optional[str] = None
    genre_ids: list[int] = []
    backdrops: list[str] = []
    cast: list[dict] = []


class GenreOut(BaseModel):
    id: int
    name: str


class MovieDetail(BaseModel):
    tmdb_id: int
    title: str
    poster_path: Optional[str] = None
    backdrop_path: Optional[str] = None
    release_date: Optional[str] = None
    overview: Optional[str] = None
    runtime: Optional[int] = None
    genres: list[GenreOut] = []
    backdrops: list[str] = []
    cast: list[dict] = []
    directors: list[dict] = []
    writers: list[dict] = []
    color_palette: Optional[list[str]] = None


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------

class ReviewCreate(BaseModel):
    tmdb_id: int
    review_text: Optional[str] = None
    review_font: Optional[str] = "Outfit"
    spotify_track_id: Optional[str] = None
    spotify_track_name: Optional[str] = None
    spotify_artist_name: Optional[str] = None
    emotion: Optional[float] = Field(None, ge=0, le=10)
    pacing: Optional[float] = Field(None, ge=0, le=10)
    acting: Optional[float] = Field(None, ge=0, le=10)
    cinematography: Optional[float] = Field(None, ge=0, le=10)
    soundtrack: Optional[float] = Field(None, ge=0, le=10)
    story: Optional[float] = Field(None, ge=0, le=10)
    watch_dates: list[str] = []
    cast_info: list[dict] = []
    directors_info: list[dict] = []
    writers_info: list[dict] = []
    ai_recommendation: Optional[str] = None
    ai_related_movies: list[str] = []
    custom_backdrop_url: Optional[str] = None


class ReviewUpdate(BaseModel):
    review_text: Optional[str] = None
    review_font: Optional[str] = None
    spotify_track_id: Optional[str] = None
    spotify_track_name: Optional[str] = None
    spotify_artist_name: Optional[str] = None
    emotion: Optional[float] = Field(None, ge=0, le=10)
    pacing: Optional[float] = Field(None, ge=0, le=10)
    acting: Optional[float] = Field(None, ge=0, le=10)
    cinematography: Optional[float] = Field(None, ge=0, le=10)
    soundtrack: Optional[float] = Field(None, ge=0, le=10)
    story: Optional[float] = Field(None, ge=0, le=10)
    ai_recommendation: Optional[str] = None
    ai_related_movies: list[str] = []
    custom_backdrop_url: Optional[str] = None
    cast_info: list[dict] = []
    directors_info: list[dict] = []
    writers_info: list[dict] = []
    watch_dates: Optional[list[str]] = None


class MovieInReview(BaseModel):
    tmdb_id: int
    title: str
    poster_path: Optional[str] = None
    backdrop_path: Optional[str] = None
    runtime: Optional[int] = None
    release_date: Optional[str] = None
    overview: Optional[str] = None
    genres: list[GenreOut] = []
    color_palette: Optional[list[str]] = None


class ReviewResponse(BaseModel):
    id: int
    movie: MovieInReview
    review_text: Optional[str] = None
    review_font: Optional[str] = None
    spotify_track_id: Optional[str] = None
    spotify_track_name: Optional[str] = None
    spotify_artist_name: Optional[str] = None
    emotion: Optional[float] = None
    pacing: Optional[float] = None
    acting: Optional[float] = None
    cinematography: Optional[float] = None
    soundtrack: Optional[float] = None
    story: Optional[float] = None
    entertainment_score: Optional[float] = None
    cinematic_score: Optional[float] = None
    total_score: Optional[float] = None
    watch_dates: list[str] = []
    watch_count: int = 0
    is_deleted: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    cast_info: list[dict] = []
    directors_info: list[dict] = []
    writers_info: list[dict] = []
    ai_recommendation: Optional[str] = None
    ai_related_movies: list[str] = []
    custom_backdrop_url: Optional[str] = None


# ---------------------------------------------------------------------------
# Watch History
# ---------------------------------------------------------------------------

class WatchDateAdd(BaseModel):
    watched_date: str


# ---------------------------------------------------------------------------
# AI
# ---------------------------------------------------------------------------

class AIScores(BaseModel):
    emotion: float = Field(..., ge=0, le=10)
    pacing: float = Field(..., ge=0, le=10)
    acting: float = Field(..., ge=0, le=10)
    cinematography: float = Field(..., ge=0, le=10)
    soundtrack: float = Field(..., ge=0, le=10)
    story: float = Field(..., ge=0, le=10)
    recommendation: Optional[str] = None
    related_movies: list[str] = []


# ---------------------------------------------------------------------------
# Spotify
# ---------------------------------------------------------------------------

class SpotifyTrack(BaseModel):
    track_id: str
    name: str
    artist: str
    album_art_url: Optional[str] = None
    preview_url: Optional[str] = None
