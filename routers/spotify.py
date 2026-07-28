from fastapi import APIRouter, HTTPException, Request, Query as QueryParam

from services import spotify as spotify_service
from ratelimit import check_global_rate_limit, check_rate_limit, client_ip

router = APIRouter(prefix="/api/spotify", tags=["spotify"])


@router.get("/search")
async def search_tracks(
    request: Request,
    query: str = QueryParam(..., min_length=2, max_length=100),
):
    """Search Spotify for tracks matching the query."""
    if not check_rate_limit(
        client_ip(request), scope="spotify_search", max_requests=30, window=60
    ) or not check_global_rate_limit(
        scope="spotify_search", max_requests=500, window=60
    ):
        raise HTTPException(status_code=429, detail="Spotify search limit reached; try again shortly")
    results = await spotify_service.search_tracks(query.strip())
    return results
