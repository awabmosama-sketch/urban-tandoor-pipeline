from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, Response

from app.api.deps import UserIdDep
from app.backends.postgres.deps import SessionDep
from app.backends.postgres.services.assistant_service import (
    AssistantBranchNotFound,
    AssistantError,
    AssistantUnavailable,
)
from app.config import get_settings
from app.schemas.assistant import (
    AssistantProviderChange,
    AssistantProviderInfo,
    AssistantProvidersInfo,
    AssistantProviderStatus,
    AssistantRequest,
    AssistantResponse,
)
from app.services.conversation_errors import ConversationSessionNotFound
from app.services.conversation_service import handle_chat
from app.services.llm_client import (
    Provider,
    get_provider_config,
    get_provider_presentation,
    probe_provider,
)

router = APIRouter(prefix="/assistant", tags=["assistant"])


@router.get("/provider", response_model=AssistantProviderInfo)
async def provider_info() -> AssistantProviderInfo:
    """Return the selected concierge provider and model, never its credentials."""
    return AssistantProviderInfo(**get_provider_presentation(get_settings()))


@router.get("/providers", response_model=AssistantProvidersInfo)
async def providers_info() -> AssistantProvidersInfo:
    """Return live provider readiness without exposing credentials."""
    settings = get_settings()
    providers: tuple[Provider, ...] = ("gemini", "groq", "openai")

    async def status(provider: Provider) -> AssistantProviderStatus:
        config = get_provider_config(settings.model_copy(update={"llm_provider": provider}))
        available, detail = await probe_provider(provider, settings=settings)
        return AssistantProviderStatus(
            provider=provider,
            model=config.model,
            available=available,
            detail=detail,
        )

    return AssistantProvidersInfo(
        selected_provider=settings.llm_provider,
        providers=list(await asyncio.gather(*(status(p) for p in providers))),
    )


@router.post("/provider", response_model=AssistantProviderInfo)
async def change_provider(req: AssistantProviderChange) -> AssistantProviderInfo:
    """Switch the process-wide concierge provider after a successful live probe."""
    settings = get_settings()
    available, _ = await probe_provider(req.provider, settings=settings)
    if not available:
        raise HTTPException(
            status_code=503,
            detail=f"{req.provider.capitalize()} is not currently available.",
        )
    settings.llm_provider = req.provider
    return AssistantProviderInfo(**get_provider_presentation(settings))


@router.post("/chat", response_model=AssistantResponse)
async def chat(
    req: AssistantRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    user_id: UserIdDep,
) -> AssistantResponse:
    """Grounded restaurant chat, persisted under the active session."""
    try:
        return await handle_chat(
            session,
            user_id=user_id,
            request=request,
            response=response,
            req=req,
        )
    except ConversationSessionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AssistantBranchNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AssistantUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AssistantError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
