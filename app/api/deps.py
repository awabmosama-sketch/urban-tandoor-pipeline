"""
FastAPI dependency aliases. Centralized so routes stay declarative.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import Depends
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.config import Settings, get_settings
from app.database import get_db
from app.services.identity import get_or_create_user_id

DatabaseDep = Annotated[AsyncIOMotorDatabase, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
UserIdDep = Annotated[str, Depends(get_or_create_user_id)]


async def get_conversation_conn() -> AsyncIterator[Any]:
    """Backend-neutral database handle for the shared conversation endpoints."""
    if get_settings().db_backend == "postgres":
        from app.backends.postgres.database import async_session_factory

        async with async_session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
    else:
        yield get_db()


ConversationConnDep = Annotated[Any, Depends(get_conversation_conn)]
