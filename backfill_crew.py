import asyncio
import json
from database import get_db
from services import tmdb

async def main():
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT r.id, m.tmdb_id FROM reviews r JOIN movies m ON r.movie_id = m.id")
            rows = cur.fetchall()
            print(f'Found {len(rows)} reviews to backfill')
            
            for row in rows:
                rev_id, tmdb_id = row
                print(f'Fetching tmdb_id {tmdb_id} for review {rev_id}')
                try:
                    data = await tmdb.get_movie_details(tmdb_id)
                    directors = json.dumps(data.get('directors', []))
                    writers = json.dumps(data.get('writers', []))
                    cast_info = json.dumps(data.get('cast', []))
                    
                    cur.execute(
                        "UPDATE reviews SET directors_info = %s, writers_info = %s, cast_info = %s WHERE id = %s",
                        (directors, writers, cast_info, rev_id)
                    )
                    conn.commit()
                    print(f'Updated review {rev_id}')
                except Exception as e:
                    print(f'Error updating review {rev_id}: {e}')
                    conn.rollback()
    finally:
        try:
            next(db_gen, None)
        except StopIteration:
            pass

if __name__ == '__main__':
    asyncio.run(main())
