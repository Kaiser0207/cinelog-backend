from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator


RelatedTitle = Annotated[str, Field(max_length=300)]

_HEX_COLOUR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_APPLE_HOST_SUFFIXES = (".itunes.apple.com", ".mzstatic.com", "music.apple.com")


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
    genre_ids: list[int] = Field(default_factory=list)
    backdrops: list[str] = Field(default_factory=list)
    cast: list[dict] = Field(default_factory=list)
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
    genres: list[GenreOut] = Field(default_factory=list)
    backdrops: list[str] = Field(default_factory=list)
    cast: list[dict] = Field(default_factory=list)
    directors: list[dict] = Field(default_factory=list)
    writers: list[dict] = Field(default_factory=list)
    color_palette: Optional[list[str]] = None
    # TV / anime support
    media_type: str = "movie"
    is_anime: bool = False
    number_of_seasons: Optional[int] = None
    number_of_episodes: Optional[int] = None
    seasons: list[SeasonOut] = Field(default_factory=list)
    # Stored alongside ``title`` so the interface can show either language.
    title_zh: Optional[str] = None
    title_en: Optional[str] = None
    original_title: Optional[str] = None


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------

class PreviewTrack(BaseModel):
    """A 30-second iTunes preview attached to a review."""
    url: str = Field(max_length=2048)
    itunes_id: Optional[int] = Field(None, gt=0)
    name: Optional[str] = Field(None, max_length=500)
    artist: Optional[str] = Field(None, max_length=500)
    album: Optional[str] = Field(None, max_length=500)
    apple_url: Optional[str] = Field(None, max_length=2048)
    artwork: Optional[str] = Field(None, max_length=2048)

    @field_validator("url", "apple_url", "artwork")
    @classmethod
    def _apple_https_url(cls, value: Optional[str]) -> Optional[str]:
        # The server later requests the preview URL itself, so it must not be
        # possible to store an address that points anywhere else.
        if value is None:
            return value
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or parts.username or parts.password or not host.endswith(_APPLE_HOST_SUFFIXES):
            raise ValueError("must be an https URL on an Apple media host")
        return value


