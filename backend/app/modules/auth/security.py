"""Password hashing, password policy and token primitives for the auth module."""

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

import jwt
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import Settings
from app.modules.auth.schemas import MAX_PASSWORD_LENGTH as MAX_PASSWORD_LENGTH
from app.modules.auth.schemas import MIN_PASSWORD_LENGTH as MIN_PASSWORD_LENGTH

# NFR-AUTH-01: Argon2id only.
_hasher = Argon2Hasher()
_password_hash = PasswordHash((_hasher,))


# NFR-AUTH-04: verified against on unknown email so timing matches a real check.
_DUMMY_HASH = _hasher.hash("dummy-password-for-timing")


class PasswordPolicyError(ValueError):
    """Password violates BR-AUTH-04."""


def validate_password_policy(password: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"password must be {MIN_PASSWORD_LENGTH}-{MAX_PASSWORD_LENGTH} characters"
        )


def hash_password(password: str) -> str:
    validate_password_policy(password)
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Check a password; pass None for an unknown user to spend the same time."""
    if password_hash is None:
        _hasher.verify(password, _DUMMY_HASH)
        return False
    try:
        return _password_hash.verify(password, password_hash)
    except UnknownHashError:
        _hasher.verify(password, _DUMMY_HASH)
        return False


# FR-AUTH-04: HS256 only; listing one algorithm blocks alg-confusion tokens.
_JWT_ALGORITHM = "HS256"
_REQUIRED_CLAIMS = ["sub", "tenant_id", "role", "exp", "iat", "jti"]


def create_access_token(
    user_id: uuid.UUID, tenant_id: uuid.UUID, role: str, settings: Settings, now: datetime
) -> str:
    claims = {
        "sub": str(user_id),
        "tenant_id": str(tenant_id),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_minutes)).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=_JWT_ALGORITHM)


def decode_access_token(token: str, settings: Settings, now: datetime) -> dict[str, Any]:
    """Validate signature, algorithm and expiry; raises jwt.InvalidTokenError."""
    claims: dict[str, Any] = jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=[_JWT_ALGORITHM],
        options={"require": _REQUIRED_CLAIMS, "verify_exp": False},
    )
    # Expiry checked against the caller's clock so service time is testable.
    if claims["exp"] <= now.timestamp():
        raise jwt.ExpiredSignatureError("token expired")
    return claims


def new_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    # FR-AUTH-05: only the SHA-256 is stored; 256-bit random input needs no salt.
    return hashlib.sha256(token.encode()).hexdigest()
