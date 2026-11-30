"""Shared chat orchestration: sessions, persistence and the concierge call.

Both backend route modules delegate here so MongoDB and PostgreSQL behave
identically. The server-side transcript is the source of truth; client-supplied
``history`` is only a fallback for older API clients with no saved session.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, cast

from fastapi import Request, Response

from app.config import get_settings
from app.schemas.assistant import AssistantRequest, AssistantResponse, ChatTurn
from app.services import conversation_store as store
from app.services.conversation_errors import ConversationSessionNotFound
from app.services.guardrails import sanitize_message
from app.services.identity import (
    get_active_session_id,
    parse_id,
    set_active_session,
)

HISTORY_LIMIT = 12


async def _ask(
    conn: Any, *, message: str, history: list[ChatTurn], branch_id: str | None
) -> dict:
    """Call the concierge implementation matching the active backend."""
    ask: Callable[..., Awaitable[dict]]
    if get_settings().db_backend == "postgres":
        from app.backends.postgres.services.assistant_service import (
            ask_concierge as pg_ask,
        )

        ask = cast(Callable[..., Awaitable[dict]], pg_ask)
    else:
        from app.services.assistant_service import ask_concierge as mongo_ask

        ask = cast(Callable[..., Awaitable[dict]], mongo_ask)
    return await ask(conn, message=message, history=history, branch_id=branch_id)


async def resolve_session(
    conn: Any,
    *,
    user_id: str,
    request: Request,
    response: Response,
    session_id: str | None = None,
    create: bool = True,
) -> dict:
    """Find the requested (or cookie-active) session for this user.

    An explicit session ID must be valid and owned by the user; a stale or
    missing cookie simply starts a fresh session.
    """
    if session_id is not None:
        candidate = parse_id(session_id)
        if candidate is None:
            raise ConversationSessionNotFound("Invalid session id")
    else:
        candidate = get_active_session_id(request)

    session = None
    if candidate is not None:
        session = await store.get_session(
            conn, user_id=user_id, session_id=candidate
        )
        if session is None and session_id is not None:
            raise ConversationSessionNotFound(f"Unknown session: {candidate}")

    if session is None:
        if not create:
            raise ConversationSessionNotFound("No active conversation session")
        session = await store.create_session(conn, user_id=user_id)

    set_active_session(response, request, session["session_id"])
    return session


async def handle_chat(
    conn: Any,
    *,
    user_id: str,
    request: Request,
    response: Response,
    req: AssistantRequest,
) -> AssistantResponse:
    """Persist the turn, answer it, and persist the reply."""
    session = await resolve_session(
        conn,
        user_id=user_id,
        request=request,
        response=response,
        session_id=req.session_id,
    )
    session_id = session["session_id"]

    history = await store.load_history(
        conn, user_id=user_id, session_id=session_id, limit=HISTORY_LIMIT
    )
    # Backwards compatibility: an older client with no stored turns may still
    # send its own bounded history. Once we persist turns, ours wins.
    if not history and req.history:
        history = list(req.history)

    user_content = sanitize_message(req.message) or "[empty message]"
    await store.append_message(
        conn,
        user_id=user_id,
        session_id=session_id,
        role="user",
        content=user_content,
    )

    output = await _ask(
        conn,
        message=req.message,
        history=history,
        branch_id=req.branch_id,
    )
    reply = output.get("reply") or "[no reply]"
    await store.append_message(
        conn,
        user_id=user_id,
        session_id=session_id,
        role="assistant",
        content=reply,
        model=output.get("model"),
        latency_ms=output.get("latency_ms"),
    )

    return AssistantResponse(
        reply=reply,
        model=output.get("model", ""),
        latency_ms=int(output.get("latency_ms") or 0),
        session_id=session_id,
    )


__all__ = ["handle_chat", "resolve_session"]
