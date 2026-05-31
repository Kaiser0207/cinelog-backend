import asyncio, json
from services.tmdb import get_movie_details

async def main():
    data = await get_movie_details(274870)
    with open('test.json', 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

asyncio.run(main())
