from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal, override

import yaml
from dotenv import load_dotenv
from pydantic import (
    AliasChoices,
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
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

_APP_NAME = "ezcareer-harness"

_ROOT_PATH = Path(__file__).resolve().parents[2]
_DEFAULT_TOML = _ROOT_PATH / "config.toml"
_DEFAULT_ENV_FILE = _ROOT_PATH / ".env"

load_dotenv(_DEFAULT_ENV_FILE, override=False)

Env = Literal["dev", "staging", "prod"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["json", "console"]

Instrumentation = Literal["langchain"]

Family = Literal["claude", "glm", "openai"]
"""A model family, which picks the provider its models run on"""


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
    """Execution environment

    dev: Local device development environment
    staging: Environment for integration and testing
    prod: Production environment
    """

    version: str = "0.1.0"
    """Application's version"""

    cors_origin: list[str] = ["*"]
    """Origins allowed to call the API"""

    route_prefix: str = "/ezcareer"
    """FastAPI router prefix, matching the `tailscale serve` path"""

    public_url: str = "http://127.0.0.1:8200"
    """Origin clients reach the server at, written into A2A agent cards"""

    host: str = "127.0.0.1"
    """Host address to bind the server to"""

    port: int = 8200
    """Port to listen on"""

    workers: int = 1
    """Number of uvicorn worker processes"""

    log_level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    """Uvicorn log level"""

    access_log: bool = True
    """Enable uvicorn access log"""

    @field_validator("cors_origin", mode="before")
    @classmethod
    def _cors_processor(cls, v: object) -> object:
        return _split_csv(v)


class TraceRedactionSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    hide_inputs: bool = False
    """Hide everything a span received: the input value (replaced with
    "__REDACTED__"), LLM input messages, prompts, tool definitions and input
    images"""

    hide_outputs: bool = False
    """Hide everything a span produced: the output value (replaced with
    "__REDACTED__"), LLM output messages, choices and output images"""

    hide_input_messages: bool = False
    """Drop LLM input messages from spans, keeping the span's input value"""

    hide_output_messages: bool = False
    """Drop LLM output messages from spans, keeping the span's output value"""

    hide_input_text: bool = False
    """Redact only the text of LLM input messages, keeping roles and message
    structure"""

    hide_output_text: bool = False
    """Redact only the text of LLM output messages, keeping roles and message
    structure"""

    hide_input_images: bool = False
    """Drop images from LLM input messages"""

    hide_embedding_vectors: bool = False
    """Redact embedding vectors"""

    hide_embeddings_text: bool = False
    """Redact the text that was embedded"""

    hide_llm_invocation_parameters: bool = False
    """Drop LLM invocation parameters, e.g. model name, temperature and max
    tokens"""

    base64_image_max_length: int = 32_000
    """Maximum length of a base64 image data URI kept on a span; longer
    images are redacted"""


class ObservabilitySettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    service_name: str = _APP_NAME
    """Application service name"""

    log_level: LogLevel = "INFO"
    """Application log level"""

    log_format: LogFormat = "json"
    """Logging format"""

    tracing_enabled: bool = False
    """Whether to export traces over OTLP

    If enabled, otlp_endpoint must be supplied
    """

    metrics_enabled: bool = False
    """Whether to export metrics over OTLP

    If enabled, otlp_endpoint must be supplied
    """

    metrics_export_interval_ms: int = Field(default=60_000, gt=0)
    """Interval between metric exports in milliseconds"""

    otlp_endpoint: HttpUrl | None = None
    """OTLP HTTP base endpoint shared by traces and metrics,
    e.g. http://localhost:4318"""

    otlp_headers: SecretStr | None = None
    """OTLP headers as comma separated key=value pairs,
    ignored when neither tracing nor metrics is enabled"""

    instrumentations: tuple[Instrumentation, ...] = ()
    """OpenInference instrumentations to enable when tracing is on"""

    trace_redaction: TraceRedactionSettings = TraceRedactionSettings()
    """What instrumented spans hide or redact"""

    @model_validator(mode="after")
    def _exporters_require_endpoint(self) -> ObservabilitySettings:
        for signal, enabled in (
            ("tracing", self.tracing_enabled),
            ("metrics", self.metrics_enabled),
        ):
            if enabled and self.otlp_endpoint is None:
                raise ValueError(
                    f"observability.{signal}_enabled is True but otlp_endpoint is not set"
                )
        return self


class AgentSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str
    """Agent name, such as career-consultant"""

    path: Path
    """The agent's profile.yaml, relative to the app folder; its folder holds
    prompts/ and skills/"""

    family: Family
    """Model family the model belongs to, such as glm, which picks its provider"""

    model: str
    """Exact model the agent runs on, such as glm-5.3; one [models] offers"""

    @field_validator("path")
    @classmethod
    def _from_app_folder(cls, path: Path) -> Path:
        """Reads a relative path from the app folder"""
        return path if path.is_absolute() else _ROOT_PATH / path


class GraphProfile(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str
    """Graph name, such as edit"""

    path: Path
    """The graph's profile.yaml of tunable settings, such as which checks run and
    its recursion limits, relative to the app folder"""

    @property
    def folder(self) -> Path:
        """The graph's harness folder: profile.yaml and every other file the graph
        reads, such as prompts"""
        return self.path.parent

    @field_validator("path")
    @classmethod
    def _from_app_folder(cls, path: Path) -> Path:
        """Reads a relative path from the app folder"""
        return path if path.is_absolute() else _ROOT_PATH / path

    def load[T: BaseModel](self, model: type[T]) -> T:
        """Reads the profile into the graph's own model of it"""
        return model.model_validate(yaml.safe_load(self.path.read_text()))


class ArtifactServiceSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: HttpUrl = HttpUrl("http://127.0.0.1:8210/artifact-service")
    """artifact-service's base URL, route prefix included"""

    timeout_seconds: float = Field(default=120, gt=0)
    """Longest one render may take"""

    retries: int = Field(default=3, ge=0)
    """Times a request retries a connection that fails to open"""


class EmailSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_threads: int = Field(default=20, gt=0)
    """Most threads one search_threads call shows the agent"""

    max_thread_messages: int = Field(default=6, gt=0)
    """Most messages of a thread read_thread shows the agent, the latest kept"""

    max_message_chars: int = Field(default=4000, gt=0)
    """Most characters of each message read_thread shows the agent, the rest cut"""

    max_free_slots: int = Field(default=12, gt=0)
    """Most free slots read_free_slots shows the agent, the earliest first"""


class PageCountPreservationSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    enabled: bool = True
    """Whether propose_changeset trims bullets to keep a document's page count"""

    max_bullet_trims: int = Field(default=5, ge=0)
    """Most bullets propose_changeset deletes to keep a document's page count"""


class DatabaseSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: SecretStr = SecretStr(
        "postgresql+psycopg://renderverse:renderverse@localhost:5432/renderverse"
    )
    """SQLAlchemy async URL on psycopg of the Postgres server ops-api shares"""

    schema_name: str = Field(default="ezcareer", pattern=r"^[a-z_][a-z0-9_]*$")
    """The schema that holds every table of the harness, created when missing"""

    pool_size: int = Field(default=5, gt=0)
    """Most connections each pool opens; a caller waits for a free one"""


class TaskSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    resume_window_seconds: float = Field(default=600, gt=0)
    """A taken-over agent task updated this recently resumes from its last
    checkpoint; an older one fails"""

    heartbeat_seconds: float = Field(default=10, gt=0)
    """How often a process marks the tasks it runs as alive"""

    dead_after_seconds: float = Field(default=30, gt=0)
    """A task whose owner has not marked it alive for this long is taken over"""

    sweep_seconds: float = Field(default=15, gt=0)
    """How often a process looks for tasks to take over"""

    thread_wait_seconds: float = Field(default=60, gt=0)
    """How long an agent run waits for an earlier run on its thread to stop before
    failing its task"""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EZCAREER_HARNESS_",
        env_nested_delimiter="__",
        env_file=str(_DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
        frozen=True,
        validate_default=True,
        toml_file=str(_DEFAULT_TOML),
        use_attribute_docstrings=True,
    )

    app: AppSettings = Field(default_factory=AppSettings)
    """Application and uvicorn server settings"""

    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)
    """Logging, tracing and metrics settings"""

    models: dict[Family, tuple[str, ...]] = {}
    """The models a user can pick, by family, read from config.toml's [models]"""

    agents: tuple[AgentSettings, ...] = ()
    """Every agent the app builds, read from config.toml's [[agents]] tables"""

    reasoning_effort: Literal["low", "medium", "high"] = "low"
    """How hard claude and openai models reason before answering"""

    harness_profiles: Path = _ROOT_PATH / "harness_profiles.yaml"
    """Each model's deepagents harness profile, by provider or provider:model,
    shared by every agent on that model; relative to the app folder"""

    @field_validator("harness_profiles")
    @classmethod
    def _paths_from_app_folder(cls, path: Path) -> Path:
        """Reads a relative path from the app folder"""
        return path if path.is_absolute() else _ROOT_PATH / path

    graph_profiles: tuple[GraphProfile, ...] = ()
    """Every graph's profile, read from config.toml's [[graph_profiles]] tables"""

    gateway_url: HttpUrl | None = Field(
        default=None, validation_alias=AliasChoices("AIGW_BASE_URL", "gateway_url")
    )
    """OpenAI-compatible gateway that serves the glm model family"""

    gateway_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("AIGW_API_KEY", "gateway_key"),
    )
    """Key for the model gateway"""

    artifact_service: ArtifactServiceSettings = Field(
        default_factory=ArtifactServiceSettings
    )
    """Where documents are printed"""

    email: EmailSettings = Field(default_factory=EmailSettings)
    """Limits on the email agents read"""

    page_count_preservation: PageCountPreservationSettings = Field(
        default_factory=PageCountPreservationSettings
    )
    """How propose_changeset keeps a document's page count"""

    stores: Literal["memory", "postgres"] = "memory"
    """Where tasks and checkpoints are kept: memory loses them when the process
    stops, postgres keeps them so threads last and a restart resumes its tasks"""

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    """The Postgres the postgres stores use"""

    tasks: TaskSettings = Field(default_factory=TaskSettings)
    """How each running task is owned, and taken over when its process dies"""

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
            TomlConfigSettingsSource(
                settings_cls,
                toml_file=os.environ.get("EZCAREER_HARNESS_CONFIG", _DEFAULT_TOML),
            ),
            file_secret_settings,
        )

    def offers(self, family: Family, model: str) -> bool:
        """Whether [models] offers model in family"""
        return model in self.models.get(family, ())

    @model_validator(mode="after")
    def _agents_run_offered_models(self) -> Settings:
        """Refuses an agent whose model [models] does not offer"""
        for agent in self.agents:
            if not self.offers(agent.family, agent.model):
                raise ValueError(
                    f"{agent.name} runs {agent.family} {agent.model}, which [models] does not offer"
                )
        return self

    def graph_profile(self, name: str) -> GraphProfile:
        """The profile of the graph with that name"""
        [profile] = [profile for profile in self.graph_profiles if profile.name == name]
        return profile


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get settings instance, singleton per process"""
    return Settings()


def reload_settings() -> Settings:
    """Reset settings instance"""
    get_settings.cache_clear()
    return get_settings()


__all__ = [
    "AgentSettings",
    "AppSettings",
    "ArtifactServiceSettings",
    "EmailSettings",
    "Family",
    "GraphProfile",
    "Instrumentation",
    "ObservabilitySettings",
    "PageCountPreservationSettings",
    "Settings",
    "TraceRedactionSettings",
    "get_settings",
    "reload_settings",
]
