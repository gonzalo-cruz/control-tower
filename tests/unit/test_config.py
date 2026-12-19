"""Unit tests for runtime settings validation and safe fallbacks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from control_tower.config import DEFAULT_DATABASE_URL, Settings

_ENV_NAMES = (
    "ADMIN_API_KEY",
    "APP_MODE",
    "DATABASE_URL",
    "DECISION_ENGINE",
    "DELTA_ROOT",
    "EXTERNAL_FEEDS_MODE",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_PROVIDER",
    "MLFLOW_TRACKING_URI",
    "POSTGRES_DB",
    "POSTGRES_PASSWORD",
    "POSTGRES_USER",
    "TYPESAFE_API_KEY",
)

_ADMIN_KEY = "a-very-long-operator-key-2026"
_DB_URL = "postgresql://tower:S3curePassw0rd@db.internal:5432/tower"
_PG_STRONG_AUTH = "S3cure@Passw0rd"
_PG_STRONG_AUTH_PLAIN = "S3curePassw0rd"


def make_settings(**overrides: Any) -> Settings:
    """Build settings from explicit values after env isolation."""
    return Settings(**overrides)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep tests independent from local ``.env`` files and shell variables."""
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def test_defaults_are_safe_and_offline_ready() -> None:
    settings = make_settings()

    assert settings.app_mode == "replay"
    assert settings.external_feeds_mode == "snapshot"
    assert settings.decision_engine == "deterministic"
    assert settings.effective_decision_engine == "deterministic"
    assert settings.admin_api_key is None
    assert settings.llm_api_key is None
    assert settings.typesafe_api_key is None
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.delta_root == Path("data/delta")
    assert settings.mlflow_tracking_uri == "http://localhost:5000"


def test_env_vars_populate_modes_and_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_MODE", "live")
    monkeypatch.setenv("EXTERNAL_FEEDS_MODE", "live")
    monkeypatch.setenv("DECISION_ENGINE", "llm")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_API_KEY", "sk-live-0123456789abcdef")
    monkeypatch.setenv("ADMIN_API_KEY", _ADMIN_KEY)
    monkeypatch.setenv("DATABASE_URL", _DB_URL)
    monkeypatch.setenv("DELTA_ROOT", "/var/lib/control-tower/delta")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow:5000/")

    settings = Settings()

    assert settings.app_mode == "live"
    assert settings.external_feeds_mode == "live"
    assert settings.effective_decision_engine == "llm"
    assert settings.delta_root == Path("/var/lib/control-tower/delta")
    assert settings.mlflow_tracking_uri == "http://mlflow:5000"


