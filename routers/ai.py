from fastapi import APIRouter, Depends
from pydantic import BaseModel

from services import gemini as gemini_service
from models import AIScores
from routers.auth import verify_admin

router = APIRouter(prefix="/api/ai", tags=["ai"])


class PredictRequest(BaseModel):
    review_text: str


@router.post("/predict", response_model=AIScores)
async def predict_scores(body: PredictRequest, _admin: str = Depends(verify_admin)):
    """Send review text to Gemini and return predicted scores."""
    scores = await gemini_service.predict_scores(body.review_text)
    return scores


class TLDRRequest(BaseModel):
    review_text: str
    movie_title: str = ""

@router.post("/tldr")
async def tldr_summary(body: TLDRRequest):
    """Generate a TL;DR for a review. Public, read-only endpoint."""
    if not body.review_text or len(body.review_text.strip()) < 50:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Review text too short to summarize")
    summary = await gemini_service.generate_tldr(body.review_text, body.movie_title)
    return {"tldr": summary}
