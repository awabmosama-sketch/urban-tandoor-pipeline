"""Session management endpoints shared by both database backends."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from app.api.deps import ConversationConnDep, UserIdDep
from app.schemas.assistant import SessionDetail, SessionList, SessionSummary
from app.services import conversation_store as store
from app.services.conversation_service import resolve_session
from app.services.identity import set_active_session

router = APIRouter(prefix="/assistant", tags=["assistant"])


@router.get("/session", response_model=SessionDetail)
async def current_session(
    request: Request,
    response: Response,
    user_id: UserIdDep,
    conn: ConversationConnDep,
) -> SessionDetail:
    """Return the active session (creating one on the first visit)."""
    session = await resolve_session(
        conn, user_id=user_id, request=request, response=response
    )
    detail = await store.get_session_detail(
        conn, user_id=user_id, session_id=session["session_id"]
    )
    return SessionDetail(**(detail or session))


@router.post("/session", response_model=SessionDetail)
async def new_session(
    request: Request,
    response: Response,
    user_id: UserIdDep,
    conn: ConversationConnDep,
) -> SessionDetail:
    """Start a fresh conversation; old sessions stay saved for this user."""
    session = await store.create_session(conn, user_id=user_id)
    set_active_session(response, request, session["session_id"])
    detail = await store.get_session_detail(
        conn, user_id=user_id, session_id=session["session_id"]
    )
    return SessionDetail(**(detail or session))


@router.get("/sessions", response_model=SessionList)
async def list_sessions(
    user_id: UserIdDep,
    conn: ConversationConnDep,
) -> SessionList:
    """List this user's saved conversations, newest first."""
    sessions = await store.list_sessions(conn, user_id=user_id)
    return SessionList(sessions=[SessionSummary(**item) for item in sessions])


@router.get("/sessions/{session_id}", response_model=SessionDetail)
async def session_detail(
    session_id: str,
    request: Request,
    response: Response,
    user_id: UserIdDep,
    conn: ConversationConnDep,
) -> SessionDetail:
    """Load one saved conversation and make it the active session."""
    detail = await store.get_session_detail(
        conn, user_id=user_id, session_id=session_id
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Unknown session")
    set_active_session(response, request, detail["session_id"])
    return SessionDetail(**detail)
