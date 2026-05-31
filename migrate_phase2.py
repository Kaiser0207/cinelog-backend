import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")

conn = psycopg2.connect(DATABASE_URL)
cur = conn.cursor()

# TASK 1-1
cur.execute('''
ALTER TABLE movies
ADD COLUMN IF NOT EXISTS color_palette JSONB DEFAULT NULL;
''')
cur.execute('''
COMMENT ON COLUMN movies.color_palette IS
  'Top 5 dominant hex colors extracted from TMDB backdrop. NULL if not yet extracted or extraction failed.';
''')

# TASK 1-2
cur.execute('''
CREATE TABLE IF NOT EXISTS ai_usage_logs (
  id            BIGSERIAL PRIMARY KEY,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  feature       TEXT NOT NULL,
  query_preview TEXT,
  prompt_tokens INT NOT NULL DEFAULT 0,
  completion_tokens INT NOT NULL DEFAULT 0,
  total_tokens  INT NOT NULL DEFAULT 0,
  model         TEXT NOT NULL,
  success       BOOLEAN NOT NULL DEFAULT TRUE,
  error_message TEXT
);
''')

conn.commit()
cur.close()
conn.close()
print('Migration successful')
