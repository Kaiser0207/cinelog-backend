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
    "You are a professional film critic with an edgy, modern, and cinematic perspective.\n"
    "The user will provide a movie review text.\n"
    "Your task:\n"
    "1. Rate the 'Emotion', 'Pacing', 'Acting', 'Cinematography', and 'Soundtrack' on a scale of 0 to 10 (use steps of 0.5, e.g. 7.5, 8.0).\n"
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
    "    \"recommendation\": \"string\",\n"
    "    \"related_movies\": [\"string\", \"string\"]\n"
    "}"
)


def _round_half(value: float) -> float:
    """Round a value to the nearest 0.5."""
    return math.floor(value * 2 + 0.5) / 2


async def predict_scores(review_text: str) -> AIScores:
    """Use Gemini 2.0 Flash to predict review scores from text."""
    try:
        response = await client.aio.models.generate_content(
            model="gemini-2.0-flash",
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
            related_movies=raw.get("related_movies", []),
        )
        return scores

    except HTTPException:
        raise
    except Exception as exc:
        print(f"[GEMINI ERROR] {type(exc).__name__}: {exc}")
        traceback.print_exc()
        with open("error.log", "a") as f:
            f.write(f"GEMINI ERROR: {type(exc).__name__} - {exc}\n")
            f.write(traceback.format_exc())
            f.write("\n")
        raise HTTPException(status_code=503, detail=f"AI prediction unavailable: {type(exc).__name__}") from exc

