from __future__ import annotations

from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, override
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from dotenv import load_dotenv
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

_APP_NAME = "ops-api"

_ROOT_PATH = Path(__file__).resolve().parents[2]
_DEFAULT_TOML = _ROOT_PATH / "config.toml"
_DEFAULT_ENV_FILE = _ROOT_PATH / ".env"

load_dotenv(_DEFAULT_ENV_FILE, override=False)

Env = Literal["dev", "staging", "prod"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["json", "console"]


def _split_csv(v: object) -> object:
    if isinstance(v, str):
        return [item.strip() for item in v.split(",") if item.strip()]
    return v


class AppSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str = _APP_NAME
    """Application name"""

    env: Env = "dev"
    """Execution environment"""

    version: str = "0.1.0"
    """Application's version"""

    cors_origin: Annotated[list[str], NoDecode] = ["*"]
    """Cors origins"""

    route_prefix: str = "/ops-api"
    """FastAPI router prefix, matching the `tailscale serve` path"""

    host: str = "127.0.0.1"
    """Host address to bind the server to"""

    port: int = 8100
    """Port to listen on"""

    workers: int = 1
    """Number of uvicorn worker processes"""

    log_level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    """Uvicorn log level"""

    access_log: bool = True
    """Enable uvicorn access log"""

    forwarded_allow_ips: str = "127.0.0.1"
    """Comma-separated addresses or networks whose X-Forwarded-For header gives the
    client address, as uvicorn's forwarded_allow_ips"""

    @field_validator("cors_origin", mode="before")
    @classmethod
    def _cors_processor(cls, v: object) -> object:
        return _split_csv(v)


class ArtifactSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: str = "http://127.0.0.1:8210/artifact-service"
    """artifact-service base URL, including its route prefix"""

    timeout_seconds: float = Field(default=60, gt=0)
    """How long a request may take; a render can take 30 seconds"""


class DocumentsSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_per_kind: int = Field(default=10, gt=0)
    """How many résumés, CVs or cover letters a user keeps at most, each"""

    match_cutoff: int = Field(default=70, ge=0, le=100)
    """How closely, from 0 to 100, a title must match the name a run asks for"""

    max_upload_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    """The largest résumé file a user may upload"""

    upload_types: frozenset[str] = frozenset(
        {
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }
    )
    """The media types an uploaded résumé may have: PDF or Word"""


class WorkerSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    lease_seconds: float = Field(default=60, gt=0)
    """How long a worker's claim on a row lasts unless it extends it"""

    heartbeat_seconds: float = Field(default=15, gt=0)
    """How often a worker extends the lease of the row it is processing"""

    poll_seconds: float = Field(default=2, gt=0)
    """How long a worker waits before looking for work again when none was due"""

    tick_seconds: float = Field(default=60, gt=0)
    """How often a worker queues the scheduled job runs that are due"""


class ProfileSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_export_bytes: int = Field(default=50 * 1024 * 1024, gt=0)
    """The largest profile export zip a user may upload"""

    max_unzipped_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    """The most an export's read files may unpack to"""

    export_types: frozenset[str] = frozenset(
        {"application/zip", "application/x-zip-compressed"}
    )
    """The media types an uploaded profile export may have"""

    match_cutoff: int = Field(default=85, ge=0, le=100)
    """How closely, from 0 to 100, an imported organisation or title must match an
    entry's to be an unsure match"""


class OAuthClientSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    label: str
    """The provider's name on the sign-in button, such as Google"""

    client_id: str = ""
    """OAuth client id; the provider is offered only when it is set"""

    client_secret: SecretStr = SecretStr("")
    """OAuth client secret"""

    scope: str
    """Space-separated scopes asked for at sign-in"""

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret.get_secret_value())


class OIDCSettings(OAuthClientSettings):
    config_url: str
    """OpenID Connect discovery document; Authlib reads the endpoints and keys from it"""

    scope: str = "openid email"
    """The ID token's subject and verified email"""


class GitHubSettings(OAuthClientSettings):
    label: str = "GitHub"
    """The provider's name on the sign-in button"""

    authorize_url: str = "https://github.com/login/oauth/authorize"
    """Where the user is sent to approve the sign-in"""

    access_token_url: str = "https://github.com/login/oauth/access_token"
    """Where the callback's code is exchanged for an access token"""

    api_base_url: str = "https://api.github.com/"
    """Where the user and user/emails endpoints are read from"""

    scope: str = "read:user user:email"
    """The account id, and its emails with their verified flags"""


class AuthSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    enabled: bool = False
    """Require a signed-in session on every request"""

    dev_email: str = "owner@localhost"
    """Who a request acts as while auth is disabled"""

    dev_timezone: str = "UTC"
    """The IANA time zone a request's messages are written in while auth is
    disabled"""

    web_url: str = "http://localhost:5174"
    """Where ops-web is served; OAuth callbacks and redirects go through it"""

    secret_key: SecretStr = SecretStr("")
    """Signs the short-lived OAuth state cookie and local storage's download URLs"""

    session_idle_days: int = Field(default=30, gt=0)
    """A session expires after this many days without a request"""

    oidc: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")], OIDCSettings] = (
        Field(default_factory=dict)
    )
    """Sign in with each OpenID Connect provider, keyed by the name in its URLs"""

    github: GitHubSettings = Field(default_factory=GitHubSettings)
    """Sign in with GitHub"""

    @field_validator("web_url", mode="after")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("oidc", mode="after")
    @classmethod
    def _names_free(cls, v: dict[str, OIDCSettings]) -> dict[str, OIDCSettings]:
        """Refuse an OIDC provider named password or github"""
        taken = {"password", "github"} & v.keys()
        if taken:
            raise ValueError(f"auth.oidc can't use the names {sorted(taken)}")
        return v

    @model_validator(mode="after")
    def _enabled_requires_key(self) -> AuthSettings:
        """Refuse enabled auth without a secret key of 32+ characters"""
        if not self.enabled:
            return self
        if len(self.secret_key.get_secret_value()) < 32:
            raise ValueError("auth.enabled needs auth.secret_key of 32+ characters")
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.web_url.startswith("https://")

    @property
    def provider_labels(self) -> dict[str, str]:
        """Each sign-in provider's button label by name, set up or not"""
        return {name: oidc.label for name, oidc in self.oidc.items()} | {
            "github": self.github.label
        }


class DatabaseSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: SecretStr = SecretStr(
        "postgresql+asyncpg://renderverse:renderverse@localhost:5432/renderverse"
    )
    """SQLAlchemy async URL; Supabase through the session pooler"""

    schema_name: str = Field(default="ops", pattern=r"^[a-z_][a-z0-9_]*$")
    """The schema that holds every table of ops-api, created when missing"""

    pool_size: int = Field(default=5, gt=0)
    """Most connections the engine opens; a session waits for a free one"""

    echo: bool = False
    """Log every SQL statement"""


