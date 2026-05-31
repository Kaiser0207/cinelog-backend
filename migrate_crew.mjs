import 'dotenv/config';
import fetch from 'node-fetch';
import pg from 'pg';
const { Pool } = pg;

const TMDB_API_KEY = process.env.TMDB_API_KEY;
const DATABASE_URL = process.env.DATABASE_URL;

const pool = new Pool({
  connectionString: DATABASE_URL,
});

async function migrate() {
  try {
    const client = await pool.connect();
    
    // Find reviews missing directors or writers
    const result = await client.query(`
      SELECT r.id, m.tmdb_id 
      FROM reviews r 
      JOIN movies m ON r.movie_id = m.id 
      WHERE r.directors_info IS NULL OR r.directors_info::text = '[]' OR r.writers_info IS NULL OR r.writers_info::text = '[]'
    `);
    
    const reviews = result.rows;
    console.log(`Found ${reviews.length} reviews to migrate.`);
    
    let count = 0;
    for (const row of reviews) {
      console.log(`Fetching TMDB info for movie ${row.tmdb_id} (Review ${row.id})...`);
      
      const res = await fetch(`https://api.themoviedb.org/3/movie/${row.tmdb_id}?api_key=${TMDB_API_KEY}&append_to_response=credits&language=zh-TW`);
      if (!res.ok) {
        console.error(`Failed to fetch TMDB data for ${row.tmdb_id}`);
        continue;
      }
      
      const data = await res.json();
      const crew_data = (data.credits && data.credits.crew) ? data.credits.crew : [];
      
      const directors = crew_data
        .filter(c => c.job === 'Director')
        .map(c => ({ id: c.id, name: c.name }));
        
      const writers = crew_data
        .filter(c => c.job === 'Screenplay' || c.job === 'Writer' || c.job === 'Story')
        .map(c => ({ id: c.id, name: c.name }));
        
      await client.query(
        "UPDATE reviews SET directors_info = $1, writers_info = $2 WHERE id = $3",
        [JSON.stringify(directors), JSON.stringify(writers), row.id]
      );
      
      count++;
      console.log(`Updated Review ${row.id}`);
      
      // sleep 200ms to avoid rate limits
      await new Promise(r => setTimeout(r, 200));
    }
    
    console.log(`Successfully migrated ${count} reviews.`);
    client.release();
  } catch (err) {
    console.error('Error during migration:', err);
  } finally {
    await pool.end();
  }
}

migrate();
