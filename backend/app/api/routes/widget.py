from fastapi import APIRouter

from app.services.widget import StudentProfilePayload, WidgetSubmissionResponse, classify_profile

router = APIRouter(prefix="/widget", tags=["widget"])


@router.post("/submit-profile", response_model=WidgetSubmissionResponse)
async def submit_profile(payload: StudentProfilePayload) -> WidgetSubmissionResponse:
    """Stage 1 only (roadmap.md Sprint 6): classifies the profile into the
    combined category matrix. Stage 2 (Sprint 7) runs the actual search
    and isn't implemented yet."""
    return classify_profile(payload)