class ModelPrice(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    provider: str
    """The model's family, such as claude"""

    model: str
    """The model, as ezcareer-harness names it"""

    effective_from: date
    """The first day the price applies"""

    input_per_mtok: Decimal = Field(ge=0)
    """USD per million uncached input tokens"""

    output_per_mtok: Decimal = Field(ge=0)
    """USD per million output tokens"""

    cache_read_per_mtok: Decimal = Field(ge=0)
    """USD per million input tokens read from the prompt cache"""

    cache_write_per_mtok: Decimal = Field(ge=0)
    """USD per million input tokens written to the prompt cache"""


class EzcareerSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: str = "http://127.0.0.1:8200/ezcareer"
    """ezcareer-harness base URL, including its route prefix"""

    timeout_seconds: float = Field(default=10, gt=0)
    """How long a request to ezcareer-harness may take"""

    run_timeout_seconds: float = Field(default=300, gt=0)
    """How long an agent or workflow run may take before it pauses or ends"""

    stream_retry_ms: int = Field(default=2000, gt=0)
    """How long a client waits before it reconnects to a broken stream"""

    replay_ttl_seconds: float = Field(default=60, gt=0)
    """How long a finished run can still be resumed"""

    run_poll_seconds: float = Field(default=5, gt=0)
    """How often a reader checks a run it heard nothing about, in case a notification
    was missed"""

    reconnect_seconds: float = Field(default=600, gt=0)
    """How long a run keeps reaching the harness again after losing it before it
    fails"""

    reconnect_initial_wait_seconds: float = Field(default=1, ge=0)
    """The wait before the second try to reach the harness again, doubling with
    each try after"""

    reconnect_max_wait_seconds: float = Field(default=30, ge=0)
    """The longest wait between two tries to reach the harness again"""

    stop_wait_seconds: float = Field(default=10, gt=0)
    """How long a new turn waits for a task ops-api gave up following to stop"""

    heartbeat_seconds: float = Field(default=10, gt=0)
    """How often a process marks the runs it owns as alive"""

    dead_after_seconds: float = Field(default=30, gt=0)
    """How long a run's process may miss its heartbeats before another takes it over"""

    sweep_seconds: float = Field(default=15, gt=0)
    """How often a process looks for runs whose process went quiet"""

    prices: list[ModelPrice] = []
    """Each model's list prices over time, which cost each model call"""

    event_stream: Literal["postgres", "valkey"] = "postgres"
    """Which keeps run events and wakes their readers: Postgres, or Valkey streams
    at valkey.url"""


class ValkeySettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: SecretStr = SecretStr("")
    """Valkey URL, such as valkey://host:6379/0; needed when ezcareer.event_stream is
    valkey"""


class JobsSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    source: Literal["jsearch"] = "jsearch"
    """The job source ops-api searches for the user"""


class JSearchSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: str = "https://jsearch.p.rapidapi.com/search-v2"
    """JSearch search endpoint on RapidAPI"""

    timeout_seconds: float = Field(default=30, gt=0)
    """Longest one request to JSearch may take"""

    retry_attempts: int = Field(default=3, gt=0)
    """Tries per page when JSearch rate-limits, fails or never answers"""

    retry_max_wait_seconds: float = Field(default=4, ge=0)
    """Longest wait between two tries"""

    encryption_key: SecretStr = SecretStr("")
    """Fernet key that encrypts stored JSearch API keys; saving a key needs it"""

    @field_validator("encryption_key", mode="after")
    @classmethod
    def _must_be_a_fernet_key(cls, v: SecretStr) -> SecretStr:
        """Fail at startup on a key Fernet cannot use, not on the first save"""
        if v.get_secret_value():
            Fernet(v.get_secret_value())
        return v


class GoogleSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    client_id: str = ""
    """OAuth client id for reading Gmail and Calendar; connecting Google needs it"""

    client_secret: SecretStr = SecretStr("")
    """OAuth client secret"""

    scopes: list[str] = Field(
        default_factory=lambda: [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/calendar.readonly",
            "https://www.googleapis.com/auth/calendar.events",
        ]
    )
    """The access Ops asks Google for: read and send Gmail, read Calendar and add events"""

    redirect_uri: str = "http://localhost:5174/ops-api/v1/integrations/google/callback"
    """Where Google sends the user back; must be listed on the OAuth client"""

    encryption_key: SecretStr = SecretStr("")
    """Fernet key that encrypts stored Google refresh tokens; connecting needs it"""

    inbox_query: str = (
        "newer_than:90d -category:promotions -category:social "
        "(subject:(application OR applying OR interview OR offer OR recruiter "
        'OR candidate OR "next steps") '
        "OR from:(greenhouse.io OR lever.co OR ashbyhq.com OR myworkday.com "
        "OR workablemail.com OR smartrecruiters.com))"
    )
    """Gmail search that picks the job-search emails Inbox lists"""

    inbox_limit: int = Field(default=25, gt=0)
    """How many of the newest matching emails Inbox lists"""

    calendar_max_days: int = Field(default=62, gt=0)
    """The longest range Calendar reads in one request"""

    calendar_max_events: int = Field(default=250, gt=0)
    """The most events Calendar asks Google for in one request"""

    interview_minutes: int = Field(default=60, gt=0)
    """How long an interview lasts when its email gives no end; the shortest free
    slot a reply offers"""

    thread_search_limit: int = Field(default=25, gt=0)
    """The most threads a run's thread search reads, whatever limit it asks for"""

    free_slot_days: int = Field(default=7, gt=0)
    """How many days from tomorrow a reply offers free slots in"""

    timeout_seconds: float = Field(default=10, gt=0)
    """How long a request to Google may take"""

    @field_validator("encryption_key", mode="after")
    @classmethod
    def _must_be_a_fernet_key(cls, v: SecretStr) -> SecretStr:
        """Fail at startup on a key Fernet cannot use, not on the first connect"""
        if v.get_secret_value():
            Fernet(v.get_secret_value())
        return v

    @property
    def configured(self) -> bool:
        """Whether the client id, secret and encryption key are all set"""
        return bool(
            self.client_id
            and self.client_secret.get_secret_value()
            and self.encryption_key.get_secret_value()
        )


class R2Settings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    account_id: str = ""
    """Cloudflare account that owns the bucket"""

    bucket: str = ""
    """The public bucket the portfolio site reads"""

    private_bucket: str = ""
    """The bucket uploads go to; never public"""

    access_key_id: SecretStr = SecretStr("")
    """R2 API token's access key id"""

    secret_access_key: SecretStr = SecretStr("")
    """R2 API token's secret"""

    @model_validator(mode="after")
    def _all_or_none(self) -> R2Settings:
        """Fail at startup when only some R2 settings are set"""
        missing = [name for name, value in self if not value]
        if 0 < len(missing) < len(type(self).model_fields):
            raise ValueError(f"storage.r2 is partly set; also set {', '.join(missing)}")
        return self

    @property
    def configured(self) -> bool:
        return bool(
            self.account_id
            and self.bucket
            and self.private_bucket
            and self.access_key_id.get_secret_value()
            and self.secret_access_key.get_secret_value()
        )


class StorageSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    local_dir: Path = _ROOT_PATH / ".data" / "storage"
    """Where public files are written while R2 is not set up"""

    local_private_dir: Path = _ROOT_PATH / ".data" / "uploads"
    """Where uploads are kept while R2 is not set up"""

    local_url: str = "http://127.0.0.1:8100"
    """Where browsers and artifact-service reach ops-api for local files' signed
    download URLs"""

    r2: R2Settings = Field(default_factory=R2Settings)
    """Cloudflare R2; used once every field is set"""


class PortfolioSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    site_url: str = ""
    """Where the portfolio site is served; empty when there is none"""


class ObservabilitySettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    service_name: str = _APP_NAME
    """Service name every log line is tagged with"""

    log_level: LogLevel = "INFO"
    """Application log level"""

    log_format: LogFormat = "json"
    """Logging format"""

    tracing_enabled: bool = False
    """Whether to export traces over OTLP

    If enabled, otlp_endpoint must be supplied
    """

    otlp_endpoint: HttpUrl | None = None
    """OTLP HTTP base endpoint, e.g. http://localhost:4318"""

    @model_validator(mode="after")
    def _tracing_requires_endpoint(self) -> ObservabilitySettings:
        if self.tracing_enabled and self.otlp_endpoint is None:
            raise ValueError(
                "observability.tracing_enabled is True but otlp_endpoint is not set"
            )
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPS_API_",
        env_nested_delimiter="__",
        env_file=str(_DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        frozen=True,
        validate_default=True,
        toml_file=str(_DEFAULT_TOML),
        use_attribute_docstrings=True,
    )

    app: AppSettings = Field(default_factory=AppSettings)
    """Server and HTTP settings"""

    artifact: ArtifactSettings = Field(default_factory=ArtifactSettings)
    """Where ops-api reaches artifact-service for templates and PDFs"""

    documents: DocumentsSettings = Field(default_factory=DocumentsSettings)
    """Limits on the documents a user keeps"""

    auth: AuthSettings = Field(default_factory=AuthSettings)
    """Sign-in and session settings"""

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    """Database connection settings"""

    ezcareer: EzcareerSettings = Field(default_factory=EzcareerSettings)
    """Where ops-api reaches ezcareer-harness"""

    valkey: ValkeySettings = Field(default_factory=ValkeySettings)
    """Valkey, which can keep run events"""

    jobs: JobsSettings = Field(default_factory=JobsSettings)
    """Which job source searches for the user"""

    jsearch: JSearchSettings = Field(default_factory=JSearchSettings)
    """Searching JSearch on each user's API key, which ops-api keeps"""

    google: GoogleSettings = Field(default_factory=GoogleSettings)
    """Reading the user's Gmail and Google Calendar"""

    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    """Leases, heartbeats and polling for ops-worker"""

    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)
    """Logging and tracing settings"""

    portfolio: PortfolioSettings = Field(default_factory=PortfolioSettings)
    """The portfolio site"""

    profile: ProfileSettings = Field(default_factory=ProfileSettings)
    """Imports into the profile"""

    storage: StorageSettings = Field(default_factory=StorageSettings)
    """Where published files are written"""

    @model_validator(mode="after")
    def _disabled_auth_only_in_local_dev(self) -> Settings:
        """Refuse disabled auth anywhere but app.env dev with a local auth.web_url"""
        if self.auth.enabled:
            return self
        host = urlsplit(self.auth.web_url).hostname
        if self.app.env != "dev" or host not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError(
                "auth.enabled is False, which needs app.env dev and a localhost "
                f"auth.web_url, not {self.app.env} and {self.auth.web_url}"
            )
        return self

    @model_validator(mode="after")
    def _valkey_stream_needs_a_url(self) -> Settings:
        """Refuse a Valkey event stream without valkey.url"""
        if (
            self.ezcareer.event_stream == "valkey"
            and not self.valkey.url.get_secret_value()
        ):
            raise ValueError(
                "ezcareer.event_stream is valkey, which needs OPS_API_VALKEY__URL"
            )
        return self

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get settings instance, singleton per process"""
    return Settings()


def reload_settings() -> Settings:
    """Reset settings instance"""
    get_settings.cache_clear()
    return get_settings()


__all__ = [
    "AppSettings",
    "ArtifactSettings",
    "AuthSettings",
    "DatabaseSettings",
    "DocumentsSettings",
    "EzcareerSettings",
    "GoogleSettings",
    "JSearchSettings",
    "JobsSettings",
    "ObservabilitySettings",
    "PortfolioSettings",
    "ProfileSettings",
    "R2Settings",
    "Settings",
    "StorageSettings",
    "ValkeySettings",
    "WorkerSettings",
    "get_settings",
    "reload_settings",
]
