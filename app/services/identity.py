"""Anonymous, cookie-based identity for concierge conversations.

There is no login in this demo, so a "user" is the browser profile that holds
these HttpOnly cookies. The user ID is long-lived; the session ID points at the
active conversation and is replaced by the "New session" button.

Both values are UUID4 strings. Invalid or missing cookies are replaced, never
trusted as raw input, so a session cannot be read by a different browser.
"""
from __future__ import annotations

import uuid

from fastapi import Request, Response

USER_COOKIE = "utg_user_id"
SESSION_COOKIE = "utg_session_id"

USER_COOKIE_MAX_AGE = 60 * 60 * 24 * 365
SESSION_COOKIE_MAX_AGE = 60 * 60 * 24 * 30


def new_id() -> str:
    """Return a fresh UUID4 as a canonical lowercase string."""
    return str(uuid.uuid4())


def parse_id(value: str | None) -> str | None:
    """Return a canonical UUID4 string, or ``None`` for anything else."""
    if not value:
        return None
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None
    return str(parsed)


def _set_cookie(
    response: Response,
    request: Request,
    *,
    name: str,
    value: str,
    max_age: int,
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )


def get_or_create_user_id(request: Request, response: Response) -> str:
    """FastAPI dependency: read (or issue) the anonymous user cookie."""
    user_id = parse_id(request.cookies.get(USER_COOKIE))
    if user_id is None:
        user_id = new_id()
        _set_cookie(
            response,
            request,
            name=USER_COOKIE,
            value=user_id,
            max_age=USER_COOKIE_MAX_AGE,
        )
    request.state.user_id = user_id
    return user_id


def get_active_session_id(request: Request) -> str | None:
    """Read the active conversation cookie, ignoring malformed values."""
    return parse_id(request.cookies.get(SESSION_COOKIE))


def set_active_session(response: Response, request: Request, session_id: str) -> None:
    """Make ``session_id`` the conversation resumed on the next page load."""
    canonical = parse_id(session_id)
    if canonical is None:
        return
    _set_cookie(
        response,
        request,
        name=SESSION_COOKIE,
        value=canonical,
        max_age=SESSION_COOKIE_MAX_AGE,
    )


__all__ = [
    "SESSION_COOKIE",
    "USER_COOKIE",
    "get_active_session_id",
    "get_or_create_user_id",
    "new_id",
    "parse_id",
    "set_active_session",
]
