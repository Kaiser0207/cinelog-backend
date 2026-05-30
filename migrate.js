const { Client } = require('pg');
const dotenv = require('dotenv');
// Using dynamic import for node-fetch since it's ESM in v3, or use built-in fetch if Node >= 18
dotenv.config();

const TMDB_API_KEY = process.env.TMDB_API_KEY;

async function getMovieDetails(tmdbId) {
    const url = `https://api.themoviedb.org/3/movie/${tmdbId}?api_key=${TMDB_API_KEY}&language=zh-TW&append_to_response=translations,credits`;
    const res = await fetch(url);
    const data = await res.json();
    return data;
}

async function main() {
    const client = new Client({
        connectionString: process.env.DATABASE_URL
    });
    
    await client.connect();
    
    try {
        const res = await client.query('SELECT id, tmdb_id, title FROM movies');
        const movies = res.rows;
        
        console.log(`Found ${movies.length} movies to update...`);
        
        for (const movie of movies) {
            console.log(`Updating ${movie.title} (${movie.tmdb_id})...`);
            try {
                const details = await getMovieDetails(movie.tmdb_id);
                
                // Fallback logic for overview
                let finalOverview = details.overview || '';
                if (!finalOverview && details.translations && details.translations.translations) {
                    const enTranslation = details.translations.translations.find(t => t.iso_639_1 === 'en');
                    if (enTranslation && enTranslation.data.overview) {
                        finalOverview = enTranslation.data.overview;
                    }
                }
                
                const runtime = details.runtime || 0;
                
                await client.query(
                    'UPDATE movies SET overview = $1, runtime = $2 WHERE id = $3',
                    [finalOverview, runtime, movie.id]
                );
                
                // Update genres
                if (details.genres && details.genres.length > 0) {
                    await client.query('DELETE FROM movie_genres WHERE movie_id = $1', [movie.id]);
                    for (const genre of details.genres) {
                        await client.query(
                            'INSERT INTO genres (id, name) VALUES ($1, $2) ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name',
                            [genre.id, genre.name]
                        );
                        await client.query(
                            'INSERT INTO movie_genres (movie_id, genre_id) VALUES ($1, $2) ON CONFLICT DO NOTHING',
                            [movie.id, genre.id]
                        );
                    }
                }
                
                console.log(`  -> Success!`);
                await new Promise(resolve => setTimeout(resolve, 500));
            } catch (err) {
                console.error(`  -> Failed: ${err.message}`);
            }
        }
        
    } finally {
        await client.end();
    }
}

main().catch(console.error);
