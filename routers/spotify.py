from fastapi import APIRouter, Query as QueryParam

from services import spotify as spotify_service

router = APIRouter(prefix="/api/spotify", tags=["spotify"])


@router.get("/search")
async def search_tracks(query: str = QueryParam(..., min_length=1)):
    """Search Spotify for tracks matching the query."""
    results = await spotify_service.search_tracks(query)
    return results
