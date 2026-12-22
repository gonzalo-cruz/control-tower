"""CLI entrypoint for ``uv run plugins list|validate`` (D25)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from pydantic import ValidationError

from control_tower.config import Settings

from .protocol import PluginError
from .registry import (
    PluginSummary,
    PluginValidationResult,
    discover_plugins,
    list_plugins,
    resolve_enabled_plugins,
    validate_plugins,
)


def _write(text: str) -> None:
    """Write a line to stdout without using banned ``print`` calls."""
    sys.stdout.write(text + "\n")


def _write_error(text: str) -> None:
    """Write a line to stderr."""
    sys.stderr.write(text + "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plugins",
        description="List and validate local trusted Control Tower plugins.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    list_parser = subparsers.add_parser("list", help="List discovered plugins.")
    list_parser.add_argument("--json", action="store_true", help="Emit JSON.")
    validate_parser = subparsers.add_parser(
        "validate", help="Validate plugin metadata and Pydantic config."
    )
    validate_parser.add_argument(
        "--plugin",
        action="append",
        dest="plugins",
        default=None,
        help="Validate only this plugin (repeatable).",
    )
    validate_parser.add_argument("--json", action="store_true", help="Emit JSON.")
    return parser


def _render_list(rows: Sequence[PluginSummary]) -> str:
    lines = ["NAME\tVERSION\tENABLED\tDESCRIPTION"]
    for row in rows:
        lines.append(
            f"{row.name}\t{row.version}\t"
            f"{'yes' if row.enabled else 'no'}\t{row.description}"
        )
    return "\n".join(lines)


def _render_validate(results: Sequence[PluginValidationResult]) -> str:
    lines: list[str] = []
    for result in results:
        status = "OK" if result.ok else "FAIL"
        enabled = "enabled" if result.enabled else "disabled"
        lines.append(
            f"{status}\t{result.name}\t{result.version}\t{enabled}\t"
            f"config={result.config_json}"
        )
        for error in result.errors:
            lines.append(f"  error: {error}")
    passed = sum(1 for result in results if result.ok)
    lines.append(f"validated={len(results)} passed={passed}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``plugins list`` or ``plugins validate`` and return an exit code."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        settings = Settings()
        registry = discover_plugins()
        enabled_names = settings.enabled_plugin_names
        if args.command == "list":
            resolve_enabled_plugins(enabled_names, registry)
            rows = list_plugins(registry, enabled_names)
            if args.json:
                payload = [row.model_dump(mode="json") for row in rows]
                _write(json.dumps(payload, sort_keys=True, indent=2))
            else:
                _write(_render_list(rows))
            return 0
        results = validate_plugins(
            registry,
            enabled_names,
            selected=args.plugins,
        )
    except (PluginError, ValidationError) as exc:
        _write_error(f"ERROR {exc}")
        return 1
    if args.json:
        payload = [result.model_dump(mode="json") for result in results]
        _write(json.dumps(payload, sort_keys=True, indent=2))
    else:
        _write(_render_validate(results))
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
