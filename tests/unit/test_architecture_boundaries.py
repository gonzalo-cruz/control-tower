"""Poteto architectural boundary checks for the pure ``domain/`` package."""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOMAIN_DIR = PROJECT_ROOT / "src" / "control_tower" / "domain"

# LLM/agent frameworks, DB/lakehouse drivers, HTTP/web stacks and tracing SDKs
# are forbidden inside the pure mathematical core (D19).
BANNED_IMPORT_PREFIXES: tuple[str, ...] = (
    # LLM / agent frameworks
    "anthropic",
    "langchain",
    "langgraph",
    "langsmith",
    "litellm",
    "ollama",
    "openai",
    "typesafe",
    "typesafe_sdk",
    # Database / lakehouse drivers
    "asyncpg",
    "deltalake",
    "duckdb",
    "psycopg",
    "psycopg2",
    "pymysql",
    "sqlalchemy",
    "sqlite3",
    "sqlmodel",
    # HTTP / web / network
    "aiohttp",
    "fastapi",
    "http",
    "httpx",
    "requests",
    "starlette",
    "urllib",
    "urllib3",
    "uvicorn",
    # Observability SDKs (must stay at graph/API layer)
    "mlflow",
)

DYNAMIC_IMPORT_CALLS = frozenset({"__import__", "import_module"})


def _is_banned(module: str) -> bool:
    """Return whether ``module`` targets a banned top-level package."""
    return any(
        module == prefix or module.startswith(f"{prefix}.")
        for prefix in BANNED_IMPORT_PREFIXES
    )


def _static_imports(tree: ast.AST) -> set[str]:
    """Collect static import targets as dotted module names."""
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            targets.add(node.module)
            for alias in node.names:
                targets.add(f"{node.module}.{alias.name}")
    return targets


def _dynamic_imports(tree: ast.AST) -> set[str]:
    """Collect literal module names passed to dynamic import helpers."""
    targets: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        if name not in DYNAMIC_IMPORT_CALLS or not node.args:
            continue
        first_arg = node.args[0]
        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
            targets.add(first_arg.value)
    return targets


def find_banned_imports(source: str, filename: str = "<string>") -> list[str]:
    """Return banned import violations found in ``source`` via AST analysis."""
    tree = ast.parse(source, filename=filename)
    violations: list[str] = []
    for module in sorted(_static_imports(tree) | _dynamic_imports(tree)):
        if _is_banned(module):
            violations.append(f"{filename}: banned import {module!r}")
    return violations


def test_domain_package_is_non_empty() -> None:
    """The boundary test must never pass vacuously on an empty directory."""
    assert DOMAIN_DIR.is_dir(), f"Missing domain package: {DOMAIN_DIR}"
    assert list(DOMAIN_DIR.rglob("*.py")), f"No Python modules under {DOMAIN_DIR}"


def test_domain_imports_no_llm_db_or_http_libraries() -> None:
    """``src/control_tower/domain/`` stays pure Python + OR-Tools only."""
    violations: list[str] = []
    for path in sorted(DOMAIN_DIR.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        violations.extend(
            find_banned_imports(source, str(path.relative_to(PROJECT_ROOT)))
        )
    assert not violations, "Domain purity violation:\n" + "\n".join(violations)


def test_boundary_scanner_detects_known_violations() -> None:
    """Guardrail: the AST scanner itself rejects LLM, DB and HTTP imports."""
    sample = (
        "from langgraph.graph import StateGraph\n"
        "import httpx\n"
        "import psycopg\n"
        "from openai import OpenAI\n"
        "from importlib import import_module\n"
        "import_module('langchain_core.prompts')\n"
    )
    violations = find_banned_imports(sample, "synthetic.py")
    assert len(violations) >= 6
    assert all("banned import" in violation for violation in violations)


def test_boundary_scanner_allows_pure_domain_imports() -> None:
    """Guardrail: stdlib + OR-Tools + relative domain imports are allowed."""
    sample = (
        "from __future__ import annotations\n"
        "import math\n"
        "from dataclasses import dataclass\n"
        "from ortools.sat.python import cp_model\n"
        "from .models import Plan\n"
    )
    assert find_banned_imports(sample, "synthetic.py") == []
