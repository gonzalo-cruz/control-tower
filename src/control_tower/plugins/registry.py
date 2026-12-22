"""Entry-point discovery and validation for the local Plugin Kit (D25)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Any

from pydantic import BaseModel, ConfigDict

from .protocol import (
    PLUGIN_ENTRY_POINT_GROUP,
    PluginError,
    PluginProtocol,
    PluginRegistryError,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")


@dataclass(frozen=True)
class RegisteredPlugin:
    """One entry-point plugin instance plus its registration metadata."""

    name: str
    entry_point: str
    plugin: PluginProtocol


class PluginSummary(BaseModel):
    """Public metadata shown by ``plugins list``."""

    model_config = _FROZEN

    name: str
    version: str
    description: str
    enabled: bool
    entry_point: str


class PluginValidationResult(BaseModel):
    """Outcome of validating one plugin's metadata and configuration."""

    model_config = _FROZEN

    name: str
    version: str
    entry_point: str
    enabled: bool
    ok: bool
    config_json: str = "{}"
    errors: tuple[str, ...] = ()


def _iter_entry_points() -> tuple[EntryPoint, ...]:
    """Return deterministic entry points registered for local plugins."""
    discovered = entry_points(group=PLUGIN_ENTRY_POINT_GROUP)
    return tuple(sorted(discovered, key=lambda item: item.name))


def _instantiate(entry_point: EntryPoint) -> PluginProtocol:
    """Load and instantiate an entry point, enforcing the plugin protocol."""
    try:
        loaded: Any = entry_point.load()
    except Exception as exc:
        raise PluginRegistryError(
            f"Failed to load plugin entry point {entry_point.name!r}: {exc}"
        ) from exc
    instance: Any = loaded() if isinstance(loaded, type) else loaded
    if not isinstance(instance, PluginProtocol):
        raise PluginRegistryError(
            f"Plugin {entry_point.name!r} does not satisfy PluginProtocol"
        )
    if instance.name != entry_point.name:
        raise PluginRegistryError(
            f"Plugin entry point {entry_point.name!r} declares mismatched name "
            f"{instance.name!r}"
        )
    if not instance.version.strip() or not instance.description.strip():
        raise PluginRegistryError(
            f"Plugin {instance.name!r} must declare version and description"
        )
    if not issubclass(instance.config_model, BaseModel):
        raise PluginRegistryError(
            f"Plugin {instance.name!r} config_model must be a Pydantic model"
        )
    return instance


def discover_plugins() -> dict[str, RegisteredPlugin]:
    """Discover local plugins through the ``control_tower.plugins`` group."""
    registry: dict[str, RegisteredPlugin] = {}
    for entry_point in _iter_entry_points():
        if entry_point.name in registry:
            raise PluginRegistryError(
                f"Duplicate plugin entry point name: {entry_point.name!r}"
            )
        plugin = _instantiate(entry_point)
        registry[entry_point.name] = RegisteredPlugin(
            name=entry_point.name,
            entry_point=f"{entry_point.value}",
            plugin=plugin,
        )
    return registry


def resolve_enabled_plugins(
    enabled_names: Sequence[str],
    registry: Mapping[str, RegisteredPlugin],
) -> tuple[RegisteredPlugin, ...]:
    """Return enabled plugins in configured order or fail on unknown names."""
    unknown = [name for name in enabled_names if name not in registry]
    if unknown:
        joined = ", ".join(sorted(set(unknown)))
        raise PluginRegistryError(
            f"ENABLED_PLUGINS references unknown plugin(s): {joined}"
        )
    return tuple(registry[name] for name in enabled_names)


def list_plugins(
    registry: Mapping[str, RegisteredPlugin],
    enabled_names: Sequence[str],
) -> tuple[PluginSummary, ...]:
    """Build deterministic list rows with enabled flags."""
    enabled = set(enabled_names)
    return tuple(
        PluginSummary(
            name=record.name,
            version=record.plugin.version,
            description=record.plugin.description,
            enabled=record.name in enabled,
            entry_point=record.entry_point,
        )
        for record in registry.values()
    )


def validate_plugin(
    record: RegisteredPlugin,
    *,
    enabled: bool,
    environ: Mapping[str, str] | None = None,
) -> PluginValidationResult:
    """Validate metadata, defaults and environment config for one plugin."""
    errors: list[str] = []
    config_json = "{}"
    plugin = record.plugin
    try:
        default_config = plugin.validate_config()
        config_json = json.dumps(
            default_config.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        loaded_config = plugin.load_config(environ)
        config_json = json.dumps(
            loaded_config.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        if not isinstance(loaded_config, plugin.config_model):
            errors.append("config did not validate against declared config_model")
    except PluginError as exc:
        errors.append(str(exc))
    except Exception as exc:
        errors.append(f"unexpected validation error: {exc}")
    if not callable(getattr(plugin, "execute", None)):
        errors.append("plugin execute method is not callable")
    return PluginValidationResult(
        name=record.name,
        version=plugin.version,
        entry_point=record.entry_point,
        enabled=enabled,
        ok=not errors,
        config_json=config_json,
        errors=tuple(errors),
    )


def validate_plugins(
    registry: Mapping[str, RegisteredPlugin],
    enabled_names: Sequence[str],
    *,
    selected: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[PluginValidationResult, ...]:
    """Validate selected (or all) plugins plus unknown enabled references."""
    enabled = set(enabled_names)
    unknown_enabled = [name for name in enabled_names if name not in registry]
    unknown_selected = (
        [name for name in selected if name not in registry] if selected else []
    )
    if unknown_enabled or unknown_selected:
        unknown = sorted(set(unknown_enabled) | set(unknown_selected))
        raise PluginRegistryError("Unknown plugin name(s): " + ", ".join(unknown))
    targets = (
        [registry[name] for name in selected] if selected else list(registry.values())
    )
    return tuple(
        validate_plugin(record, enabled=record.name in enabled, environ=environ)
        for record in targets
    )


__all__ = [
    "PluginSummary",
    "PluginValidationResult",
    "RegisteredPlugin",
    "discover_plugins",
    "list_plugins",
    "resolve_enabled_plugins",
    "validate_plugin",
    "validate_plugins",
]
