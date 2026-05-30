const TMDB_API_KEY = "18be9677db67b905cead562660a53304";
async function getMovieDetails(tmdbId) {
    const url = `https://api.themoviedb.org/3/movie/${tmdbId}?api_key=${TMDB_API_KEY}&language=zh-TW&append_to_response=translations`;
    const res = await fetch(url);
    const data = await res.json();

    const asian_langs = new Set(["zh", "ja", "ko", "th", "hi", "vi", "ms", "id"]);
    const original_lang = data.original_language;
    
    let final_title = data.title || "";
    if (!asian_langs.has(original_lang)) {
        for (const t of (data.translations?.translations || [])) {
            if (t.iso_639_1 === "en") {
                const en_title = t.data?.title || "";
                if (en_title) {
                    final_title = en_title;
                }
                break;
            }
        }
        if (final_title === data.title && data.original_title) {
            final_title = data.original_title;
        }
    }
    console.log(`[${original_lang}] TMDB ID ${tmdbId}: Final Title -> ${final_title}`);
}

async function run() {
    await getMovieDetails(274479); // The Lobster
    await getMovieDetails(1266872); // The Backrooms (Kane Parsons)
}
run();
