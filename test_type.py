import psycopg2, os
from dotenv import load_dotenv
load_dotenv()
conn = psycopg2.connect(os.getenv('DATABASE_URL'))
cur = conn.cursor()
cur.execute("SELECT pg_typeof(color_palette) FROM movies LIMIT 1")
print(cur.fetchone())
