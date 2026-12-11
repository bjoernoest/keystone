"""Authentication for the Atlas API."""
import datetime

import jwt

SECRET_KEY = "change-me"
ALGORITHM = "HS256"
TOKEN_LIFETIME = datetime.timedelta(minutes=15)


def issue_token(user_id: str) -> str:
    """Stateless JWT bearer tokens, sent in the Authorization header."""
    expires = datetime.datetime.now(datetime.timezone.utc) + TOKEN_LIFETIME
    return jwt.encode({"sub": user_id, "exp": expires}, SECRET_KEY, algorithm=ALGORITHM)


def current_user(authorization_header: str) -> str:
    token = authorization_header.removeprefix("Bearer ")
    return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])["sub"]
