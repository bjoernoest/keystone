"""Authentication for the Atlas API."""
import secrets

SESSION_COOKIE = "atlas_session"
SESSION_LIFETIME_HOURS = 8
_sessions: dict[str, str] = {}


def login(user_id: str) -> str:
    """Server-side sessions: an opaque id in an HttpOnly cookie, no JWT any more."""
    session_id = secrets.token_urlsafe(32)
    _sessions[session_id] = user_id
    return session_id


def current_user(cookies: dict[str, str]) -> str:
    return _sessions[cookies[SESSION_COOKIE]]