def _hex_colour(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not _HEX_COLOUR_RE.match(value):
        raise ValueError("must be a #rrggbb colour")
    return value.lower()


class EpisodeScore(BaseModel):
    season_number: int = Field(ge=0)
    episode_number: int = Field(ge=1)
    score: Optional[float] = Field(None, ge=0, le=10)
    note: Optional[str] = Field(None, max_length=5000)


class SeasonReview(BaseModel):
    """Per-season block for series/anime: its own write-up + soundtrack."""
    season_number: int = Field(ge=0)
    review_text: Optional[str] = Field(None, max_length=100000)
    spotify_track_id: Optional[str] = Field(None, max_length=300)
    spotify_track_name: Optional[str] = Field(None, max_length=500)
    spotify_artist_name: Optional[str] = Field(None, max_length=500)


class ReviewCreate(BaseModel):
    tmdb_id: int = Field(gt=0)
    media_type: Literal["movie", "tv"] = "movie"
    # Series/anime use a single overall score instead of the 6 movie dimensions.
    overall_score: Optional[float] = Field(None, ge=0, le=10)
    season_reviews: list[SeasonReview] = Field(default_factory=list, max_length=100)
    review_text: Optional[str] = Field(None, max_length=100000)
    review_font: Optional[str] = Field("Outfit", max_length=100)
    spotify_track_id: Optional[str] = Field(None, max_length=300)
    spotify_track_name: Optional[str] = Field(None, max_length=500)
    spotify_artist_name: Optional[str] = Field(None, max_length=500)
    emotion: Optional[float] = Field(None, ge=0, le=10)
    pacing: Optional[float] = Field(None, ge=0, le=10)
    acting: Optional[float] = Field(None, ge=0, le=10)
    cinematography: Optional[float] = Field(None, ge=0, le=10)
    soundtrack: Optional[float] = Field(None, ge=0, le=10)
    story: Optional[float] = Field(None, ge=0, le=10)
    watch_dates: list[date] = Field(default_factory=list, max_length=100)
    cast_info: list[dict] = Field(default_factory=list, max_length=100)
    directors_info: list[dict] = Field(default_factory=list, max_length=50)
    writers_info: list[dict] = Field(default_factory=list, max_length=50)
    ai_recommendation: Optional[str] = Field(None, max_length=20000)
    ai_related_movies: list[RelatedTitle] = Field(default_factory=list, max_length=20)
    custom_backdrop_url: Optional[str] = Field(None, max_length=2048)
    episode_scores: list[EpisodeScore] = Field(default_factory=list, max_length=5000)
    # Hand-picked main colour; must be one of the film's swatches.
    color_override: Optional[str] = None
    preview: Optional[PreviewTrack] = None

    _check_colour = field_validator("color_override")(_hex_colour)


class ReviewUpdate(BaseModel):
    review_text: Optional[str] = Field(None, max_length=100000)
    review_font: Optional[str] = Field(None, max_length=100)
    spotify_track_id: Optional[str] = Field(None, max_length=300)
    spotify_track_name: Optional[str] = Field(None, max_length=500)
    spotify_artist_name: Optional[str] = Field(None, max_length=500)
    emotion: Optional[float] = Field(None, ge=0, le=10)
    pacing: Optional[float] = Field(None, ge=0, le=10)
    acting: Optional[float] = Field(None, ge=0, le=10)
    cinematography: Optional[float] = Field(None, ge=0, le=10)
    soundtrack: Optional[float] = Field(None, ge=0, le=10)
    story: Optional[float] = Field(None, ge=0, le=10)
    ai_recommendation: Optional[str] = Field(None, max_length=20000)
    ai_related_movies: list[RelatedTitle] = Field(default_factory=list, max_length=20)
    custom_backdrop_url: Optional[str] = Field(None, max_length=2048)
    cast_info: list[dict] = Field(default_factory=list, max_length=100)
    directors_info: list[dict] = Field(default_factory=list, max_length=50)
    writers_info: list[dict] = Field(default_factory=list, max_length=50)
    watch_dates: Optional[list[date]] = Field(None, max_length=100)
    episode_scores: Optional[list[EpisodeScore]] = Field(None, max_length=5000)
    # overall_score, color_override and preview distinguish "omitted" (leave the
    # stored value) from an explicit null (clear it) via model_fields_set.
    overall_score: Optional[float] = Field(None, ge=0, le=10)
    season_reviews: Optional[list[SeasonReview]] = Field(None, max_length=100)
    color_override: Optional[str] = None
    preview: Optional[PreviewTrack] = None

    _check_colour = field_validator("color_override")(_hex_colour)


class LogEntry(BaseModel):
    """Quick diary entry: which title, which day, optionally a score and colour.

    A series entry also says which episodes that day covered: one season and
    an unbroken run ``episode_from``..``episode_to`` (the same number for one
    episode). A film entry carries none of the three.
    """
    tmdb_id: int = Field(gt=0)
    watched_date: date
    overall_score: Optional[float] = Field(None, ge=0, le=10)
    color_override: Optional[str] = None
    media_type: Literal["movie", "tv"] = "movie"
    # Season 0 is what TMDB calls the specials.
    season: Optional[int] = Field(None, ge=0, le=200)
    episode_from: Optional[int] = Field(None, ge=1, le=5000)
    episode_to: Optional[int] = Field(None, ge=1, le=5000)

    _check_colour = field_validator("color_override")(_hex_colour)

    @model_validator(mode="after")
    def _check_episodes(self):
        episodes = (self.season, self.episode_from, self.episode_to)
        if self.media_type == "movie":
            if any(value is not None for value in episodes):
                raise ValueError("season and episodes only apply to a series")
            return self
        if any(value is None for value in episodes):
            raise ValueError("a series entry needs season, episode_from and episode_to")
        if self.episode_from > self.episode_to:
            raise ValueError("episode_from must not be after episode_to")
        return self


class DraftBody(BaseModel):
    payload: dict[str, Any]


class MovieInReview(BaseModel):
    tmdb_id: int
    title: str
    poster_path: Optional[str] = None
    backdrop_path: Optional[str] = None
    runtime: Optional[int] = None
    release_date: Optional[str] = None
    overview: Optional[str] = None
    genres: list[GenreOut] = Field(default_factory=list)
    color_palette: Optional[list[str]] = None
    media_type: str = "movie"
    is_anime: bool = False
    number_of_seasons: Optional[int] = None
    number_of_episodes: Optional[int] = None
    seasons: list[SeasonOut] = Field(default_factory=list)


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
    watch_dates: list[str] = Field(default_factory=list)
    watch_count: int = 0
    # One per watch_history row, with its id and (for a series) the episodes.
    watch_entries: list[dict[str, Any]] = Field(default_factory=list)
    is_deleted: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    cast_info: list[dict] = Field(default_factory=list)
    directors_info: list[dict] = Field(default_factory=list)
    writers_info: list[dict] = Field(default_factory=list)
    ai_recommendation: Optional[str] = None
    ai_related_movies: list[str] = Field(default_factory=list)
    custom_backdrop_url: Optional[str] = None
    episode_scores: list[dict] = Field(default_factory=list)
    overall_score: Optional[float] = None
    season_reviews: list[dict] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Watch History
# ---------------------------------------------------------------------------

class WatchDateAdd(BaseModel):
    watched_date: date


class WatchEdit(BaseModel):
    """One watch record as it should read after an edit.

    A film's record is only its day. A series' record may also say which
    episodes that day covered: one season and an unbroken run, all three
    fields together or none of them.
    """
    watched_date: date
    # Season 0 is what TMDB calls the specials.
    season: Optional[int] = Field(None, ge=0, le=200)
    episode_from: Optional[int] = Field(None, ge=1, le=5000)
    episode_to: Optional[int] = Field(None, ge=1, le=5000)

    @model_validator(mode="after")
    def _check_episodes(self):
        episodes = (self.season, self.episode_from, self.episode_to)
        if all(value is None for value in episodes):
            return self
        if any(value is None for value in episodes):
            raise ValueError("season, episode_from and episode_to go together")
        if self.episode_from > self.episode_to:
            raise ValueError("episode_from must not be after episode_to")
        return self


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
    recommendation: Optional[str] = Field(None, max_length=20000)
    related_movies: list[RelatedTitle] = Field(default_factory=list, max_length=20)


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
    title: str = Field(min_length=1, max_length=300)
    tmdb_id: Optional[int] = Field(None, gt=0)
    media_type: Literal["movie", "tv"] = "movie"
    poster_path: Optional[str] = Field(None, max_length=2048)
    note: Optional[str] = Field(None, max_length=1000)
    submitter_name: Optional[str] = Field(None, max_length=60)
    # True only when the form told the visitor that an adopted suggestion
    # shows their name and note on the public watchlist.
    public_credit: bool = False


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
    status: Literal["new", "adopted", "dismissed"]


# ---------------------------------------------------------------------------
# Watchlist (titles to watch, not logged yet)
# ---------------------------------------------------------------------------

WatchlistNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]


