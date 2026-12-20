"""Contract guardrail: backend Pydantic SSE models match TS interfaces (F4-09).

Prevents wire-shape drift like ``UnlockMove.mechanism`` vs ``move_type`` from
reaching runtime silently, and verifies zero PDF.js dependencies in ``web/``.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from control_tower.api.schemas import ContractClauseBox, ContractPageMetadata
from control_tower.domain.models import WaiverRelaxation
from control_tower.graph.nodes.contracts_rag import ContractContradiction
from control_tower.graph.nodes.waiver_arbitrage import UnlockMove
from control_tower.synthetic.pdf_factory import ClauseCitation

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_TYPES_PATH = REPO_ROOT / "web" / "src" / "types" / "control-tower.ts"
WEB_ROOT = REPO_ROOT / "web"

INTERFACE_PAIRS: tuple[tuple[type[BaseModel], str], ...] = (
    (ContractContradiction, "BackendContractContradiction"),
    (ClauseCitation, "BackendClauseCitation"),
    (UnlockMove, "BackendUnlockMove"),
    (WaiverRelaxation, "BackendWaiverRelaxation"),
    (ContractPageMetadata, "ContractPageMetadataApi"),
    (ContractClauseBox, "ContractClauseBoxApi"),
)


def _extract_ts_interface_fields(source: str, interface_name: str) -> set[str]:
    pattern = re.compile(
        rf"export interface {re.escape(interface_name)}\s*\{{(?P<body>[^}}]*)\}}",
        re.MULTILINE,
    )
    match = pattern.search(source)
    assert match is not None, f"Missing TypeScript interface {interface_name}"
    fields: set[str] = set()
    for line in match.group("body").splitlines():
        field_match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\??\s*:", line)
        if field_match:
            fields.add(field_match.group(1))
    return fields


@pytest.mark.parametrize(("model_cls", "ts_name"), INTERFACE_PAIRS)
def test_backend_pydantic_fields_exist_in_ts_interface(
    model_cls: type[BaseModel],
    ts_name: str,
) -> None:
    """Every serialized backend field must be declared on its TS mirror."""
    ts_source = TS_TYPES_PATH.read_text(encoding="utf-8")
    ts_fields = _extract_ts_interface_fields(ts_source, ts_name)
    backend_fields = set(model_cls.model_fields)
    missing = sorted(backend_fields - ts_fields)
    extra = sorted(ts_fields - backend_fields)
    assert not missing, f"{ts_name} missing fields from {model_cls.__name__}: {missing}"
    assert not extra, f"{ts_name} has fields not on {model_cls.__name__}: {extra}"


def test_web_has_zero_pdfjs_dependencies_or_imports() -> None:
    """PDF forensics must use PyMuPDF raster PNGs, never PDF.js."""
    pkg = json.loads((WEB_ROOT / "package.json").read_text(encoding="utf-8"))
    deps = {
        **pkg.get("dependencies", {}),
        **pkg.get("devDependencies", {}),
    }
    bad_deps = [
        name for name in deps if re.search(r"pdfjs|pdf\.js|react-pdf", name, re.I)
    ]
    assert not bad_deps, f"Forbidden PDF.js packages in web/package.json: {bad_deps}"

    import_pattern = re.compile(
        r"(?:from|import|require\()\s*['\"][^'\"]*(?:pdfjs|pdf\.js|react-pdf)",
        re.IGNORECASE,
    )
    offenders: list[str] = []
    for path in sorted((WEB_ROOT / "src").rglob("*")):
        if (
            path.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs"}
            and path.is_file()
            and import_pattern.search(path.read_text(encoding="utf-8"))
        ):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert not offenders, f"Forbidden PDF.js imports in web/src: {offenders}"


def test_forensics_handles_real_serialized_pydantic_payloads() -> None:
    """Run forensics.ts via Node against real model_dump(mode='json') outputs."""
    node = shutil.which("node")
    if node is None or not (WEB_ROOT / "node_modules" / "typescript").exists():
        pytest.skip("node or web/node_modules/typescript unavailable")

    fm_sha = "c" * 64
    contradiction = ContractContradiction(
        contradiction_id="c-wire-72",
        contradiction_class="stale_erp_vs_addendum_cliff",
        severity="CRITICAL",
        requires_escalation=True,
        entity_table="erp.customers",
        entity_id="CUST-IBERPLAST",
        erp_record_pk="CUST-IBERPLAST",
        pdf_id="CTR-IBERPLAST-2026-ADD",
        doc_type="ADDENDUM",
        page_number=4,
        clause_id="7.2",
        section_title="Furnace Stoppage Cliff",
        bbox_json=(0.1, 0.25, 0.9, 0.42),
        verbatim_quote="EUR 85,000 stoppage cliff after 24 hours.",
        erp_facts={"stoppage_cliff_eur": 0},
        contract_facts={"stoppage_cliff_eur": 85000},
        description="ERP omits signed addendum stoppage cliff.",
    )
    unlock_move = UnlockMove(
        unlock_id="UNLOCK-WIRE-FM",
        move_type="INVOKE_FORCE_MAJEURE",
        pdf_id="CTR-FM-2026",
        doc_type="MSA",
        entity_id="TERM-HUELVA",
        clause_id="11.3",
        page_number=6,
        bbox_json=(0.1, 0.4, 0.9, 0.55),
        verbatim_quote="Notify within 12 hours of storm.",
        source_bottleneck_ids=("STORM-HUELVA",),
        waiver=WaiverRelaxation(
            waiver_id="W-FM-WIRE",
            fee_eur=0.0,
            sla_penalty_discount_pct=100.0,
            sla_waived_customer_ids=("CUST-IBERPLAST",),
            cliff_waived_customer_ids=("CUST-IBERPLAST",),
        ),
        fee_eur=0.0,
        baseline_cost_eur=190000.0,
        counterfactual_cost_eur=105000.0,
        gross_savings_eur=85000.0,
        net_roi_eur=85000.0,
        roi_ratio=None,
        exposure_basis="solver_feasible_delta",
        rescues_infeasible=False,
        unmet_avoided_tonnes=0.0,
        telemetry_sha256=fm_sha,
        verified=True,
        roi_verified=True,
        citation_verified_independently=True,
        verification_issues=(),
        counterfactual_plan_id="PLAN-FM-WIRE",
        counterfactual_status="OPTIMAL",
        solve_time_ms=19.4,
    )

    payload: dict[str, Any] = {
        "contradiction": contradiction.model_dump(mode="json"),
        "unlock_moves": [unlock_move.model_dump(mode="json")],
    }
    script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const ts = require("./web/node_modules/typescript");
const src = fs.readFileSync("web/src/lib/forensics.ts", "utf8");
const out = ts.transpileModule(src, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const mod = { exports: {} };
new Function("exports", "require", "module", out)(mod.exports, require, mod);
const data = JSON.parse(process.argv[1]);
const norm = mod.exports.normalizeContradiction(data.contradiction);
assert.equal(norm.severityLabel, "CONTRADICTION_CRITICAL");
assert.equal(norm.clauseId, "7.2");
const fm = mod.exports.extractForceMajeureFromUnlockMoves(data.unlock_moves);
assert.ok(fm !== null);
assert.equal(fm.clauseId, "11.3");
assert.equal(fm.nodeId, "TERM-HUELVA");
assert.equal(fm.telemetrySha256, data.unlock_moves[0].telemetry_sha256);
"""
    proc = subprocess.run(
        [node, "-e", script, json.dumps(payload)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"


def test_web_forensic_panel_node_suite_passes() -> None:
    """Run web/tests/*.test.mjs so scripts/verify.sh gates F4-09 UI regressions."""
    node = shutil.which("node")
    if node is None or not (WEB_ROOT / "node_modules" / "typescript").exists():
        pytest.skip("node or web/node_modules/typescript unavailable")

    proc = subprocess.run(
        [node, "--test", "tests/forensic-panel.test.mjs"],
        cwd=WEB_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
