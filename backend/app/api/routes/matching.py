from fastapi import APIRouter, Request

from app.services.matching import MatchResult, search
from app.services.widget import StudentProfilePayload

router = APIRouter(prefix="/matching", tags=["matching"])


@router.post("/search", response_model=MatchResult)
async def search_matches(request: Request, payload: StudentProfilePayload) -> MatchResult:
    """Sprint 7, Stage 2 of the matching engine. Called after the widget's
    Stage 1 (POST /widget/submit-profile or the review-submission
    equivalent) returns status="classified" -- kept as a separate endpoint
    rather than folded into Stage 1's response, since Stage 1 is fast/pure/
    no I/O and this is not (Postgres + Pinecone + an LLM call). Backend-only
    for now, per the roadmap -- no widget UI calls this yet."""
    clients = request.app.state.clients
    return await search(clients.engine, request.app.state.settings, clients.redis, payload)
