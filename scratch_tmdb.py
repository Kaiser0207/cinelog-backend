import asyncio
from services.tmdb import get_movie_details

async def test():
    res = await get_movie_details(1111622) # Backrooms
    print("Backrooms Title:", res.get('title'))
    print("Backrooms Original:", res.get('original_title'))
    print("Backrooms Overview:", res.get('overview'))
    
asyncio.run(test())
