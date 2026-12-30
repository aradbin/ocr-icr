"""Platform settings, loaded from environment variables (prefix ``OCRICR_``).

Nested settings use ``__``: ``OCRICR_LOGGING__LEVEL=DEBUG``. Settings are immutable after loading.
Secrets are never given defaults and are typed ``SecretStr`` so they do not appear in ``repr``.
Settings come from the environment only: no ``.env`` file is read implicitly.
"""

from __future__ import annotations

import ipaddress
import re
from enum import StrEnum
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ALLOWED_HOST: Final = re.compile(
    r"^(?=.{1,253}(?::|$))[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
    r"(?::[1-9][0-9]{0,4})?$"
)
"""A DNS name in lower case, optionally with a port (``cbs.bank.local:8443``)."""

_MODEL_REFERENCE: Final = (
    r"^[a-z][a-z0-9_]*(?:[.\-][a-z0-9_]+)*@(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$"
)
"""``<model id>@<version>``; safe as two path components."""


class Environment(StrEnum):
    DEV = "dev"
    TEST = "test"
    PROD = "prod"


class LoggingSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    strict: bool | None = None
    """Raise on unsafe log values. Default: on, except in production."""


class S3Settings(BaseModel):
    """S3-compatible storage: the bank's own, or bundled SeaweedFS (ADR 0004)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    endpoint_url: str = "https://s3.internal"
    bucket: str = "ocricr"
    region: str = "us-east-1"
    access_key_file: Path | None = None
    secret_key_file: Path | None = None
    ca_file: Path | None = None
    """CA bundle of the bank's PKI; required for https endpoints (never a public trust store)."""
    addressing_style: Literal["path", "virtual"] = "path"
    part_size_mb: int = Field(default=16, ge=5, le=512)
    """Objects larger than this are uploaded in parts of this size."""


class StorageSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: Literal["filesystem", "s3"] = "filesystem"
    filesystem_root: Path = Path("/var/lib/ocricr/objects")
    s3: S3Settings = S3Settings()


class KeySettings(BaseModel):
    """Key-encryption keys for envelope encryption (ADR 0021)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kek_file: Path = Path("/run/secrets/ocricr_kek")
    """Current key-encryption key: 32 bytes, base64. Wraps new data-encryption keys."""
    old_kek_files: tuple[Path, ...] = ()
    """Retired key-encryption keys, kept only to unwrap data keys created before a rotation."""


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


class IngestionSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decoder: Literal["service", "local"] = "service"
    """``service``: the isolated decoder container (ADR 0022). ``local``: a sandboxed child process
    of the worker, for development and tests only; refused in production."""
    decoder_socket: Path = Path("/run/ocricr/decoder/decoder.sock")
    malware_scanner: Literal["clamd", "off"] = "clamd"
    """``clamd``: every upload is scanned by ClamAV in its own container before anything decodes it
    (ADR 0041). ``off``: no scanning, for development and tests only; refused in production."""
    clamd_socket: Path = Path("/run/ocricr/clamav/clamd.sock")
    clamd_timeout_seconds: float = Field(default=120.0, ge=5.0, le=600.0)
    watch_root: Path | None = None
    """Watched-folder sources live in ``<watch_root>/<tenant id>/<folder>`` (ADR 0039). None: the
    worker watches no folders."""
    watch_poll_seconds: float = Field(default=10.0, ge=1.0, le=600.0)
    """A file is picked up once its size and modification time were the same in two polls."""


class PipelineSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    forms_source: Literal["registry", "directory"] = "registry"
    """Published Form Definitions come from the registry (maker-checker, ADR 0029); a directory
    of ``<form>/form.yaml`` is for development and tests only."""
    forms_dir: Path = Path("/var/lib/ocricr/forms")
    """With ``forms_source = "directory"``: every ``*/form.yaml`` below, for all tenants."""
    forms_refresh_seconds: float = Field(default=30.0, ge=1.0, le=3600.0)
    """How soon workers see a newly published or retired form."""
    cards_dir: Path | None = None
    """Definitions of identity cards (``<card>/form.yaml``) to read behind forms. They ship with
    the release; set by the image. Unset: attachments are not searched for cards."""
    accept_bitonal_scans: bool = False
    """Accept 1-bit black-and-white scans, with a warning. Far more of their values are read wrongly
    (ADR 0035 addendum), so they are refused unless an installation asks for them."""


class ReviewSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    one_person: bool = False
    """One person takes a form from upload to export (ADR 0050): every value is checked once, with
    no blind second key or QA sample, and a skipped value comes back to whoever skipped it. For
    the demo only; refused in production."""


class MlSettings(BaseModel):
    """Reading models (ADR 0045). All unset: no text is read by machine and people key every field.
    Once set, a model that fails any check stops the worker from starting."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    models_dir: Path | None = None
    """Signed models: ``<models_dir>/<model id>/<version>/``. Mounted read-only."""
    trusted_key_files: tuple[Path, ...] = ()
    """Ed25519 public keys (PEM) that model signatures are checked against. Keep them outside
    ``models_dir``: whoever can replace a model must not be able to replace the key."""
    text_model: str | None = Field(default=None, pattern=_MODEL_REFERENCE)
    """The model that reads text fields: ``<model id>@<version>``."""
    threads: int = Field(default=2, ge=1, le=64)
    """CPU threads per worker for one model run."""

    @model_validator(mode="after")
    def _complete(self) -> Self:
        parts = (self.models_dir is not None, bool(self.trusted_key_files), bool(self.text_model))
        if any(parts) and not all(parts):
            raise ValueError("set ml.models_dir, ml.trusted_key_files and ml.text_model together")
        if self.models_dir is not None:
            root = self.models_dir
            if not root.is_absolute():
                raise ValueError("ml.models_dir must be an absolute path")
            if any(k.is_relative_to(root) for k in self.trusted_key_files):
                raise ValueError("ml.trusted_key_files must be outside ml.models_dir")
        return self


