from fastapi import APIRouter
from pydantic import BaseModel

from services import gemini as gemini_service
from models import AIScores

router = APIRouter(prefix="/api/ai", tags=["ai"])


class PredictRequest(BaseModel):
    review_text: str


@router.post("/predict", response_model=AIScores)
async def predict_scores(body: PredictRequest):
    """Send review text to Gemini and return predicted scores."""
    scores = await gemini_service.predict_scores(body.review_text)
    return scores