class WatchlistCreate(BaseModel):
    tmdb_id: int = Field(gt=0)
    media_type: Literal["movie", "tv"]
    note: Optional[WatchlistNote] = None


class WatchlistNoteUpdate(BaseModel):
    # Required so an empty body cannot clear the note by accident; an explicit
    # null or empty string is how it is cleared.
    note: Optional[WatchlistNote]


# ---------------------------------------------------------------------------
# Lists (named, ordered picks: reviews, and titles that are not logged)
# ---------------------------------------------------------------------------

# Lengths are checked after the surrounding whitespace is removed.
ListTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
ListDescription = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
ListItemNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class ListCreate(BaseModel):
    title: ListTitle
    description: ListDescription = ""


class ListItemIn(BaseModel):
    """One place on a list: a review from the library (``review_id``), or a
    title that is not logged (``tmdb_id`` with its ``media_type``)."""
    review_id: Optional[int] = Field(None, gt=0)
    tmdb_id: Optional[int] = Field(None, gt=0)
    media_type: Optional[Literal["movie", "tv"]] = None
    note: ListItemNote = ""

    @model_validator(mode="after")
    def _check_kind(self):
        if (self.review_id is None) == (self.tmdb_id is None):
            raise ValueError("an item is a review_id or a tmdb_id, not both and not neither")
        if (self.tmdb_id is None) != (self.media_type is None):
            raise ValueError("a title needs its media_type, and only a title has one")
        return self


class ListOrder(BaseModel):
    """Every list's id, in the order the lists should be shown."""
    ids: list[int] = Field(max_length=500)

    @model_validator(mode="after")
    def _check_unique_ids(self):
        if len(self.ids) != len(set(self.ids)):
            raise ValueError("a list can appear in the order only once")
        return self


class ListReplace(BaseModel):
    """A whole list as it should read after the save.

    ``description`` and ``items`` have no default: this replaces everything,
    so a body that left one out would silently empty it.
    """
    title: ListTitle
    description: ListDescription
    items: list[ListItemIn] = Field(max_length=200)
    # Sent by an editor that shows titles which are not logged. One that does
    # not know them would leave them out of what it sends, so a list holding
    # any refuses its save rather than drop them.
    with_titles: bool = False

    @model_validator(mode="after")
    def _check_unique_items(self):
        ids = [item.review_id for item in self.items if item.review_id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("a review can appear in a list only once")
        titles = [(item.tmdb_id, item.media_type) for item in self.items if item.tmdb_id is not None]
        if len(titles) != len(set(titles)):
            raise ValueError("a title can appear in a list only once")
        return self


# ---------------------------------------------------------------------------
# Reactions (emoji reactions on a review — anonymous, one per visitor/review)
# ---------------------------------------------------------------------------

class ReactionCreate(BaseModel):
    emoji: str = Field(min_length=1, max_length=16)
    client_id: str = Field(min_length=1, max_length=64)


class ReactionSummary(BaseModel):
    counts: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    your_reaction: Optional[str] = None
