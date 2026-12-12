import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from jose import jwt, JWTError
from passlib.context import CryptContext

from app.core.config import settings
from app.core.exceptions import http_401
from app.schemas.auth.bands import TokenData

# Password Hashing
password_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
# oauth2 scheme
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/u/login", scheme_name="JWT")


def get_hashed_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_context.verify(password, hashed_password)


def create_access_token(
    subject: Dict[str, Any], expires_delta: timedelta = None
) -> str:
    if expires_delta is not None:
        expires_delta = datetime.utcnow() + expires_delta
    else:
        expires_delta = datetime.utcnow() + timedelta(
            minutes=settings.access_token_expire_min
        )

    to_encode = {
        "exp": expires_delta,
        "id": subject.get("id"),
        "username": subject.get("username"),
    }

    return jwt.encode(to_encode, settings.jwt_secret_key, settings.algorithm)


def create_refresh_token(
    subject: Dict[str, Any], expires_delta: timedelta = None
) -> str:
    if expires_delta is not None:
        expires_delta = datetime.utcnow() + expires_delta
    else:
        expires_delta = datetime.utcnow() + timedelta(
            minutes=settings.refresh_token_expire_min
        )

    to_encode = {
        "exp": expires_delta,
        "id": subject.get("id"),
        "username": subject.get("username"),
    }

    return jwt.encode(to_encode, settings.jwt_secret_key, settings.algorithm)


# Password-reset tokens are signed with a key derived from the JWT secret, so one can
# never pass as an access token (and vice versa). Each carries a fingerprint of the
# password hash it was issued against: once the password changes, the token is dead,
# which makes it single-use without storing anything.
PASSWORD_RESET_TTL = timedelta(minutes=30)
_PASSWORD_RESET_PURPOSE = "password-reset"


def _password_reset_key() -> str:
    return f"{settings.jwt_secret_key}:{_PASSWORD_RESET_PURPOSE}"


def _hash_fingerprint(hashed_password: str) -> str:
    return hashlib.sha256(hashed_password.encode()).hexdigest()[:16]


def create_password_reset_token(user_id: str, hashed_password: str) -> str:
    to_encode = {
        "exp": datetime.now(timezone.utc) + PASSWORD_RESET_TTL,
        "sub": user_id,
        "purpose": _PASSWORD_RESET_PURPOSE,
        "pwf": _hash_fingerprint(hashed_password),
    }
    return jwt.encode(to_encode, _password_reset_key(), settings.algorithm)


def read_password_reset_token(token: str) -> tuple[str, str] | None:
    """Returns (user_id, password fingerprint), or None if invalid or expired."""
    try:
        payload = jwt.decode(
            token, _password_reset_key(), algorithms=[settings.algorithm]
        )
    except JWTError:
        return None
    if payload.get("purpose") != _PASSWORD_RESET_PURPOSE:
        return None
    if not payload.get("sub") or not payload.get("pwf"):
        return None
    return payload["sub"], payload["pwf"]


def password_reset_token_matches(fingerprint: str, hashed_password: str) -> bool:
    return fingerprint == _hash_fingerprint(hashed_password)


def verify_access_token(token: str, credentials_exception):
    try:
        payload = jwt.decode(
            token, settings.jwt_secret_key, algorithms=[settings.algorithm]
        )
        uid = payload.get("id")
        username = payload.get("username")
        if username is None:
            raise credentials_exception
        token_data = TokenData(id=uid, username=username)
    except JWTError as e:
        raise credentials_exception from e

    return token_data


def get_current_user(token: str = Depends(oauth2_scheme)):
    credentials_exception = http_401(
        msg="Could not validate credentials", headers={"WWW-Authenticate": "Bearer"}
    )

    return verify_access_token(token=token, credentials_exception=credentials_exception)
