from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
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

    @field_validator(
        "langfuse_public_key", "langfuse_secret_key", "otel_exporter_otlp_endpoint", mode="before"
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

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
        problems = sorted(f"{str(err['loc'][0]).upper()} ({err['type']})" for err in exc.errors())
        raise ConfigError("Invalid configuration: " + ", ".join(problems)) from None
