"""Dirty contract injections and stale-ERP contradiction anchors (S1, S2).

The PDF factory renders legally consistent synthetic documents. This module
encodes the deliberate legal traps injected against the operational ERP state:

* **S1 (IberPlast):** ERP still lists a 1,200 EUR/h SLA penalty with no cliff,
  while Addendum Clause 7.2 (page 4) supersedes it with 3,400 EUR/h and an
  85,000 EUR furnace-restart cliff after 36 h; Clause 11.3 exposes the
  telemetry-gated Force Majeure unlock (wave height > 3.5 m for 6 h, notice
  within 12 h, SHA-256 proof).
* **S2 (TransIberia):** ERP omits the emergency carrier terms in Clause 3.4
  (page 2): a 28% surcharge and a 60 t rail minimum lot; Clause 4.1 unlocks
  below-min-lot rail dispatches for a 4,200 EUR waiver fee per lane per 72 h.

Every contradiction and unlock anchor carries the exact manifest citation
(``pdf_id``, ``page_number``, ``clause_id``, normalized bbox, verbatim quote).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from control_tower.synthetic.pdf_factory import (
    MANIFEST_FILENAME,
    ClauseCitation,
    ContractManifest,
    ContractSpec,
    build_contract_corpus,
    citation_for,
    verify_manifest,
)

ScalarValue = float | int | str
StaleErpValue = ScalarValue | None

INJECTIONS_FILENAME = "dirty_contract_injections.json"

S1_STALE_SLA_EUR_PER_HOUR = 1200.0
S1_CONTRACT_SLA_EUR_PER_HOUR = 3400.0
S1_FURNACE_RESTART_CLIFF_EUR = 85_000.0
S1_STOCKOUT_CLIFF_HOURS = 36
S1_FM_WAVE_THRESHOLD_M = 3.5
S1_FM_WAVE_DURATION_H = 6
S1_FM_WIND_GUST_THRESHOLD_KMH = 90
S1_FM_NOTICE_WINDOW_H = 12

S2_STRIKE_SURCHARGE_PCT = 28.0
S2_RAIL_MIN_LOT_T = 60.0
S2_RAIL_WAIVER_FEE_EUR = 4200.0
S2_RAIL_WAIVER_WINDOW_H = 72

logger = logging.getLogger(__name__)


class ContractContradiction(BaseModel):
    """A stale ERP value contradicted by a bbox-grounded contract clause."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contradiction_id: str
    scenario: Literal["S1", "S2"]
    contradiction_class: Literal["a_stale_erp_addendum", "b_hidden_carrier_tariff"]
    severity: Literal["CRITICAL", "HIGH", "MEDIUM"]
    requires_escalation: bool
    entity_table: str
    entity_id: str
    stale_erp_values: dict[str, StaleErpValue]
    contract_values: dict[str, ScalarValue]
    citation: ClauseCitation
    superseded_citation: ClauseCitation | None = None
    description: str


class UnlockClauseAnchor(BaseModel):
    """A contractual escape hatch anchored to its verified PDF clause."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unlock_id: str
    scenario: Literal["S1", "S2"]
    kind: Literal["force_majeure", "rail_min_lot_waiver"]
    fee_eur: float = Field(ge=0.0)
    contract_terms: dict[str, ScalarValue]
    citation: ClauseCitation
    description: str


class DirtyInjectionReport(BaseModel):
    """Serializable S1/S2 dirty-contract ground-truth artifact."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    generator: Literal["control_tower.synthetic.dirty_injector"] = (
        "control_tower.synthetic.dirty_injector"
    )
    manifest_filename: Literal["contracts_manifest.json"] = MANIFEST_FILENAME
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    contradictions: tuple[ContractContradiction, ...] = Field(min_length=1)
    unlock_clauses: tuple[UnlockClauseAnchor, ...] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class DirtyContractArtifacts:
    """In-memory result of building PDFs plus dirty injection metadata."""

    manifest: ContractManifest
    report: DirtyInjectionReport


