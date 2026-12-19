"""Architectural guardrail: ControlTowerState keys must have graph writers.

Encodes the F2-07 review guardrail: every key declared on ``ControlTowerState``
(and every entry in ``DOWNSTREAM_FORK_RESET_KEYS``) must either be written by a
module in ``src/control_tower/graph/`` or be listed explicitly as a caller-
supplied input key. Dead state keys fail CI immediately.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import get_type_hints

from control_tower.graph.state import DOWNSTREAM_FORK_RESET_KEYS, ControlTowerState

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GRAPH_DIR = PROJECT_ROOT / "src" / "control_tower" / "graph"

# Keys legitimately provided by the caller/API when invoking the graph (never
# expected to be synthesized by a node inside ``control_tower.graph``).
CALLER_INPUT_KEYS: frozenset[str] = frozenset(
    {
        "pdf_dir",
        "erp_context",
        "network_context",
        "affected_order_ids",
        "contract_chunks",
        "legal_counterparty",
    }
)


def _written_dict_keys(graph_dir: Path) -> set[str]:
    """Collect literal string keys assigned/returned into state dicts."""
    keys: set[str] = set()
    for path in sorted(graph_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key in node.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        keys.add(key.value)
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.ctx, ast.Store)
                and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)
            ):
                keys.add(node.slice.value)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "setdefault"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                keys.add(node.args[0].value)
    return keys


def test_control_tower_state_keys_have_writers() -> None:
    """Every ``ControlTowerState`` field has a writer or is a caller input."""
    declared = set(get_type_hints(ControlTowerState))
    assert declared, "ControlTowerState must declare fields"
    written = _written_dict_keys(GRAPH_DIR)
    dead = sorted(declared - written - CALLER_INPUT_KEYS)
    assert not dead, (
        "Dead ControlTowerState keys (no writer in src/control_tower/graph/): "
        + ", ".join(dead)
    )


def test_downstream_fork_reset_keys_are_declared_and_written() -> None:
    """Every fork reset key belongs to ``ControlTowerState`` and has a writer."""
    declared = set(get_type_hints(ControlTowerState))
    written = _written_dict_keys(GRAPH_DIR)
    unknown = sorted(set(DOWNSTREAM_FORK_RESET_KEYS) - declared)
    assert not unknown, f"Unknown DOWNSTREAM_FORK_RESET_KEYS: {unknown}"
    unwritten = sorted(set(DOWNSTREAM_FORK_RESET_KEYS) - written)
    assert not unwritten, (
        "DOWNSTREAM_FORK_RESET_KEYS with no writer in src/control_tower/graph/: "
        + ", ".join(unwritten)
    )
