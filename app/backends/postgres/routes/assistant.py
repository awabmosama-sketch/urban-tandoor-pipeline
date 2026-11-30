from __future__ import annotations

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
    AssistantProviderInfo,
    AssistantRequest,
    AssistantResponse,
)
from app.services.conversation_errors import ConversationSessionNotFound
from app.services.conversation_service import handle_chat
from app.services.llm_client import get_provider_presentation

router = APIRouter(prefix="/assistant", tags=["assistant"])


@router.get("/provider", response_model=AssistantProviderInfo)
async def provider_info() -> AssistantProviderInfo:
    """Return the selected concierge provider and model, never its credentials."""
    return AssistantProviderInfo(**get_provider_presentation(get_settings()))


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
