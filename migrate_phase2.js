const { Client } = require('pg');
require('dotenv').config();

async function main() {
    const client = new Client({ connectionString: process.env.DATABASE_URL });
    await client.connect();
    
    try {
        console.log('Running Task 1-1: Add color_palette to movies');
        await client.query(`
            ALTER TABLE movies ADD COLUMN IF NOT EXISTS color_palette JSONB DEFAULT NULL;
        `);
        await client.query(`
            COMMENT ON COLUMN movies.color_palette IS 'Top 5 dominant hex colors extracted from TMDB backdrop. NULL if not yet extracted or extraction failed.';
        `);
        
        console.log('Running Task 1-2: Create ai_usage_logs table');
        await client.query(`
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
        `);
        console.log('Migration successful!');
    } catch (e) {
        console.error('Migration failed:', e);
    } finally {
        await client.end();
    }
}
main();