class ExportSettings(BaseModel):
    """Export destinations (Phase 1 plan §5.15; ADR 0032). Nothing is exported until a
    destination is approved through maker-checker."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    drop_root: Path | None = None
    """File-drop destinations write to ``<drop_root>/<tenant id>/<folder>``. None: file-drop
    deliveries fail with ``drop_root_unset``."""
    webhook_allowed_hosts: tuple[str, ...] = ()
    """Hosts webhook destinations may name: ``host`` (any port) or ``host:port``, lower case.
    Set by the installation, not through the API: even approved destinations reach only these
    (T40). Empty: no webhook destination can be created or delivered to."""
    webhook_ca_file: Path | None = None
    """The bank's CA bundle for receivers' certificates; the system store if unset."""
    webhook_client_cert_file: Path | None = None
    """Client certificate (PEM) for destinations with ``mutual_tls``."""
    webhook_client_key_file: Path | None = None
    """Its private key (PEM), read from a file like every secret."""
    webhook_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    """Connect and read timeout of one delivery."""

    @field_validator("webhook_allowed_hosts")
    @classmethod
    def _hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for host in value:
            if not _ALLOWED_HOST.fullmatch(host):
                raise ValueError("webhook_allowed_hosts entries are 'host' or 'host:port'")
        return value

    @model_validator(mode="after")
    def _client_pair(self) -> Self:
        if (self.webhook_client_cert_file is None) != (self.webhook_client_key_file is None):
            raise ValueError("set both webhook_client_cert_file and webhook_client_key_file")
        return self


class WorkerSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metrics_address: str = "127.0.0.1"
    """Internal address for the Prometheus endpoint; never exposed outside the platform network."""
    metrics_port: int = Field(default=9464, ge=1, le=65535)
    audit_anchor_seconds: float = Field(default=600.0, ge=1.0, le=3600.0)
    """How often the audit chain heads are written to the log stream (plan §5.13: 10 minutes)."""


class ApiSettings(BaseModel):
    """The HTTP API (Phase 1 plan §5.9; ADR 0037). It listens on loopback behind nginx."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    address: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    metrics_address: str = "127.0.0.1"
    """Internal address for the Prometheus endpoint; never exposed outside the platform network."""
    metrics_port: int = Field(default=9465, ge=1, le=65535)
    trusted_proxies: tuple[str, ...] = ("127.0.0.1",)
    """Addresses whose X-Forwarded-For is believed (nginx)."""
    statement_timeout_ms: int = Field(default=5_000, ge=100, le=60_000)
    """Query timeout for request transactions, shorter than the workers' (T29)."""
    rate_limit_per_minute: int = Field(default=600, ge=1)
    """Sustained requests per user or API client (T29)."""
    rate_limit_burst: int = Field(default=60, ge=1)
    tls_cert_file: Path | None = None
    """Internal TLS (ADR 0033): the API's certificate (PEM, chain included), for nginx or any
    proxy in front of it to verify. Plain HTTP if unset (development, or a proxy on the host)."""
    tls_key_file: Path | None = None
    """Its private key (PEM), read from a file like every secret."""
    """Requests allowed at once before the sustained rate applies."""
    session_idle_minutes: int = Field(default=15, ge=1, le=120)
    """Approved default (plan §2 item 4): a session ends after 15 minutes without requests."""
    session_absolute_hours: int = Field(default=10, ge=1, le=24)
    """Approved default: a session ends 10 hours after sign-in, whatever happens."""
    max_page_size: int = Field(default=100, ge=1, le=1000)
    uploads_per_minute: int = Field(default=60, ge=1)
    """Files one user or API client may upload per minute (plan §5.4)."""
    max_pending_pages: int = Field(default=20_000, ge=1)
    """Pages of a tenant still being processed before new uploads are refused (plan §5.4)."""

    @model_validator(mode="after")
    def _api_tls(self) -> Self:
        if (self.tls_cert_file is None) != (self.tls_key_file is None):
            raise ValueError("set both api.tls_cert_file and api.tls_key_file")
        return self