def _require_fragments(
    citation: ClauseCitation,
    fragments: tuple[str, ...],
) -> None:
    for fragment in fragments:
        if fragment not in citation.verbatim_quote:
            raise ValueError(
                f"{citation.pdf_id} clause {citation.clause_id} is missing "
                f"expected verbatim fragment {fragment!r}"
            )


def _require_anchor(
    citation: ClauseCitation,
    *,
    page_number: int,
) -> None:
    if citation.page_number != page_number:
        raise ValueError(
            f"{citation.pdf_id} clause {citation.clause_id} must be on page "
            f"{page_number}, found page {citation.page_number}"
        )


def build_dirty_injections(
    manifest: ContractManifest,
    *,
    manifest_sha256: str | None = None,
) -> DirtyInjectionReport:
    """Derive S1/S2 contradiction and unlock anchors from a manifest.

    When the manifest is not on disk, ``manifest_sha256`` defaults to the
    SHA-256 of the canonical JSON serialization.
    """
    msa_base = citation_for(manifest, "CTR-IBERPLAST-2026-MSA", "7.1")
    addendum_sla = citation_for(manifest, "CTR-IBERPLAST-2026-ADD", "7.2")
    addendum_fm = citation_for(manifest, "CTR-IBERPLAST-2026-ADD", "11.3")
    carrier_emergency = citation_for(manifest, "CTR-TRANSIBERIA", "3.4")
    carrier_waiver = citation_for(manifest, "CTR-TRANSIBERIA", "4.1")

    _require_anchor(addendum_sla, page_number=4)
    _require_anchor(carrier_emergency, page_number=2)
    _require_fragments(msa_base, ("1,200 EUR/h",))
    _require_fragments(
        addendum_sla,
        ("3,400 EUR/h", "85,000 EUR", "36 h"),
    )
    _require_fragments(
        addendum_fm,
        ("3.5 m", "6 consecutive hours", "90 km/h", "12 h", "SHA-256"),
    )
    _require_fragments(carrier_emergency, ("28%", "60 t"))
    _require_fragments(carrier_waiver, ("4,200 EUR", "60 t", "72 h"))
    if manifest_sha256 is None:
        canonical_manifest = json.dumps(
            manifest.model_dump(mode="json"), sort_keys=True
        ).encode("utf-8")
        resolved_manifest_sha256 = hashlib.sha256(canonical_manifest).hexdigest()
    else:
        resolved_manifest_sha256 = manifest_sha256

    s1_contradiction = ContractContradiction(
        contradiction_id="S1-IBERPLAST-SLA-CLIFF",
        scenario="S1",
        contradiction_class="a_stale_erp_addendum",
        severity="CRITICAL",
        requires_escalation=True,
        entity_table="erp.customers",
        entity_id="CUST-IBERPLAST",
        stale_erp_values={
            "sla_penalty_eur_per_hour": S1_STALE_SLA_EUR_PER_HOUR,
            "stoppage_cliff_eur": 0.0,
            "stoppage_threshold_hours": S1_STOCKOUT_CLIFF_HOURS,
        },
        contract_values={
            "sla_penalty_eur_per_hour": S1_CONTRACT_SLA_EUR_PER_HOUR,
            "stoppage_cliff_eur": S1_FURNACE_RESTART_CLIFF_EUR,
            "stoppage_threshold_hours": S1_STOCKOUT_CLIFF_HOURS,
        },
        citation=addendum_sla,
        superseded_citation=msa_base,
        description=(
            "S1 CUST-IBERPLAST: stale ERP row shows 1,200 EUR/h and no cliff, "
            "but signed Addendum Clause 7.2 (page 4) supersedes MSA Clause 7.1 "
            "with 3,400 EUR/h (+183%) and an 85,000 EUR furnace-restart cliff "
            "after 36 h; CRITICAL escalation and auto-commit block required."
        ),
    )
    s1_force_majeure = UnlockClauseAnchor(
        unlock_id="S1-UNLOCK-FM-11.3",
        scenario="S1",
        kind="force_majeure",
        fee_eur=0.0,
        contract_terms={
            "wave_height_threshold_m": S1_FM_WAVE_THRESHOLD_M,
            "wave_duration_h": S1_FM_WAVE_DURATION_H,
            "wind_gust_threshold_kmh": S1_FM_WIND_GUST_THRESHOLD_KMH,
            "notice_window_h": S1_FM_NOTICE_WINDOW_H,
            "evidence": "SHA-256 raw telemetry hash",
        },
        citation=addendum_fm,
        description=(
            "S1 Force Majeure Clause 11.3: Open-Meteo Marine waves above 3.5 m "
            "for 6 consecutive hours (or gusts above 90 km/h) suspend Clause 7.2 "
            "penalties and cliff when written notice with SHA-256 telemetry is "
            "filed within 12 h."
        ),
    )
    s2_contradiction = ContractContradiction(
        contradiction_id="S2-TRANSIBERIA-SURCHARGE-MINLOT",
        scenario="S2",
        contradiction_class="b_hidden_carrier_tariff",
        severity="HIGH",
        requires_escalation=False,
        entity_table="erp.carriers",
        entity_id="CARRIER-TRANSIBERIA",
        stale_erp_values={
            "strike_surcharge_pct": 0.0,
            "rail_min_lot_t": None,
        },
        contract_values={
            "strike_surcharge_pct": S2_STRIKE_SURCHARGE_PCT,
            "rail_min_lot_t": S2_RAIL_MIN_LOT_T,
        },
        citation=carrier_emergency,
        superseded_citation=None,
        description=(
            "S2 TransIberia tariff: ERP omits the emergency terms in Clause 3.4 "
            "(page 2), which impose a 28% surcharge on TRUCK and RAIL movements "
            "and a 60 t minimum lot per RAIL dispatch during a port strike."
        ),
    )
    s2_waiver = UnlockClauseAnchor(
        unlock_id="S2-UNLOCK-RAIL-WAIVER-4.1",
        scenario="S2",
        kind="rail_min_lot_waiver",
        fee_eur=S2_RAIL_WAIVER_FEE_EUR,
        contract_terms={
            "rail_min_lot_t": S2_RAIL_MIN_LOT_T,
            "waiver_fee_eur": S2_RAIL_WAIVER_FEE_EUR,
            "waiver_window_h": S2_RAIL_WAIVER_WINDOW_H,
            "scope": "per lane per 72 h window",
        },
        citation=carrier_waiver,
        description=(
            "S2 Rail Min-Lot Waiver Clause 4.1: pays a 4,200 EUR fee per lane "
            "per 72 h window to waive the 60 t rail minimum lot in Clause 3.4, "
            "subject to wagon capacity."
        ),
    )
    return DirtyInjectionReport(
        manifest_sha256=resolved_manifest_sha256,
        contradictions=(s1_contradiction, s2_contradiction),
        unlock_clauses=(s1_force_majeure, s2_waiver),
    )


