"""Application settings loaded from environment variables (FR-FND-03)."""

from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


class Settings(BaseSettings):
    """All configuration keys. Every field must appear in .env.example."""

    # Read from process env only; Docker Compose or `uv run --env-file ../.env` supplies it.
    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["local", "dev", "prod", "test"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: str = Field(min_length=1)
    redis_url: str = Field(min_length=1)
    qdrant_url: str = Field(min_length=1)
    neo4j_url: str = Field(min_length=1)
    neo4j_user: str = Field(min_length=1)
    neo4j_password: SecretStr = Field(min_length=1)
    # Per-dependency /health timeout. Spec 001 proposes 2 s;
    # final value TBD - Requires confirmation.
    health_check_timeout_s: float = Field(default=2.0, gt=0)

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


REQUIRED_ENV = frozenset(
    name.upper() for name, field in Settings.model_fields.items() if field.is_required()
)


def load_settings() -> Settings:
    """Load settings, raising ConfigError that names every missing or invalid key."""
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        problems = sorted(f"{str(err['loc'][0]).upper()} ({err['type']})" for err in exc.errors())
        raise ConfigError("Invalid configuration: " + ", ".join(problems)) from None