class OidcSettings(BaseModel):
    """Sign-in through the bank's OpenID Connect provider (Phase 1 plan §5.10; ADR 0026)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    issuer: str
    """Exactly as the provider publishes it, e.g. ``https://idp.bank.local/realms/ocr``."""
    tenant: str = Field(pattern=r"^ten_[0-9a-f]{32}$")
    """The tenant this provider signs users into (one provider per tenant)."""
    client_id: str = Field(min_length=1, max_length=255)
    client_secret_file: Path
    redirect_uri: str
    """This app's callback, e.g. ``https://ocr.bank.local/api/v1/auth/callback``."""
    scopes: tuple[str, ...] = ("openid",)
    groups_claim: str = "groups"
    """ID-token claim listing the user's IdP groups (mapped to roles in step 11)."""
    mfa_acr_values: tuple[str, ...] = ()
    """Any of these ``acr`` values proves multi-factor sign-in."""
    mfa_amr_values: tuple[str, ...] = ()
    """Or any of these ``amr`` entries (e.g. ``otp``, ``hwk``)."""
    reauth_max_age_seconds: int = Field(default=300, ge=30, le=3600)
    """Sensitive actions need a sign-in this recent (``prompt=login`` with ``max_age``)."""
    clock_skew_seconds: int = Field(default=60, ge=0, le=300)
    ca_file: Path | None = None
    """The bank's CA for the IdP's certificate; the system store if unset."""
    http_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    allow_http: bool = False
    """Plain-HTTP provider URLs, for local development only; refused in production."""

    @model_validator(mode="after")
    def _openid_scope(self) -> Self:
        if "openid" not in self.scopes:
            raise ValueError("oidc.scopes must include 'openid'")
        return self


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
    keys: KeySettings = KeySettings()
    worker: WorkerSettings = WorkerSettings()
    ingestion: IngestionSettings = IngestionSettings()
    pipeline: PipelineSettings = PipelineSettings()
    review: ReviewSettings = ReviewSettings()
    ml: MlSettings = MlSettings()
    export: ExportSettings = ExportSettings()
    api: ApiSettings = ApiSettings()
    oidc: OidcSettings | None = None
    """Unset: no sign-in (protected routes answer 401). Required for a usable installation."""

    @model_validator(mode="after")
    def _production_api_tls(self) -> Self:
        """Production serves the API over plain HTTP only on loopback, behind a proxy on the same
        host; on any other address it needs its TLS certificate (ASVS V12.3.1, review finding 6)."""
        api = self.api
        plain = api.tls_cert_file is None
        if self.environment is Environment.PROD and plain and not _loopback(api.address):
            raise ValueError(
                "production refuses plain HTTP on a non-loopback address: "
                "set api.tls_cert_file and api.tls_key_file"
            )
        return self

    @model_validator(mode="after")
    def _production_scans_uploads(self) -> Self:
        if self.environment is Environment.PROD and self.ingestion.malware_scanner == "off":
            raise ValueError("ingestion.malware_scanner 'off' is refused in production (ADR 0041)")
        return self

    @model_validator(mode="after")
    def _production_two_people(self) -> Self:
        if self.environment is Environment.PROD and self.review.one_person:
            raise ValueError("review.one_person is refused in production (ADR 0050)")
        return self

    @model_validator(mode="after")
    def _production_sign_in(self) -> Self:
        if self.environment is Environment.PROD and self.oidc is not None:
            oidc = self.oidc
            if oidc.allow_http:
                raise ValueError("oidc.allow_http is refused in production")
            if not (oidc.mfa_acr_values or oidc.mfa_amr_values):
                raise ValueError(
                    "production sign-in requires MFA: set oidc.mfa_acr_values or mfa_amr_values"
                )
            for url in (oidc.issuer, oidc.redirect_uri):
                if not url.startswith("https://"):
                    raise ValueError("oidc issuer and redirect_uri must be https in production")
        return self

    @property
    def log_strict(self) -> bool:
        if self.logging.strict is not None:
            return self.logging.strict
        return self.environment is not Environment.PROD


def _loopback(address: str) -> bool:
    if address == "localhost":
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def load_settings() -> Settings:
    return Settings()
