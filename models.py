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
    # 'movie' | 'tv'. is_anime = Animation genre + Japanese origin.
    media_type: str = "movie"
    is_anime: bool = False


class GenreOut(BaseModel):
    id: int
    name: str


class SeasonOut(BaseModel):
    season_number: int
    name: Optional[str] = None
    episode_count: int = 0
    air_date: Optional[str] = None
    poster_path: Optional[str] = None
    overview: Optional[str] = None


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
    # TV / anime support
    media_type: str = "movie"
    is_anime: bool = False
    number_of_seasons: Optional[int] = None
    number_of_episodes: Optional[int] = None
    seasons: list[SeasonOut] = []


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------

class EpisodeScore(BaseModel):
    season_number: int
    episode_number: int
    score: Optional[float] = Field(None, ge=0, le=10)
    note: Optional[str] = None


class SeasonReview(BaseModel):
    """Per-season block for series/anime: its own write-up + soundtrack."""
    season_number: int
    review_text: Optional[str] = None
    spotify_track_id: Optional[str] = None
    spotify_track_name: Optional[str] = None
    spotify_artist_name: Optional[str] = None


class ReviewCreate(BaseModel):
    tmdb_id: int
    media_type: Optional[str] = "movie"  # 'movie' | 'tv'
    # Series/anime use a single overall score instead of the 6 movie dimensions.
    overall_score: Optional[float] = Field(None, ge=0, le=10)
    season_reviews: list[SeasonReview] = []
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
    episode_scores: list[EpisodeScore] = []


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
    episode_scores: Optional[list[EpisodeScore]] = None
    overall_score: Optional[float] = Field(None, ge=0, le=10)
    season_reviews: Optional[list[SeasonReview]] = None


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
    media_type: str = "movie"
    is_anime: bool = False
    number_of_seasons: Optional[int] = None
    number_of_episodes: Optional[int] = None
    seasons: list[SeasonOut] = []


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
    episode_scores: list[dict] = []
    overall_score: Optional[float] = None
    season_reviews: list[dict] = []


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


# ---------------------------------------------------------------------------
# Suggestions (visitor "推薦箱" — visitors recommend a title for Kaiser)
# ---------------------------------------------------------------------------

class SuggestionCreate(BaseModel):
    title: str
    tmdb_id: Optional[int] = None
    media_type: Optional[str] = "movie"  # 'movie' | 'tv'
    poster_path: Optional[str] = None
    note: Optional[str] = None
    submitter_name: Optional[str] = None


class SuggestionResponse(BaseModel):
    id: int
    title: str
    tmdb_id: Optional[int] = None
    media_type: str = "movie"
    poster_path: Optional[str] = None
    note: Optional[str] = None
    submitter_name: Optional[str] = None
    status: str = "new"  # 'new' | 'adopted' | 'dismissed'
    created_at: Optional[datetime] = None


class SuggestionStatusUpdate(BaseModel):
    status: str  # 'new' | 'adopted' | 'dismissed'


# ---------------------------------------------------------------------------
# Reactions (emoji reactions on a review — anonymous, one per visitor/review)
# ---------------------------------------------------------------------------

class ReactionCreate(BaseModel):
    emoji: str
    client_id: str


class ReactionSummary(BaseModel):
    counts: dict[str, int] = {}
    total: int = 0
    your_reaction: Optional[str] = None
