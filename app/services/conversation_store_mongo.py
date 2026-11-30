"""MongoDB implementation of the conversation store."""
from __future__ import annotations

from datetime import UTC, datetime

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ReturnDocument

from app.collections import CHAT_MESSAGES_COLLECTION, CHAT_SESSIONS_COLLECTION
from app.schemas.assistant import ChatTurn
from app.services.conversation_errors import ConversationSessionNotFound
from app.services.identity import new_id


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _session_dict(doc: dict) -> dict:
    return {
        "session_id": doc["session_id"],
        "user_id": doc["user_id"],
        "created_at": doc["created_at"],
        "updated_at": doc["updated_at"],
        "message_count": int(doc.get("message_count", 0)),
    }


def _message_dict(doc: dict) -> dict:
    return {
        "message_id": doc["message_id"],
        "session_id": doc["session_id"],
        "role": doc["role"],
        "content": doc["content"],
        "created_at": doc["created_at"],
        "model": doc.get("model"),
        "latency_ms": doc.get("latency_ms"),
    }


async def create_session(db: AsyncIOMotorDatabase, *, user_id: str) -> dict:
    now = _utcnow()
    doc = {
        "session_id": new_id(),
        "user_id": user_id,
        "created_at": now,
        "updated_at": now,
        "message_count": 0,
    }
    await db[CHAT_SESSIONS_COLLECTION].insert_one(doc)
    return _session_dict(doc)


async def get_session(
    db: AsyncIOMotorDatabase, *, user_id: str, session_id: str
) -> dict | None:
    doc = await db[CHAT_SESSIONS_COLLECTION].find_one(
        {"session_id": session_id, "user_id": user_id}
    )
    return _session_dict(doc) if doc else None


async def list_sessions(
    db: AsyncIOMotorDatabase, *, user_id: str, limit: int = 50
) -> list[dict]:
    docs = (
        await db[CHAT_SESSIONS_COLLECTION]
        .find({"user_id": user_id})
        .sort("updated_at", -1)
        .limit(limit)
        .to_list(length=None)
    )
    return [_session_dict(doc) for doc in docs]


async def load_history(
    db: AsyncIOMotorDatabase, *, user_id: str, session_id: str, limit: int = 12
) -> list[ChatTurn]:
    # Reverse scan on the (session_id, seq) index keeps this bounded even when
    # a conversation grows to thousands of turns.
    docs = (
        await db[CHAT_MESSAGES_COLLECTION]
        .find({"session_id": session_id, "user_id": user_id})
        .sort("seq", -1)
        .limit(max(1, limit))
        .to_list(length=None)
    )
    docs.reverse()
    return [
        ChatTurn(role=doc["role"], content=doc["content"])
        for doc in docs
        if doc.get("content")
    ]


async def append_message(
    db: AsyncIOMotorDatabase,
    *,
    user_id: str,
    session_id: str,
    role: str,
    content: str,
    model: str | None = None,
    latency_ms: int | None = None,
) -> dict:
    # Atomic increment gives each turn a monotonic sequence number even when
    # two chat requests race on the same session.
    updated = await db[CHAT_SESSIONS_COLLECTION].find_one_and_update(
        {"session_id": session_id, "user_id": user_id},
        {"$inc": {"message_count": 1}, "$set": {"updated_at": _utcnow()}},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        raise ConversationSessionNotFound(f"Unknown session: {session_id}")

    seq = int(updated.get("message_count", 0))
    doc = {
        "message_id": new_id(),
        "session_id": session_id,
        "user_id": user_id,
        "seq": seq,
        "role": role,
        "content": content,
        "created_at": _utcnow(),
        "model": model,
        "latency_ms": latency_ms,
    }
    try:
        await db[CHAT_MESSAGES_COLLECTION].insert_one(doc)
    except Exception:
        # Keep the counter honest if the write fails after the increment.
        await db[CHAT_SESSIONS_COLLECTION].update_one(
            {"session_id": session_id, "user_id": user_id},
            {"$inc": {"message_count": -1}},
        )
        raise
    return _message_dict(doc)


async def get_session_detail(
    db: AsyncIOMotorDatabase,
    *,
    user_id: str,
    session_id: str,
    message_limit: int = 200,
) -> dict | None:
    session = await get_session(db, user_id=user_id, session_id=session_id)
    if session is None:
        return None
    docs = (
        await db[CHAT_MESSAGES_COLLECTION]
        .find({"session_id": session_id, "user_id": user_id})
        .sort("seq", -1)
        .limit(max(1, message_limit))
        .to_list(length=None)
    )
    docs.reverse()
    session["messages"] = [_message_dict(doc) for doc in docs]
    return session


__all__: tuple[str, ...] = (
    "append_message",
    "create_session",
    "get_session",
    "get_session_detail",
    "list_sessions",
    "load_history",
)
