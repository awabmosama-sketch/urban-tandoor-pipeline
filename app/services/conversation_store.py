"""Backend-agnostic persistence API for concierge conversations.

The concrete implementation is chosen from ``DB_BACKEND`` at call time, exactly
like the rest of the runtime dispatch. All functions accept the active database
handle (Motor database or SQLAlchemy async session) as their first argument.
"""
from __future__ import annotations

from typing import Any

from app.config import get_settings
from app.schemas.assistant import ChatTurn

from .conversation_errors import ConversationSessionNotFound


def _impl() -> Any:
    if get_settings().db_backend == "postgres":
        from app.backends.postgres import conversation_store as postgres_store

        return postgres_store
    from app.services import conversation_store_mongo as mongo_store

    return mongo_store


async def create_session(conn: Any, *, user_id: str) -> dict:
    return await _impl().create_session(conn, user_id=user_id)


async def get_session(conn: Any, *, user_id: str, session_id: str) -> dict | None:
    return await _impl().get_session(conn, user_id=user_id, session_id=session_id)


async def list_sessions(conn: Any, *, user_id: str, limit: int = 50) -> list[dict]:
    return await _impl().list_sessions(conn, user_id=user_id, limit=limit)


async def load_history(
    conn: Any, *, user_id: str, session_id: str, limit: int = 12
) -> list[ChatTurn]:
    return await _impl().load_history(
        conn, user_id=user_id, session_id=session_id, limit=limit
    )


async def append_message(
    conn: Any,
    *,
    user_id: str,
    session_id: str,
    role: str,
    content: str,
    model: str | None = None,
    latency_ms: int | None = None,
) -> dict:
    return await _impl().append_message(
        conn,
        user_id=user_id,
        session_id=session_id,
        role=role,
        content=content,
        model=model,
        latency_ms=latency_ms,
    )


async def get_session_detail(
    conn: Any, *, user_id: str, session_id: str, message_limit: int = 200
) -> dict | None:
    return await _impl().get_session_detail(
        conn,
        user_id=user_id,
        session_id=session_id,
        message_limit=message_limit,
    )


__all__ = [
    "ConversationSessionNotFound",
    "append_message",
    "create_session",
    "get_session",
    "get_session_detail",
    "list_sessions",
    "load_history",
]
