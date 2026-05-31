import json
import psycopg2.extras
from database import get_db
from services.color_analytics import extract_palette_from_url

TMDB_IMG_BASE = "https://image.tmdb.org/t/p/"

def run():
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
            cur.execute("SELECT tmdb_id, backdrop_path, color_palette FROM movies")
            rows = cur.fetchall()
            for row in rows:
                if row["backdrop_path"]:
                    tmdb_id = row["tmdb_id"]
                    url = f"{TMDB_IMG_BASE}w780{row['backdrop_path']}"
                    print(f"Extracting for {tmdb_id} from {url}...")
                    try:
                        colors = extract_palette_from_url(url)
                        print(f"Colors: {colors}")
                        if colors:
                            cur.execute("UPDATE movies SET color_palette = %s WHERE tmdb_id = %s", (json.dumps(colors), tmdb_id))
                            conn.commit()
                    except Exception as e:
                        print("Error:", e)
            print("Done!")
    except Exception as e:
        print("Fatal error:", e)
    finally:
        try:
            next(db_gen, None)
        except StopIteration:
            pass

if __name__ == '__main__':
    run()
