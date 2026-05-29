import os
import math
import json
import traceback

from dotenv import load_dotenv
from fastapi import HTTPException
from google import genai
from google.genai import types

from models import AIScores

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

client = genai.Client(api_key=GEMINI_API_KEY)

SYSTEM_PROMPT = (
    "You are a film critic AI. Analyze this movie review and predict scores "
    "(0-10, use 0.5 increments) for: emotion (emotional engagement), "
    "pacing (rhythm quality), acting (performance quality), "
    "cinematography (visual quality), soundtrack (audio/music quality).\n"
    "Additionally, provide a short 'recommendation' (1-2 sentences in Traditional Chinese) "
    "evaluating the movie's commercial appeal and artistic cinematic vibe."
)


def _round_half(value: float) -> float:
    """Round a value to the nearest 0.5."""
    return math.floor(value * 2 + 0.5) / 2


async def predict_scores(review_text: str) -> AIScores:
    """Use Gemini 2.0 Flash to predict review scores from text."""
    try:
        response = await client.aio.models.generate_content(
            model="gemini-2.5-flash",
            contents=review_text,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=AIScores,
            ),
        )

        raw = json.loads(response.text)

        scores = AIScores(
            emotion=_round_half(raw["emotion"]),
            pacing=_round_half(raw["pacing"]),
            acting=_round_half(raw["acting"]),
            cinematography=_round_half(raw["cinematography"]),
            soundtrack=_round_half(raw["soundtrack"]),
            recommendation=raw.get("recommendation"),
        )
        return scores

    except HTTPException:
        raise
    except Exception as exc:
        print(f"[GEMINI ERROR] {type(exc).__name__}: {exc}")
        traceback.print_exc()
        raise HTTPException(status_code=503, detail=f"AI prediction unavailable: {type(exc).__name__}") from exc

