"""Platform settings, loaded from environment variables (prefix ``OCRICR_``).

Nested settings use ``__``: ``OCRICR_LOGGING__LEVEL=DEBUG``. Settings are immutable after loading.
Secrets are never given defaults and are typed ``SecretStr`` so they do not appear in ``repr``.
Settings come from the environment only: no ``.env`` file is read implicitly.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    DEV = "dev"
    TEST = "test"
    PROD = "prod"


class LoggingSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    strict: bool | None = None
    """Raise on unsafe log values. Default: on, except in production."""


class StorageSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: Literal["filesystem", "s3"] = "filesystem"
    filesystem_root: Path = Path("/var/lib/ocricr/objects")


class DatabaseSettings(BaseModel):
    """PostgreSQL connection (ADR 0020). Passwords come from mounted secret files (ADR 0009)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    name: str = "ocricr"
    user: str = "ocricr_app"
    """Login role of the application. Must not be a superuser, own tables or bypass RLS."""
    password_file: Path | None = None
    """File holding the password, e.g. ``/run/secrets/db_password``. Never an env variable."""
    migration_user: str = "ocricr_migrator"
    """Login role that owns the schema and runs migrations."""
    migration_password_file: Path | None = None
    tls: Literal["require", "disable"] = "require"
    """``require`` verifies the server certificate and host name against ``ca_file``."""
    ca_file: Path | None = None
    """CA bundle of the bank's PKI; the server certificate is verified against it only."""
    statement_timeout_ms: int = Field(default=30_000, ge=100)
    pool_size: int = Field(default=5, ge=1, le=100)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OCRICR_",
        env_nested_delimiter="__",
        frozen=True,
        extra="forbid",
        case_sensitive=False,
    )

    environment: Environment = Environment.PROD
    """Defaults to production so that a missing setting never relaxes safety checks."""
    logging: LoggingSettings = LoggingSettings()
    storage: StorageSettings = StorageSettings()
    database: DatabaseSettings = DatabaseSettings()

    @property
    def log_strict(self) -> bool:
        if self.logging.strict is not None:
            return self.logging.strict
        return self.environment is not Environment.PROD


def load_settings() -> Settings:
    return Settings()