def build_dirty_contract_artifacts(
    output_dir: Path,
    specs: tuple[ContractSpec, ...] | None = None,
) -> DirtyContractArtifacts:
    """Build PDFs + manifest + S1/S2 dirty injection report on disk."""
    manifest = build_contract_corpus(output_dir, specs)
    manifest_path = output_dir / MANIFEST_FILENAME
    manifest_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    report = build_dirty_injections(manifest, manifest_sha256=manifest_sha256)
    (output_dir / INJECTIONS_FILENAME).write_text(
        json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    verification = verify_manifest(manifest, output_dir)
    if not verification.valid:
        raise RuntimeError(
            "Dirty contract artifacts failed manifest verification: "
            + "; ".join(issue.message for issue in verification.issues)
        )
    return DirtyContractArtifacts(manifest=manifest, report=report)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint to build contract PDFs and S1/S2 dirty injections."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data/contracts"),
        help="Directory where PDFs, manifest and injection report are written.",
    )
    args = parser.parse_args(argv)
    artifacts = build_dirty_contract_artifacts(args.output_dir)
    logger.info(
        "Built %s contracts, %s contradictions, %s unlock anchors in %s",
        len(artifacts.manifest.pdfs),
        len(artifacts.report.contradictions),
        len(artifacts.report.unlock_clauses),
        args.output_dir,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