def test_blank_env_values_fall_back_to_safe_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("APP_MODE", "EXTERNAL_FEEDS_MODE", "DECISION_ENGINE"):
        monkeypatch.setenv(name, "   ")
    for name in ("LLM_PROVIDER", "LLM_API_KEY", "TYPESAFE_API_KEY", "ADMIN_API_KEY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("DELTA_ROOT", "")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "")

    settings = Settings()

    assert settings.app_mode == "replay"
    assert settings.external_feeds_mode == "snapshot"
    assert settings.decision_engine == "deterministic"
    assert settings.llm_provider == "deepseek"
    assert settings.llm_api_key is None
    assert settings.typesafe_api_key is None
    assert settings.admin_api_key is None
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.delta_root == Path("data/delta")
    assert settings.mlflow_tracking_uri == "http://localhost:5000"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("app_mode", "production", "app_mode"),
        ("external_feeds_mode", "cached", "external_feeds_mode"),
        ("decision_engine", "rules", "decision_engine"),
        ("llm_provider", "mistral", "LLM_PROVIDER"),
        ("llm_base_url", "ftp://models.example/v1", "http:// or https://"),
        ("admin_api_key", "changeme", "ADMIN_API_KEY"),
        ("admin_api_key", "changeme-changeme", "ADMIN_API_KEY"),
        ("admin_api_key", "short-key", "ADMIN_API_KEY"),
        ("llm_api_key", "your-api-key", "placeholder"),
        ("llm_api_key", "sk-changeme", "placeholder"),
        ("llm_api_key", "changeme1", "placeholder"),
        ("llm_api_key", "sk-your-api-key", "placeholder"),
        ("llm_api_key", "  CHANGEME  ", "placeholder"),
        ("typesafe_api_key", "secret", "placeholder"),
    ],
)
def test_rejects_invalid_or_insecure_values(
    field: str, value: str, message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        make_settings(**{field: value})


def test_missing_api_keys_fall_back_to_deterministic_engine() -> None:
    assert make_settings(decision_engine="jev").effective_decision_engine == (
        "deterministic"
    )
    llm_without_key = make_settings(decision_engine="llm")
    assert llm_without_key.effective_decision_engine == "deterministic"
    assert not llm_without_key.llm_adapter.configured


def test_provider_keys_enable_selected_engine() -> None:
    jev = make_settings(decision_engine="jev", typesafe_api_key="tsk-live-0123456789")
    assert jev.effective_decision_engine == "jev"

    llm = make_settings(decision_engine="llm", llm_api_key="sk-live-0123456789")
    assert llm.effective_decision_engine == "llm"
    assert llm.llm_adapter.configured


def test_llm_adapter_presets_for_deepseek_gpt_and_claude() -> None:
    deepseek = make_settings().llm_adapter
    assert deepseek.provider == "deepseek"
    assert deepseek.base_url == "https://api.deepseek.com/v1"
    assert deepseek.model == "deepseek-chat"

    openai = make_settings(llm_provider="gpt").llm_adapter
    assert openai.provider == "openai"
    assert openai.base_url == "https://api.openai.com/v1"
    assert openai.model == "gpt-4.1-mini"

    anthropic = make_settings(llm_provider="claude").llm_adapter
    assert anthropic.provider == "anthropic"
    assert anthropic.base_url == "https://api.anthropic.com/v1"
    assert anthropic.model.startswith("claude")

    custom = make_settings(
        llm_provider="openai",
        llm_base_url="http://vllm.internal:8000/v1/",
        llm_model="qwen3-instruct",
    ).llm_adapter
    assert custom.base_url == "http://vllm.internal:8000/v1"
    assert custom.model == "qwen3-instruct"


def test_live_mode_requires_admin_key() -> None:
    with pytest.raises(ValidationError, match="ADMIN_API_KEY"):
        make_settings(app_mode="live", database_url=_DB_URL)


def test_live_mode_rejects_default_database_credentials() -> None:
    with pytest.raises(ValidationError, match="password-protected"):
        make_settings(app_mode="live", admin_api_key=_ADMIN_KEY)

    with pytest.raises(ValidationError, match="password-protected"):
        make_settings(
            app_mode="live",
            admin_api_key=_ADMIN_KEY,
            database_url="postgresql://tower:postgres@db:5432/tower",
        )

    with pytest.raises(ValidationError, match="password-protected"):
        make_settings(
            app_mode="live",
            admin_api_key=_ADMIN_KEY,
            database_url="postgresql://tower:changeme%31@db:5432/tower",
        )


def test_live_mode_accepts_secure_postgres_password_without_database_url() -> None:
    settings = make_settings(
        app_mode="live",
        admin_api_key=_ADMIN_KEY,
        postgres_password=_PG_STRONG_AUTH,
    )

    assert settings.app_mode == "live"
    assert settings.database_url == (
        "postgresql://control_tower:S3cure%40Passw0rd@localhost:5432/control_tower"
    )


def test_live_mode_rejects_passwordless_database_url_despite_postgres_password() -> (
    None
):
    with pytest.raises(ValidationError, match="password-protected"):
        make_settings(
            app_mode="live",
            admin_api_key=_ADMIN_KEY,
            database_url="postgresql://tower@db:5432/tower",
            postgres_password=_PG_STRONG_AUTH_PLAIN,
        )


def test_live_mode_treats_explicit_database_url_as_authoritative() -> None:
    settings = make_settings(
        app_mode="live",
        admin_api_key=_ADMIN_KEY,
        database_url=_DB_URL,
    )

    assert settings.database_url == _DB_URL


def test_live_mode_rejects_non_postgres_database_scheme() -> None:
    with pytest.raises(ValidationError, match="password-protected PostgreSQL"):
        make_settings(
            app_mode="live",
            admin_api_key=_ADMIN_KEY,
            database_url="sqlite:///local.db",
            postgres_password=_PG_STRONG_AUTH_PLAIN,
        )


def test_live_mode_accepts_postgres_scheme_with_embedded_password() -> None:
    settings = make_settings(
        app_mode="live",
        admin_api_key=_ADMIN_KEY,
        database_url="postgres://tower:S3curePassw0rd@db:5432/tower",
    )

    assert settings.app_mode == "live"


def test_live_mode_requires_key_for_selected_model_engine() -> None:
    with pytest.raises(ValidationError, match="TYPESAFE_API_KEY"):
        make_settings(
            app_mode="live",
            admin_api_key=_ADMIN_KEY,
            database_url=_DB_URL,
            decision_engine="jev",
        )

    with pytest.raises(ValidationError, match="LLM_API_KEY"):
        make_settings(
            app_mode="live",
            admin_api_key=_ADMIN_KEY,
            database_url=_DB_URL,
            decision_engine="llm",
        )


def test_live_mode_accepts_complete_secure_configuration() -> None:
    settings = make_settings(
        app_mode="live",
        admin_api_key=_ADMIN_KEY,
        database_url=_DB_URL,
        decision_engine="llm",
        llm_api_key="sk-live-0123456789abcdef",
    )

    assert settings.app_mode == "live"
    assert settings.effective_decision_engine == "llm"


def test_secrets_are_masked_in_repr_and_dumps() -> None:
    llm_key_value = "sk-live-0123456789abcdef"
    settings = make_settings(
        admin_api_key=_ADMIN_KEY,
        llm_api_key=llm_key_value,
        typesafe_api_key="tsk-live-0123456789",
    )

    rendered = f"{settings!r} {settings.model_dump()}"
    assert llm_key_value not in rendered
    assert _ADMIN_KEY not in rendered
    assert "tsk-live-0123456789" not in rendered


def test_delta_layer_paths_derive_from_root() -> None:
    settings = make_settings(delta_root="/srv/control-tower/delta")

    assert settings.delta_bronze_dir == Path("/srv/control-tower/delta/bronze")
    assert settings.delta_silver_dir == Path("/srv/control-tower/delta/silver")
    assert settings.delta_gold_dir == Path("/srv/control-tower/delta/gold")


def test_delta_root_expands_user_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DELTA_ROOT", "~/delta")

    settings = Settings()

    assert settings.delta_root == tmp_path / "delta"
    assert settings.delta_bronze_dir == tmp_path / "delta" / "bronze"
