"""Password hashing and policy for the auth module."""

from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher

# NFR-AUTH-01: Argon2id only.
_hasher = Argon2Hasher()
_password_hash = PasswordHash((_hasher,))

# BR-AUTH-04.
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128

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
