"""Poteto architectural boundary checks for the pure ``domain/`` package."""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOMAIN_DIR = PROJECT_ROOT / "src" / "control_tower" / "domain"
SOURCE_SUFFIXES = frozenset({".py", ".pyi"})

# LLM/agent frameworks, DB/lakehouse drivers, HTTP/web stacks, local I/O and
# tracing SDKs are forbidden inside the pure mathematical core (D19).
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
    # Local I/O / process execution (domain must stay pure and side-effect free)
    "os",
    "pathlib",
    "shutil",
    "socket",
    "subprocess",
    "tempfile",
    # Observability SDKs (must stay at graph/API layer)
    "mlflow",
)

DYNAMIC_IMPORT_CALLS = frozenset({"__import__", "import_module"})
BANNED_BUILTIN_CALLS = frozenset({"eval", "exec"})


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


def _dynamic_import_aliases(tree: ast.AST) -> set[str]:
    """Collect local names bound to dynamic import helpers, including aliases."""
    names = set(DYNAMIC_IMPORT_CALLS)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module not in {
            "builtins",
            "importlib",
        }:
            continue
        for alias in node.names:
            is_import_module = (
                node.module == "importlib" and alias.name == "import_module"
            )
            is_dunder_import = node.module == "builtins" and alias.name == "__import__"
            if is_import_module or is_dunder_import:
                names.add(alias.asname or alias.name)
    return names


def _call_name(func: ast.expr) -> str | None:
    """Return the simple or attribute name of a call target."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _dynamic_imports(tree: ast.AST) -> set[str]:
    """Collect literal module names passed to dynamic import helpers."""
    aliases = _dynamic_import_aliases(tree)
    targets: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node.func)
        if name not in aliases or not node.args:
            continue
        first_arg = node.args[0]
        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
            targets.add(first_arg.value)
    return targets


def _banned_calls(tree: ast.AST) -> list[str]:
    """Detect calls to eval/exec that could smuggle dynamic imports."""
    calls: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in BANNED_BUILTIN_CALLS
        ):
            calls.append(node.func.id)
    return calls


def _iter_domain_sources() -> list[Path]:
    """Return all Python and stub files under the domain package."""
    return sorted(
        path
        for path in DOMAIN_DIR.rglob("*")
        if path.is_file() and path.suffix in SOURCE_SUFFIXES
    )


def find_banned_imports(source: str, filename: str = "<string>") -> list[str]:
    """Return banned import or dynamic-code violations found via AST analysis."""
    tree = ast.parse(source, filename=filename)
    violations = [
        f"{filename}: banned import {module!r}"
        for module in sorted(_static_imports(tree) | _dynamic_imports(tree))
        if _is_banned(module)
    ]
    violations.extend(
        f"{filename}: banned call {call!r}" for call in sorted(_banned_calls(tree))
    )
    return violations


def test_domain_package_is_non_empty() -> None:
    """The boundary test must never pass vacuously on an empty directory."""
    assert DOMAIN_DIR.is_dir(), f"Missing domain package: {DOMAIN_DIR}"
    assert _iter_domain_sources(), f"No Python modules under {DOMAIN_DIR}"


def test_domain_imports_no_llm_db_or_http_libraries() -> None:
    """``src/control_tower/domain/`` stays pure Python + OR-Tools only."""
    violations: list[str] = []
    for path in _iter_domain_sources():
        source = path.read_text(encoding="utf-8")
        violations.extend(
            find_banned_imports(source, str(path.relative_to(PROJECT_ROOT)))
        )
    assert not violations, "Domain purity violation:\n" + "\n".join(violations)


def test_boundary_scanner_detects_known_violations() -> None:
    """Guardrail: the AST scanner itself rejects LLM, DB, HTTP and I/O imports."""
    sample = (
        "from langgraph.graph import StateGraph\n"
        "import httpx\n"
        "import psycopg\n"
        "from openai import OpenAI\n"
        "import os\n"
        "from importlib import import_module as im\n"
        "im('langchain_core.prompts')\n"
        "eval('__import__(\"openai\")')\n"
    )
    violations = find_banned_imports(sample, "synthetic.py")
    assert len(violations) >= 8
    assert any("banned call 'eval'" in violation for violation in violations)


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
