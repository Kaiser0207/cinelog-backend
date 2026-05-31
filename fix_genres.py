import asyncio
from database import get_db

TMDB_GENRE_TW_MAP = {
    28: "動作", 12: "冒險", 16: "動畫", 35: "喜劇", 80: "犯罪",
    99: "紀錄", 18: "劇情", 10751: "家庭", 14: "奇幻", 36: "歷史",
    27: "恐怖", 10402: "音樂", 9648: "懸疑", 10749: "愛情", 878: "科幻",
    10770: "電視電影", 53: "驚悚", 10752: "戰爭", 37: "西部"
}

def main():
    db_gen = get_db()
    conn = next(db_gen)
    try:
        with conn.cursor() as cur:
            for tmdb_id, tw_name in TMDB_GENRE_TW_MAP.items():
                cur.execute(
                    "UPDATE genres SET name = %s WHERE tmdb_genre_id = %s",
                    (tw_name, tmdb_id)
                )
            conn.commit()
            print("Successfully updated all genres to Traditional Chinese!")
    finally:
        try:
            next(db_gen, None)
        except StopIteration:
            pass

if __name__ == '__main__':
    main()
