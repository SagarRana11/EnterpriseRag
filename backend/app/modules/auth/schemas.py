"""Public request/response contracts of the auth module."""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    # Cap input before hashing; policy (BR-AUTH-04) applies on set, not on login.
    password: str = Field(min_length=1, max_length=1024)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=256)


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token type, not a secret
    expires_in: int


class CurrentUser(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    tenant_id: uuid.UUID
    must_change_password: bool


# BR-AUTH-04: single source; security.py enforces the same bounds, input fails as 422 early.
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
NewPassword = Annotated[str, Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)]
RoleName = Literal["admin", "user"]


class CreateUserRequest(BaseModel):
    email: EmailStr
    password: NewPassword  # temporary; user must change it (FR-AUTH-08)
    role: RoleName = "user"


class UpdateUserRequest(BaseModel):
    role: RoleName | None = None
    is_active: bool | None = None


class ResetPasswordRequest(BaseModel):
    password: NewPassword


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: NewPassword


class UserRef(BaseModel):
    """FR-ULK-01: the only user fields the membership lookup exposes."""

    id: uuid.UUID
    email: str


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    tenant_id: uuid.UUID
    is_active: bool
    must_change_password: bool
