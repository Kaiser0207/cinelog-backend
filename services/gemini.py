import os
import math
import json
import logging
import asyncio

from dotenv import load_dotenv
from fastapi import HTTPException
from google import genai
from google.genai import types

from models import AIScores
import database as db

logger = logging.getLogger(__name__)

load_dotenv()

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    """Create the Gemini client only when an AI feature is actually used."""
    global _client
    if _client is None:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        _client = genai.Client(api_key=api_key)
    return _client

SYSTEM_PROMPT = (
    "You are a professional film critic with an edgy, modern, and cinematic perspective.\n"
    "The user will provide a movie review text.\n"
    "Your task:\n"
    "1. Rate 'Emotion', 'Pacing', 'Acting', 'Cinematography', 'Soundtrack', and 'Story' (story/screenplay: plot structure, character development, dialogue, themes) on a scale of 0 to 10 (use one decimal place, e.g. 7.3, 8.0).\n"
    "2. Write a short, punchy 'recommendation' (1-3 sentences in Traditional Chinese 繁體中文) that evaluates the movie's commercial appeal vs artistic merit.\n"
    "3. Include a 'related_movies' array containing 2-3 strings of similar movie titles (in Traditional Chinese 繁體中文) that the user might enjoy based on this film's vibe.\n"
    "\n"
    "You MUST return ONLY a valid JSON object matching this schema:\n"
    "{\n"
    "    \"emotion\": float,\n"
    "    \"pacing\": float,\n"
    "    \"acting\": float,\n"
    "    \"cinematography\": float,\n"
    "    \"soundtrack\": float,\n"
    "    \"story\": float,\n"
    "    \"recommendation\": \"string\",\n"
    "    \"related_movies\": [\"string\", \"string\"]\n"
    "}"
)


def _round_tenth(value: float) -> float:
    """Round a value to the nearest tenth using conventional half-up rounding."""
    return math.floor(value * 10 + 0.5) / 10


async def _call_gemini_with_logging(
    prompt: str,
    feature: str,
    query_preview: str = "",
    config: types.GenerateContentConfig | None = None,
    model: str = "gemini-2.0-flash"
) -> tuple[str, dict]:
    """
    統一的 Gemini 呼叫入口，自動記錄 token 用量到 ai_usage_logs 表。
    回傳 (response_text, usage_dict)
    """
    success = True
    error_msg = None
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    try:
        response = await _get_client().aio.models.generate_content(
            model=model,
            contents=prompt,
            config=config,
        )

        if hasattr(response, "usage_metadata") and response.usage_metadata:
            usage["prompt_tokens"]     = response.usage_metadata.prompt_token_count or 0
            usage["completion_tokens"] = response.usage_metadata.candidates_token_count or 0
            usage["total_tokens"]      = response.usage_metadata.total_token_count or 0

        return response.text, usage

    except Exception as exc:
        success = False
        # Persist only the exception class; provider responses may contain
        # request details that do not belong in the database.
        error_msg = type(exc).__name__
        logger.exception("Gemini call failed feature=%s", feature)
        raise

    finally:
        asyncio.create_task(
            db.insert_ai_usage_log(
                feature=feature,
                query_preview=query_preview,
                model=model,
                success=success,
                error_message=error_msg,
                **usage
            )
        )


async def predict_scores(review_text: str) -> AIScores:
    """Use Gemini 2.0 Flash to predict review scores from text."""
    try:
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=AIScores,
        )
        response_text, usage = await _call_gemini_with_logging(
            prompt=review_text,
            feature="ai_scores",
            query_preview=review_text[:100],
            config=config
        )

        raw = json.loads(response_text)

        scores = AIScores(
            emotion=_round_tenth(raw["emotion"]),
            pacing=_round_tenth(raw["pacing"]),
            acting=_round_tenth(raw["acting"]),
            cinematography=_round_tenth(raw["cinematography"]),
            soundtrack=_round_tenth(raw["soundtrack"]),
            story=_round_tenth(raw["story"]),
            recommendation=raw.get("recommendation"),
            related_movies=raw.get("related_movies", []),
        )
        return scores

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("AI score prediction failed")
        raise HTTPException(status_code=503, detail="AI prediction unavailable") from exc


async def semantic_search(query: str, reviews_data: list[dict]) -> list[int]:
    """
    傳入精簡化的 reviews 資料（僅 id, title, overview），
    請 Gemini 回傳最相關的 review id 清單。
    """
    slim_data: list[dict] = []
    for review in reviews_data:
        movie = review.get("movie") or {}
        review_id = review.get("id")
        if not isinstance(review_id, int):
            continue
        title = review.get("title") or movie.get("title") or ""
        overview = review.get("overview") or movie.get("overview") or ""
        slim_data.append(
            {"id": review_id, "title": str(title)[:200], "overview": str(overview)[:300]}
        )

    allowed_ids = {item["id"] for item in slim_data}

    prompt = f"""
You are a movie search assistant. Given the user query and a list of movies with their overviews,
return the IDs of the most relevant movies in JSON format.

User query (JSON string): {json.dumps(query, ensure_ascii=False)}

Movies:
{json.dumps(slim_data, ensure_ascii=False)}

Respond ONLY with a JSON array of IDs (integers), sorted by relevance. Example: [42, 7, 15]
Maximum 20 results.
"""
    try:
        config = types.GenerateContentConfig(
            response_mime_type="application/json"
        )
        response_text, usage = await _call_gemini_with_logging(
            prompt=prompt,
            feature="semantic_search",
            query_preview=query[:100],
            config=config
        )
        
        ids = json.loads(response_text)
        if isinstance(ids, list):
            result: list[int] = []
            for value in ids:
                if not isinstance(value, (int, str)) or not str(value).isdigit():
                    continue
                review_id = int(value)
                if review_id in allowed_ids and review_id not in result:
                    result.append(review_id)
                if len(result) >= 20:
                    break
            return result
        return []
    except Exception as exc:
        logger.error("semantic_search failed: %s", exc)
        return []


TLDR_SYSTEM_PROMPT = (
    "你是一位精煉的影評編輯。"
    "給你一篇電影影評全文，請生成 2-3 句話的精華摘要（TL;DR），"
    "用繁體中文寫，要抓住影評者的核心觀點、情感與推薦程度。"
    "語氣要有個性，不要太學術，要像一位有品味的朋友在說話。"
    "只回傳摘要文字本身，不要加任何前綴如「摘要：」。"
)

async def generate_tldr(review_text: str, movie_title: str = "") -> str:
    """Use Gemini Flash Lite to generate a short TL;DR for a review."""
    prompt = f"電影：{movie_title}\n\n影評全文：\n{review_text[:3000]}"
    try:
        config = types.GenerateContentConfig(
            system_instruction=TLDR_SYSTEM_PROMPT,
        )
        response_text, _ = await _call_gemini_with_logging(
            prompt=prompt,
            feature="tldr_summary",
            query_preview=movie_title[:100],
            config=config,
            model="gemini-2.0-flash-lite"
        )
        return response_text.strip()
    except Exception as exc:
        logger.error("generate_tldr failed: %s", exc)
        raise HTTPException(status_code=503, detail="AI summary unavailable") from exc
