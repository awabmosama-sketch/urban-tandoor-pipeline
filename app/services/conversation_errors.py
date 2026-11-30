"""Errors shared by both conversation store implementations."""


class ConversationSessionNotFound(Exception):
    """Raised when a session does not exist or belongs to another user."""
