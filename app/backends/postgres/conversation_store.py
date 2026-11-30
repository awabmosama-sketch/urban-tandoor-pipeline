"""PostgreSQL implementation of the conversation store."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.backends.postgres.models import ConversationMessage, ConversationSession
from app.schemas.assistant import ChatTurn
from app.services.conversation_errors import ConversationSessionNotFound
from app.services.identity import new_id


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _session_dict(row: ConversationSession) -> dict:
    return {
        "session_id": row.session_id,
        "user_id": row.user_id,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "message_count": int(row.message_count),
    }


def _message_dict(row: ConversationMessage) -> dict:
    return {
        "message_id": row.message_id,
        "session_id": row.session_id,
        "role": row.role,
        "content": row.content,
        "created_at": row.created_at,
        "model": row.model,
        "latency_ms": row.latency_ms,
    }


async def create_session(session: AsyncSession, *, user_id: str) -> dict:
    now = _utcnow()
    row = ConversationSession(
        session_id=new_id(),
        user_id=user_id,
        created_at=now,
        updated_at=now,
        message_count=0,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _session_dict(row)


async def get_session(
    session: AsyncSession, *, user_id: str, session_id: str
) -> dict | None:
    result = await session.execute(
        select(ConversationSession).where(
            ConversationSession.session_id == session_id,
            ConversationSession.user_id == user_id,
        )
    )
    row = result.scalars().first()
    return _session_dict(row) if row else None


async def list_sessions(
    session: AsyncSession, *, user_id: str, limit: int = 50
) -> list[dict]:
    result = await session.execute(
        select(ConversationSession)
        .where(ConversationSession.user_id == user_id)
        .order_by(ConversationSession.updated_at.desc())
        .limit(limit)
    )
    return [_session_dict(row) for row in result.scalars().all()]


async def load_history(
    session: AsyncSession, *, user_id: str, session_id: str, limit: int = 12
) -> list[ChatTurn]:
    result = await session.execute(
        select(ConversationMessage)
        .where(
            ConversationMessage.session_id == session_id,
            ConversationMessage.user_id == user_id,
        )
        .order_by(ConversationMessage.seq.desc())
        .limit(max(1, limit))
    )
    rows = list(result.scalars().all())
    rows.reverse()
    return [
        ChatTurn(role=row.role, content=row.content)
        for row in rows
        if row.content
    ]


async def append_message(
    session: AsyncSession,
    *,
    user_id: str,
    session_id: str,
    role: str,
    content: str,
    model: str | None = None,
    latency_ms: int | None = None,
) -> dict:
    # Lock the session row so concurrent turns cannot reuse a sequence number.
    result = await session.execute(
        select(ConversationSession)
        .where(
            ConversationSession.session_id == session_id,
            ConversationSession.user_id == user_id,
        )
        .with_for_update()
    )
    row = result.scalars().first()
    if row is None:
        raise ConversationSessionNotFound(f"Unknown session: {session_id}")

    row.message_count += 1
    row.updated_at = _utcnow()
    message = ConversationMessage(
        message_id=new_id(),
        session_id=session_id,
        user_id=user_id,
        seq=row.message_count,
        role=role,
        content=content,
        created_at=_utcnow(),
        model=model,
        latency_ms=latency_ms,
    )
    session.add(message)
    await session.commit()
    await session.refresh(message)
    return _message_dict(message)


async def get_session_detail(
    session: AsyncSession,
    *,
    user_id: str,
    session_id: str,
    message_limit: int = 200,
) -> dict | None:
    session_row = await get_session(
        session, user_id=user_id, session_id=session_id
    )
    if session_row is None:
        return None
    result = await session.execute(
        select(ConversationMessage)
        .where(
            ConversationMessage.session_id == session_id,
            ConversationMessage.user_id == user_id,
        )
        .order_by(ConversationMessage.seq.desc())
        .limit(max(1, message_limit))
    )
    rows = list(result.scalars().all())
    rows.reverse()
    session_row["messages"] = [_message_dict(row) for row in rows]
    return session_row


__all__: tuple[str, ...] = (
    "append_message",
    "create_session",
    "get_session",
    "get_session_detail",
    "list_sessions",
    "load_history",
)
