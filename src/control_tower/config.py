"""Typed runtime settings for the Control Tower services and workers.

Secrets are held in ``SecretStr`` fields so they never leak through ``repr`` or
logs. Safe offline defaults (``replay``, ``snapshot`` feeds, deterministic
decisions, no API keys) let tests and local development start with an empty
environment. Unsafe combinations — live mode without a strong admin key, live
LLM/Jev engines without credentials, or default database credentials in live
mode — are rejected at validation time rather than at first request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import quote, unquote, urlparse

from pydantic import (
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

AppMode = Literal["replay", "live"]
ExternalFeedsMode = Literal["live", "snapshot"]
DecisionEngineName = Literal["jev", "llm", "deterministic"]
LLMProviderName = Literal["deepseek", "openai", "anthropic"]

_DEFAULT_POSTGRES_USER = "control_tower"
_DEFAULT_POSTGRES_AUTH = "control_tower"
_DEFAULT_POSTGRES_DB = "control_tower"
DEFAULT_DATABASE_URL = (
    f"postgresql://{_DEFAULT_POSTGRES_USER}:{_DEFAULT_POSTGRES_AUTH}"
    f"@localhost:5432/{_DEFAULT_POSTGRES_DB}"
)
DEFAULT_MLFLOW_TRACKING_URI = "http://localhost:5000"
DEFAULT_CORS_ALLOWED_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"
DEFAULT_ENABLED_PLUGINS: tuple[str, ...] = (
    "csv_topology_import",
    "webhook_events",
    "pdf_folder_watcher",
    "mock_erp_odata",
)
_PLUGIN_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_MIN_ADMIN_KEY_LENGTH = 16

_PLACEHOLDER_SECRETS = frozenset(
    {
        "admin",
        "default",
        "dev",
        "development",
        "test",
        "todo",
    }
)
# Normalized substrings catch prefixed/suffixed placeholders such as
# "sk-changeme", "changeme1" or "sk-your-api-key".
_PLACEHOLDER_MARKERS = (
    "changeme",
    "yourapikey",
    "yoursecret",
    "placeholder",
    "replaceme",
    "insertkey",
    "inserthere",
    "apikeyhere",
    "example",
    "dummy",
    "password",
    "secret",
)
_INSECURE_DB_PASSWORDS = frozenset(
    {
        "changeme",
        "change-me",
        "control_tower",
        "password",
        "postgres",
        "secret",
    }
)


def _looks_like_placeholder(value: str) -> bool:
    """Return whether ``value`` is a default, placeholder or example secret."""
    normalized = value.strip().lower()
    if normalized in _PLACEHOLDER_SECRETS:
        return True
    compact = "".join(char for char in normalized if char.isalnum())
    return any(marker in compact for marker in _PLACEHOLDER_MARKERS)


_PROVIDER_DEFAULTS: dict[LLMProviderName, tuple[str, str]] = {
    "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat"),
    "openai": ("https://api.openai.com/v1", "gpt-4.1-mini"),
    "anthropic": ("https://api.anthropic.com/v1", "claude-sonnet-4-5"),
}
_PROVIDER_ALIASES: dict[str, LLMProviderName] = {
    "anthropic": "anthropic",
    "claude": "anthropic",
    "deepseek": "deepseek",
    "gpt": "openai",
    "openai": "openai",
}

_LITERAL_DEFAULTS: dict[str, str] = {
    "app_mode": "replay",
    "decision_engine": "deterministic",
    "external_feeds_mode": "snapshot",
}


@dataclass(frozen=True, slots=True)
class OpenAICompatibleConfig:
    """Connection settings for an OpenAI-compatible chat completion client."""

    provider: LLMProviderName
    base_url: str
    model: str
    api_key: SecretStr | None = None

    @property
    def configured(self) -> bool:
        """Return whether the adapter has the credentials needed to call out."""
        return self.api_key is not None


class Settings(BaseSettings):
    """Validated environment configuration shared across the application.

    Environment variables use the upper-case field names (for example
    ``APP_MODE``); an optional local ``.env`` file is read when present.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_mode: AppMode = "replay"
    external_feeds_mode: ExternalFeedsMode = "snapshot"
    decision_engine: DecisionEngineName = "deterministic"

    # LLM adapter: DeepSeek by default, swap with LLM_PROVIDER=openai|gpt|claude.
    llm_provider: LLMProviderName = "deepseek"
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr | None = None
    typesafe_api_key: SecretStr | None = None
    admin_api_key: SecretStr | None = None

    # LLM Budget Guard & content-addressed cache (D24).
    llm_disabled: bool = False
    llm_max_calls_per_run: int = Field(default=6, ge=0, le=1000)
    llm_max_cost_per_run_eur: float = Field(default=0.05, ge=0.0, le=100.0)
    llm_daily_budget_eur: float = Field(default=1.0, ge=0.0, le=1000.0)
    llm_cache_enabled: bool = True
    llm_cache_dir: Path = Path("data/cache/llm")

    # Explicit DATABASE_URL is authoritative; when empty, the DSN is derived
    # from POSTGRES_* below so live mode validates and consumers use one value.
    database_url: str = ""
    postgres_user: str = _DEFAULT_POSTGRES_USER
    postgres_password: SecretStr = SecretStr(_DEFAULT_POSTGRES_AUTH)
    postgres_db: str = _DEFAULT_POSTGRES_DB

    delta_root: Path = Path("data/delta")
    addendum_watch_dir: Path = Path("data/addendum_inbox")
    addendum_watch_state_file: Path = Path("data/cache/addendum_watcher_state.json")
    mlflow_tracking_uri: str = DEFAULT_MLFLOW_TRACKING_URI
    cors_allowed_origins: str = DEFAULT_CORS_ALLOWED_ORIGINS
    rate_limit_requests_per_minute: int = Field(default=120, ge=1, le=10000)
    copilot_rate_limit_per_minute: int = Field(default=20, ge=1, le=10000)

    # Local trusted plugin kit (D25): comma-separated plugin entry-point names.
    enabled_plugins: str = ",".join(DEFAULT_ENABLED_PLUGINS)

    # Local trusted plugin kit (D25): comma-separated plugin entry-point names.
    enabled_plugins: str = ",".join(DEFAULT_ENABLED_PLUGINS)

    @field_validator(
        "app_mode", "decision_engine", "external_feeds_mode", mode="before"
    )
    @classmethod
    def _blank_literal_uses_default(cls, value: Any, info: ValidationInfo) -> Any:
        if isinstance(value, str) and not value.strip():
            field_name = info.field_name
            if field_name is None:
                return value
            return _LITERAL_DEFAULTS[field_name]
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalise_provider(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "deepseek"
        if isinstance(value, str):
            candidate = value.strip().lower()
            provider = _PROVIDER_ALIASES.get(candidate)
            if provider is None:
                allowed = ", ".join(sorted(_PROVIDER_ALIASES))
                raise ValueError(f"LLM_PROVIDER must be one of: {allowed}")
            return provider
        return value

    @field_validator("llm_base_url", "llm_model", mode="before")
    @classmethod
    def _strip_optional_string(cls, value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("llm_base_url")
    @classmethod
    def _validate_llm_base_url(cls, value: str) -> str:
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("LLM_BASE_URL must use http:// or https://")
        return value.rstrip("/") if value else value

    @field_validator("mlflow_tracking_uri", mode="before")
    @classmethod
    def _default_mlflow_uri(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_MLFLOW_TRACKING_URI
        if isinstance(value, str):
            return value.strip().rstrip("/")
        return value

    @field_validator(
        "delta_root",
        "llm_cache_dir",
        "addendum_watch_dir",
        "addendum_watch_state_file",
        mode="before",
    )
    @classmethod
    def _require_path_default(cls, value: Any, info: ValidationInfo) -> Any:
        defaults = {
            "addendum_watch_dir": Path("data/addendum_inbox"),
            "addendum_watch_state_file": Path("data/cache/addendum_watcher_state.json"),
            "llm_cache_dir": Path("data/cache/llm"),
            "delta_root": Path("data/delta"),
        }
        default = defaults.get(info.field_name or "", Path("data/delta"))
        if value is None or (isinstance(value, str) and not value.strip()):
            return default
        if isinstance(value, str):
            return Path(value.strip()).expanduser()
        if isinstance(value, Path):
            return value.expanduser()
        return value

    @field_validator(
        "delta_root",
        "llm_cache_dir",
        "addendum_watch_dir",
        "addendum_watch_state_file",
        mode="after",
    )
    @classmethod
    def _expand_path_fields(cls, value: Path) -> Path:
        return value.expanduser()

    @field_validator("llm_disabled", "llm_cache_enabled", mode="before")
    @classmethod
    def _blank_bool_uses_default(cls, value: Any, info: ValidationInfo) -> Any:
        if isinstance(value, str) and not value.strip():
            return info.field_name == "llm_cache_enabled"
        return value

    @field_validator("llm_max_calls_per_run", mode="before")
    @classmethod
    def _blank_max_calls_uses_default(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return 6
        return value

    @field_validator("llm_max_cost_per_run_eur", mode="before")
    @classmethod
    def _blank_max_cost_uses_default(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return 0.05
        return value

    @field_validator("llm_daily_budget_eur", mode="before")
    @classmethod
    def _blank_daily_budget_uses_default(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return 1.0
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def _blank_database_url_derives_from_postgres(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return ""
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("postgres_user", "postgres_db", mode="before")
    @classmethod
    def _blank_postgres_field_uses_default(
        cls, value: Any, info: ValidationInfo
    ) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            defaults = {
                "postgres_db": _DEFAULT_POSTGRES_DB,
                "postgres_user": _DEFAULT_POSTGRES_USER,
            }
            field_name = info.field_name
            if field_name is None:
                return value
            return defaults[field_name]
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("postgres_password", mode="before")
    @classmethod
    def _blank_postgres_password_uses_default(cls, value: Any) -> Any:
        if value is None:
            return _DEFAULT_POSTGRES_AUTH
        if isinstance(value, SecretStr):
            return value if value.get_secret_value().strip() else _DEFAULT_POSTGRES_AUTH
        if isinstance(value, str):
            return value.strip() or _DEFAULT_POSTGRES_AUTH
        return value

    @field_validator(
        "llm_api_key",
        "typesafe_api_key",
        "admin_api_key",
        mode="before",
    )
    @classmethod
    def _blank_secret_is_unset(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, SecretStr):
            return value if value.get_secret_value().strip() else None
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("llm_api_key", "typesafe_api_key")
    @classmethod
    def _reject_placeholder_provider_key(
        cls, value: SecretStr | None
    ) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if _looks_like_placeholder(raw):
            raise ValueError("API key looks like a placeholder; use a real credential")
        return value

    @field_validator("admin_api_key")
    @classmethod
    def _validate_admin_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if _looks_like_placeholder(raw) or len(raw) < _MIN_ADMIN_KEY_LENGTH:
            raise ValueError(
                "ADMIN_API_KEY must be a non-placeholder secret of at least "
                f"{_MIN_ADMIN_KEY_LENGTH} characters"
            )
        return value

    @model_validator(mode="after")
    def _validate_live_mode(self) -> Self:
        if not self.database_url:
            self.database_url = self._derive_database_url()
        if self.app_mode != "live":
            return self
        if self.admin_api_key is None:
            raise ValueError("APP_MODE=live requires a strong ADMIN_API_KEY")
        if self.decision_engine == "jev" and self.typesafe_api_key is None:
            raise ValueError(
                "DECISION_ENGINE=jev in live mode requires TYPESAFE_API_KEY"
            )
        if self.decision_engine == "llm" and self.llm_api_key is None:
            raise ValueError("DECISION_ENGINE=llm in live mode requires LLM_API_KEY")
        if self._uses_insecure_database_credentials():
            raise ValueError(
                "APP_MODE=live requires a password-protected PostgreSQL "
                "DATABASE_URL with a non-default password, or POSTGRES_PASSWORD "
                "set with DATABASE_URL empty"
            )
        return self

    @field_validator(
        "rate_limit_requests_per_minute",
        "copilot_rate_limit_per_minute",
        mode="before",
    )
    @classmethod
    def _blank_rate_limit_uses_default(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return 120 if info.field_name == "rate_limit_requests_per_minute" else 20
        return value

    @field_validator("enabled_plugins", mode="before")
    @classmethod
    def _blank_enabled_plugins_uses_default(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return ",".join(DEFAULT_ENABLED_PLUGINS)
        return value

    @field_validator("enabled_plugins")
    @classmethod
    def _validate_enabled_plugins(cls, value: str) -> str:
        names: list[str] = []
        for raw in value.split(","):
            name = raw.strip().lower()
            if not name:
                continue
            if not _PLUGIN_NAME_RE.fullmatch(name):
                raise ValueError(
                    "ENABLED_PLUGINS entries must be lower_snake_case plugin names; "
                    f"got {raw!r}"
                )
            if name not in names:
                names.append(name)
        if not names:
            raise ValueError("ENABLED_PLUGINS must name at least one plugin")
        return ",".join(names)

    @property
    def enabled_plugin_names(self) -> tuple[str, ...]:
        """Parse validated ``ENABLED_PLUGINS`` into ordered plugin names."""
        return tuple(name for name in self.enabled_plugins.split(",") if name)

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _blank_cors_uses_default(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return DEFAULT_CORS_ALLOWED_ORIGINS
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def _validate_cors_allowed_origins(cls, value: str) -> str:
        origins = [raw.strip().rstrip("/") for raw in value.split(",") if raw.strip()]
        if not origins:
            raise ValueError("CORS_ALLOWED_ORIGINS must list at least one origin")
        normalized: list[str] = []
        for origin in origins:
            if "*" in origin:
                raise ValueError(
                    "CORS_ALLOWED_ORIGINS must not contain wildcard origins"
                )
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(
                    f"Invalid CORS origin {origin!r}; expected http(s)://host[:port]"
                )
            if (
                parsed.username
                or parsed.password
                or parsed.path not in {"", "/"}
                or parsed.params
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    f"Invalid CORS origin {origin!r}; paths, credentials and queries "
                    "are not allowed"
                )
            if origin not in normalized:
                normalized.append(origin)
        return ",".join(normalized)

    @property
    def cors_origins(self) -> tuple[str, ...]:
        """Parse validated comma-separated ``CORS_ALLOWED_ORIGINS`` origins."""
        return tuple(
            origin.strip().rstrip("/")
            for origin in self.cors_allowed_origins.split(",")
            if origin.strip()
        )

    @property
    def effective_decision_engine(self) -> DecisionEngineName:
        """Resolve the engine to run, falling back when credentials are absent.

        Replay, CI and offline environments carry no provider keys. Selecting
        ``jev`` or ``llm`` there degrades to the deterministic engine instead of
        failing mid-incident; live mode rejects the missing key above.
        """
        if self.decision_engine == "jev" and self.typesafe_api_key is not None:
            return "jev"
        if self.decision_engine == "llm" and self.llm_api_key is not None:
            return "llm"
        return "deterministic"

    @property
    def llm_adapter(self) -> OpenAICompatibleConfig:
        """Build the OpenAI-compatible adapter config for the chosen provider."""
        default_base_url, default_model = _PROVIDER_DEFAULTS[self.llm_provider]
        return OpenAICompatibleConfig(
            provider=self.llm_provider,
            base_url=self.llm_base_url or default_base_url,
            model=self.llm_model or default_model,
            api_key=self.llm_api_key,
        )

    @property
    def delta_bronze_dir(self) -> Path:
        """Delta Bronze layer root."""
        return self.delta_root / "bronze"

    @property
    def delta_silver_dir(self) -> Path:
        """Delta Silver layer root."""
        return self.delta_root / "silver"

    @property
    def delta_gold_dir(self) -> Path:
        """Delta Gold layer root."""
        return self.delta_root / "gold"

    def _derive_database_url(self) -> str:
        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password.get_secret_value(), safe="")
        database = quote(self.postgres_db, safe="")
        return f"postgresql://{user}:{password}@localhost:5432/{database}"

    def _uses_insecure_database_credentials(self) -> bool:
        parsed = urlparse(self.database_url)
        if parsed.scheme not in {"postgres", "postgresql"}:
            return True
        raw_password = parsed.password
        if not raw_password:
            return True
        password = unquote(raw_password).strip().lower()
        return password in _INSECURE_DB_PASSWORDS or _looks_like_placeholder(password)
