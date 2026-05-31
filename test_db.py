import psycopg2, os
from dotenv import load_dotenv
load_dotenv()
conn = psycopg2.connect(os.getenv('DATABASE_URL'))
cur = conn.cursor()
cur.execute('SELECT tmdb_id, title, color_palette FROM movies LIMIT 5')
print(cur.fetchall())
