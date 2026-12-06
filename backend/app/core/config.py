from typing import Literal, Self
from uuid import UUID

from pydantic import EmailStr, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(RuntimeError):
    pass


class Settings(BaseSettings):
    # Every field must appear in .env.example (AC-FND-03).

    # L-0002
    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["local", "dev", "prod", "test"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: str = Field(min_length=1)
    redis_url: str = Field(min_length=1)
    qdrant_url: str = Field(min_length=1)
    neo4j_url: str = Field(min_length=1)
    neo4j_user: str = Field(min_length=1)
    neo4j_password: SecretStr = Field(min_length=1)
    # Spec 001 proposes 2 s; final value TBD - Requires confirmation.
    health_check_timeout_s: float = Field(default=2.0, gt=0)
    # Tracing is off unless both keys are set (FR-FND-06).
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "http://localhost:3000"
    # OTel spans are exported only when an endpoint is set (FR-FND-13).
    otel_exporter_otlp_endpoint: str | None = None

    # Auth (spec 002, D-0033).
    jwt_secret: SecretStr
    access_token_minutes: int = Field(default=15, gt=0)
    refresh_token_days: int = Field(default=7, gt=0)
    # First Admin is seeded only when both are set (FR-AUTH-02).
    admin_email: EmailStr | None = None
    admin_password: SecretStr | None = None
    auth_lockout_threshold: int = Field(default=5, gt=0)
    auth_lockout_minutes: int = Field(default=15, gt=0)
    rate_limit_per_minute: int = Field(default=20, gt=0)
    login_rate_limit_per_minute: int = Field(default=10, gt=0)
    # Phase 1 serves one seeded tenant (D-0032).
    default_tenant_id: UUID = UUID("00000000-0000-0000-0000-000000000001")

    @field_validator(
        "langfuse_public_key",
        "langfuse_secret_key",
        "otel_exporter_otlp_endpoint",
        "admin_email",
        "admin_password",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_min_bytes(cls, value: SecretStr) -> SecretStr:
        # NFR-AUTH-02: HS256 key of at least 256 bits.
        if len(value.get_secret_value().encode()) < 32:
            raise ValueError("must be at least 32 bytes")
        return value

    @model_validator(mode="after")
    def _admin_pair_complete(self) -> Self:
        if (self.admin_email is None) != (self.admin_password is None):
            raise ValueError("ADMIN_EMAIL and ADMIN_PASSWORD must be set together")
        return self

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


REQUIRED_ENV = frozenset(
    name.upper() for name, field in Settings.model_fields.items() if field.is_required()
)


def load_settings() -> Settings:
    """Raise ConfigError naming every missing or invalid key (FR-FND-03)."""
    try:
        return Settings()  # type: ignore[call-arg]  # L-0003
    except ValidationError as exc:
        # Model-level rules (no field loc) report their message instead of a key name.
        problems = sorted(
            f"{str(err['loc'][0]).upper()} ({err['type']})" if err["loc"] else err["msg"]
            for err in exc.errors()
        )
        raise ConfigError("Invalid configuration: " + ", ".join(problems)) from None
