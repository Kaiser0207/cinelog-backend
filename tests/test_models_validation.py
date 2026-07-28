import pytest
from pydantic import ValidationError

from models import (
    ReactionCreate,
    ReviewCreate,
    SuggestionCreate,
    SuggestionStatusUpdate,
    WatchDateAdd,
)


def test_input_models_reject_oversized_or_malformed_values():
    with pytest.raises(ValidationError):
        ReviewCreate(tmdb_id=1, review_text="x" * 100001)
    with pytest.raises(ValidationError):
        ReactionCreate(emoji="😍", client_id="x" * 65)
    with pytest.raises(ValidationError):
        SuggestionCreate(title="Film", media_type="game")
    with pytest.raises(ValidationError):
        WatchDateAdd(watched_date="2026-99-99")
    with pytest.raises(ValidationError):
        SuggestionStatusUpdate(status="archived")


def test_input_list_defaults_are_not_shared():
    first = ReviewCreate(tmdb_id=1)
    second = ReviewCreate(tmdb_id=2)
    first.ai_related_movies.append("Film")
    assert second.ai_related_movies == []
