import asyncio
import os
import sys

# Ensure backend directory is in path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import get_db
from routers.movies import _upsert_movie_and_genres
from services import tmdb as tmdb_service

async def main():
    print("Fetching existing movies from database...")
    db_gen = get_db()
    conn = next(db_gen)
    movies_to_update = []
    
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, tmdb_id, title FROM movies")
            movies_to_update = cur.fetchall()
            print(f"Found {len(movies_to_update)} movies to update.")
    finally:
        try:
            next(db_gen, None)
        except Exception:
            pass

    for db_id, tmdb_id, title in movies_to_update:
        print(f"Updating: {title} (TMDB ID: {tmdb_id})...")
        try:
            details = await tmdb_service.get_movie_details(tmdb_id)
            # This uses the new logic from tmdb.py that fetches zh-TW
            _upsert_movie_and_genres(details)
            print(f"  -> Success: {details.get('title')}")
            await asyncio.sleep(0.5) # Avoid rate limits
        except Exception as e:
            print(f"  -> Failed to update {title}: {e}")

    print("Done!")

if __name__ == "__main__":
    asyncio.run(main())
