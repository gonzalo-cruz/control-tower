"""Local trusted plugin contract for the Control Tower Plugin Kit (D25).

Plugins are versioned Python packages installed in the same locked environment
and discovered through the ``control_tower.plugins`` entry-point group. There is
no remote code loading, no sandbox and no outbound execution: the trust
boundary is the local repository and its dependency lockfile.

Each plugin declares its Pydantic config/request/result models and implements a
single ``execute`` entry point. Configuration comes from the global
``ENABLED_PLUGINS`` setting plus an optional ``PLUGIN_<NAME>_CONFIG`` JSON
environment variable validated against the plugin's own Pydantic config model.
"""

from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PLUGIN_ENTRY_POINT_GROUP = "control_tower.plugins"

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class PluginError(RuntimeError):
    """Base error for local plugin discovery, configuration and execution."""


class PluginConfigError(PluginError):
    """Raised when a plugin config cannot be parsed or validated."""


class PluginExecutionError(PluginError):
    """Raised when a plugin rejects a request payload or input artifact."""


class PluginRegistryError(PluginError):
    """Raised when entry-point discovery finds invalid or duplicate plugins."""


class PluginConfig(BaseModel):
    """Base strict immutable plugin configuration model."""

    model_config = _FROZEN


class PluginRequest(BaseModel):
    """Base strict immutable typed plugin request model."""

    model_config = _FROZEN


class PluginResult(BaseModel):
    """Base strict immutable typed plugin result model."""

    model_config = _FROZEN

    plugin: str = Field(min_length=1)
    dry_run: bool = True


ConfigT = TypeVar("ConfigT", bound=PluginConfig)


@runtime_checkable
class PluginProtocol(Protocol):
    """Contract every locally registered Control Tower plugin must satisfy."""

    name: str
    version: str
    description: str
    config_model: type[PluginConfig]
    request_model: type[PluginRequest]
    result_model: type[PluginResult]

    def validate_config(self, raw: Mapping[str, Any] | None = None) -> PluginConfig:
        """Validate a raw config mapping (or defaults) into the typed config."""

    def load_config(self, environ: Mapping[str, str] | None = None) -> PluginConfig:
        """Load config from environment overrides or plugin defaults."""

    def execute(
        self,
        request: PluginRequest,
        config: PluginConfig | None = None,
    ) -> PluginResult:
        """Execute a typed request without remote side effects."""


def plugin_config_env_var(plugin_name: str) -> str:
    """Return the environment variable holding one plugin's JSON config."""
    return f"PLUGIN_{plugin_name.upper()}_CONFIG"


class BasePlugin(ABC):
    """Shared strict config loading/coercion helpers for bundled plugins."""

    name: str
    version: str
    description: str
    config_model: type[PluginConfig] = PluginConfig
    request_model: type[PluginRequest] = PluginRequest
    result_model: type[PluginResult] = PluginResult

    def validate_config(self, raw: Mapping[str, Any] | None = None) -> PluginConfig:
        """Validate raw mapping into this plugin's Pydantic config model."""
        payload = dict(raw) if raw is not None else {}
        try:
            return self.config_model.model_validate(payload)
        except ValidationError as exc:
            raise PluginConfigError(f"{self.name}: invalid config: {exc}") from exc

    def load_config(self, environ: Mapping[str, str] | None = None) -> PluginConfig:
        """Load config from ``PLUGIN_<NAME>_CONFIG`` JSON or defaults."""
        env = os.environ if environ is None else environ
        variable = plugin_config_env_var(self.name)
        raw_text = env.get(variable, "").strip()
        if not raw_text:
            return self.validate_config()
        try:
            payload: Any = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise PluginConfigError(
                f"{self.name}: {variable} must be valid JSON: {exc}"
            ) from exc
        if not isinstance(payload, Mapping):
            raise PluginConfigError(
                f"{self.name}: {variable} must contain a JSON object"
            )
        return self.validate_config(payload)

    def resolve_config(
        self,
        config: PluginConfig | None,
        model: type[ConfigT],
    ) -> ConfigT:
        """Coerce an optional explicit config into the expected plugin model."""
        candidate = self.validate_config() if config is None else config
        if not isinstance(candidate, model):
            raise PluginExecutionError(
                f"{self.name}: expected {model.__name__}, "
                f"got {type(candidate).__name__}"
            )
        return candidate

    @abstractmethod
    def execute(
        self,
        request: PluginRequest,
        config: PluginConfig | None = None,
    ) -> PluginResult:
        """Execute one typed request and return a typed result."""
