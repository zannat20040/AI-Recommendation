from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.services import link_discovery as link_discovery_service
from app.services import universities as universities_service
from app.services import whitelist as whitelist_service
from app.services.link_discovery import (
    DiscoveredLink,
    LinkDiscoveryError,
    LinkDiscoveryNotConfiguredError,
)
from app.services.universities import (
    UniversityAlreadyExistsError,
    UniversityCreate,
    UniversityNotFoundError,
    UniversityRead,
)
from app.services.whitelist import WhitelistResult

router = APIRouter(prefix="/universities", tags=["universities"])


class WhitelistRequest(BaseModel):
    urls: list[str] = Field(min_length=1)


class DiscoverLinksRequest(BaseModel):
    url: str = Field(min_length=1, description="Site (or section) URL to map for links")
    limit: int = Field(default=100, ge=1, le=5000)


class DiscoverLinksResponse(BaseModel):
    links: list[DiscoveredLink]


@router.post("", response_model=UniversityRead, status_code=status.HTTP_201_CREATED)
async def create_university(request: Request, payload: UniversityCreate) -> UniversityRead:
    try:
        return await universities_service.create_university(
            request.app.state.clients.engine, payload
        )
    except UniversityAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post(
    "/{university_id}/whitelist",
    response_model=WhitelistResult,
    status_code=status.HTTP_201_CREATED,
)
async def add_whitelist_urls(
    request: Request, university_id: str, payload: WhitelistRequest
) -> WhitelistResult:
    try:
        return await whitelist_service.add_urls(
            request.app.state.clients.engine, university_id, payload.urls
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{university_id}/discover-links", response_model=DiscoverLinksResponse)
async def discover_links(
    request: Request, university_id: str, payload: DiscoverLinksRequest
) -> DiscoverLinksResponse:
    try:
        links = await link_discovery_service.discover_links(
            request.app.state.clients.engine,
            request.app.state.settings,
            university_id,
            payload.url,
            payload.limit,
        )
    except UniversityNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except LinkDiscoveryNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except LinkDiscoveryError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return DiscoverLinksResponse(links=links)
