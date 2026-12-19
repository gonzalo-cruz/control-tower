"""Typed runtime settings for the Control Tower services and workers.

Secrets are held in ``SecretStr`` fields so they never leak through ``repr`` or
logs. Safe offline defaults (``replay``, ``snapshot`` feeds, deterministic
decisions, no API keys) let tests and local development start with an empty
environment. Unsafe combinations — live mode without a strong admin key, live
LLM/Jev engines without credentials, or default database credentials in live
mode — are rejected at validation time rather than at first request.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlparse

from pydantic import SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppMode = Literal["replay", "live"]
ExternalFeedsMode = Literal["live", "snapshot"]
DecisionEngineName = Literal["jev", "llm", "deterministic"]
LLMProviderName = Literal["deepseek", "openai", "anthropic"]

DEFAULT_DATABASE_URL = (
    "postgresql://control_tower:control_tower@localhost:5432/control_tower"
)
DEFAULT_MLFLOW_TRACKING_URI = "http://localhost:5000"

_MIN_ADMIN_KEY_LENGTH = 16

_PLACEHOLDER_SECRETS = frozenset(
    {
        "admin",
        "changeme",
        "change-me",
        "change_me",
        "default",
        "dev",
        "development",
        "example",
        "password",
        "secret",
        "test",
        "todo",
        "your-api-key",
    }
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

    database_url: str = DEFAULT_DATABASE_URL
    postgres_user: str = "control_tower"
    postgres_password: SecretStr = SecretStr("control_tower")
    postgres_db: str = "control_tower"

    delta_root: Path = Path("data/delta")
    mlflow_tracking_uri: str = DEFAULT_MLFLOW_TRACKING_URI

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

    @field_validator("delta_root", mode="before")
    @classmethod
    def _require_delta_root(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return Path("data/delta")
        if isinstance(value, str):
            return Path(value.strip())
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def _default_database_url(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_DATABASE_URL
        if isinstance(value, str):
            return value.strip()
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
        if raw.lower() in _PLACEHOLDER_SECRETS:
            raise ValueError("API key looks like a placeholder; use a real credential")
        return value

    @field_validator("admin_api_key")
    @classmethod
    def _validate_admin_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if raw.lower() in _PLACEHOLDER_SECRETS or len(raw) < _MIN_ADMIN_KEY_LENGTH:
            raise ValueError(
                "ADMIN_API_KEY must be a non-placeholder secret of at least "
                f"{_MIN_ADMIN_KEY_LENGTH} characters"
            )
        return value

    @model_validator(mode="after")
    def _validate_live_mode(self) -> Self:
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
                "APP_MODE=live requires non-default database credentials; set "
                "DATABASE_URL or POSTGRES_PASSWORD"
            )
        return self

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

    def _uses_insecure_database_credentials(self) -> bool:
        if self.database_url == DEFAULT_DATABASE_URL:
            return True
        parsed = urlparse(self.database_url)
        password = parsed.password or self.postgres_password.get_secret_value()
        return password.lower() in _INSECURE_DB_PASSWORDS
