"""Multi-document Contracts RAG agent with bbox citations and trap detection (F2-04).

The node extracts typed commercial terms from the forensic ``rag.contract_chunks``
store (tariffs, stoppage cliffs, ADR rules, Force Majeure clauses, waivers and
Scope 3 carbon penalties), verifies every citation verbatim against its
normalized ``PyMuPDF`` bounding box, and detects four legal trap classes against
live ERP state and incident telemetry:

* ``stale_erp_vs_addendum_cliff`` -- signed Addendum supersedes a stale ERP row
  with a higher hourly SLA penalty and a furnace-restart cliff.
* ``hidden_carrier_surcharge_min_lot_adr`` -- emergency carrier surcharge/rail
  minimum lot and ADR Class 3 segregation rules absent from ERP planning.
* ``force_majeure_eligibility`` -- telemetry observations satisfy a Force
  Majeure threshold while the ERP does not acknowledge relief.
* ``scope3_carbon_excess_penalty`` -- a contractual Scope 3 carbon excess
  penalty is missing from the ERP planning facts.

Aligned contracts (matching ERP values, enforced ADR segregation, accounted
carbon penalty and sub-threshold telemetry) produce zero contradictions.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal, cast

import psycopg
import pymupdf
from pydantic import BaseModel, ConfigDict, Field, model_validator

from control_tower.db.postgres import connect
from control_tower.rag.ingest_pdfs import build_chunk_records
from control_tower.synthetic.pdf_factory import ClauseCitation, normalize_ws

logger = logging.getLogger(__name__)

DocType = Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
BBox = tuple[float, float, float, float]
JsonScalar = str | int | float | bool | None
ContradictionClass = Literal[
    "stale_erp_vs_addendum_cliff",
    "hidden_carrier_surcharge_min_lot_adr",
    "force_majeure_eligibility",
    "scope3_carbon_excess_penalty",
]
Severity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
ClauseCategory = Literal[
    "tariff",
    "stoppage_cliff",
    "adr_rule",
    "force_majeure",
    "carbon_penalty",
    "carbon_accounting",
    "waiver",
    "precedence",
]

_ALL_TRAP_CLASSES: Final[frozenset[ContradictionClass]] = frozenset(
    {
        "stale_erp_vs_addendum_cliff",
        "hidden_carrier_surcharge_min_lot_adr",
        "force_majeure_eligibility",
        "scope3_carbon_excess_penalty",
    }
)
_BASE_TIME: Final[datetime] = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
_BUCKET_HOURS: Final[int] = 6
_BUCKET_COUNT: Final[int] = 12
_CLIP_PADDING_PT: Final[float] = 0.75
_NUM: Final[str] = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"

_SELECT_CHUNKS_SQL: Final[str] = """
SELECT chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id,
       section_title, content, char_start, char_end, bbox_json
FROM rag.contract_chunks
ORDER BY chunk_id
"""


class ContractsRagError(RuntimeError):
    """Base error raised by the Contracts RAG agent."""


class ContractCitationError(ContractsRagError):
    """Raised when a PDF quote or normalized bbox cannot be verified."""


class ContractsRagInputError(ContractsRagError):
    """Raised when chunk, incident or ERP input is malformed."""


@dataclass(frozen=True, slots=True)
class _ContractChunk:
    chunk_id: str
    pdf_id: str
    doc_type: DocType
    entity_id: str
    page_number: int
    clause_id: str
    section_title: str
    content: str
    char_start: int
    char_end: int
    bbox_json: BBox


@dataclass(frozen=True, slots=True)
class _TelemetryView:
    feed: str
    node_id: str
    metric: str
    unit: str
    observed_value: float
    observed_at: datetime
    payload: dict[str, JsonScalar]

    @property
    def sha256(self) -> str:
        """Return the canonical SHA-256 digest of the raw observation payload."""
        canonical = json.dumps(
            self.payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class _IncidentView:
    incident_id: str | None
    scenario_code: str | None
    feature_tags: tuple[str, ...]
    start_bucket: int
    duration_hours: int
    disrupted_node_ids: tuple[str, ...]
    disrupted_edge_ids: tuple[str, ...]
    disrupted_modes: tuple[str, ...]
    telemetry: tuple[_TelemetryView, ...]


@dataclass(slots=True)
class _ErpState:
    customers: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    shipments: tuple[dict[str, Any], ...] = ()
    carrier_terms: dict[str, dict[str, Any]] = field(default_factory=dict)
    adr_segregation_enforced: bool | None = None
    scope3_penalty_eur_per_tco2e: float | None = None
    force_majeure_acknowledged: bool | None = None
    target_customer_id: str | None = None
    affected_order_ids: tuple[str, ...] | None = None
    from_database: bool = False
    ledger_incident_ids: tuple[str, ...] = ()

    @property
    def has_party_data(self) -> bool:
        """Whether any ERP customer/order/shipment facts were supplied."""
        return bool(self.customers or self.orders or self.shipments)

    @property
    def has_full_routing_data(self) -> bool:
        """Whether orders and shipments are both available for exposure joins."""
        return bool(self.orders) and bool(self.shipments)


class ContractClauseExtraction(BaseModel):
    """One typed contract clause with verified verbatim bbox citation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    extraction_id: str
    clause_type: str
    category: ClauseCategory
    pdf_id: str
    doc_type: DocType
    entity_id: str
    page_number: int = Field(ge=1)
    clause_id: str
    section_title: str
    bbox_json: BBox
    verbatim_quote: str = Field(min_length=1)
    terms: dict[str, JsonScalar]
    citation_verified: bool = False

    @model_validator(mode="after")
    def _validate_bbox(self) -> ContractClauseExtraction:
        x0, y0, x1, y1 = self.bbox_json
        if not all(0.0 <= value <= 1.0 for value in self.bbox_json):
            raise ValueError(f"{self.extraction_id}: bbox outside [0, 1]")
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{self.extraction_id}: bbox has non-positive area")
        return self

    @property
    def citation(self) -> ClauseCitation:
        """Return the normalized bbox-grounded citation."""
        return ClauseCitation(
            pdf_id=self.pdf_id,
            doc_type=self.doc_type,
            entity_id=self.entity_id,
            clause_id=self.clause_id,
            page_number=self.page_number,
            bbox_json=self.bbox_json,
            verbatim_quote=self.verbatim_quote,
        )


class ContractContradiction(BaseModel):
    """A contract-vs-ERP/telemetry contradiction with a verbatim bbox citation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contradiction_id: str
    contradiction_class: ContradictionClass
    severity: Severity
    requires_escalation: bool
    entity_table: str
    entity_id: str
    erp_record_pk: str
    pdf_id: str
    doc_type: DocType
    page_number: int = Field(ge=1)
    clause_id: str
    section_title: str
    bbox_json: BBox
    verbatim_quote: str = Field(min_length=1)
    erp_facts: dict[str, JsonScalar]
    contract_facts: dict[str, JsonScalar]
    description: str
    superseded_citation: ClauseCitation | None = None

    @model_validator(mode="after")
    def _validate_bbox(self) -> ContractContradiction:
        x0, y0, x1, y1 = self.bbox_json
        if not all(0.0 <= value <= 1.0 for value in self.bbox_json):
            raise ValueError(f"{self.contradiction_id}: bbox outside [0, 1]")
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{self.contradiction_id}: bbox non-positive area")
        return self

    @property
    def citation(self) -> ClauseCitation:
        """Return the normalized bbox-grounded citation."""
        return ClauseCitation(
            pdf_id=self.pdf_id,
            doc_type=self.doc_type,
            entity_id=self.entity_id,
            clause_id=self.clause_id,
            page_number=self.page_number,
            bbox_json=self.bbox_json,
            verbatim_quote=self.verbatim_quote,
        )

    @property
    def citation_quote(self) -> str:
        """Alias matching the synthetic ground-truth contradiction field."""
        return self.verbatim_quote


class ContractsRagResult(BaseModel):
    """Deterministic output envelope of the Contracts RAG agent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    incident_id: str | None
    clauses: tuple[ContractClauseExtraction, ...]
    contradictions: tuple[ContractContradiction, ...]
    citations_verified: int = Field(ge=0)
    pdf_ids: tuple[str, ...]

    @property
    def extracted_clauses(self) -> tuple[ContractClauseExtraction, ...]:
        """Alias for ``clauses`` used by downstream callers."""
        return self.clauses

    @property
    def contradiction_classes(self) -> tuple[ContradictionClass, ...]:
        """Return sorted unique detected contradiction classes."""
        return tuple(sorted({c.contradiction_class for c in self.contradictions}))


def _parse_number(raw: str) -> float:
    return float(raw.replace(",", ""))


def _first_float(pattern: str, text: str) -> float | None:
    match = re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL)
    if match is None:
        return None
    raw = match.group(1)
    try:
        return _parse_number(raw)
    except ValueError:
        return None


def _first_int(pattern: str, text: str) -> int | None:
    value = _first_float(pattern, text)
    if value is None:
        return None
    return round(value)


def _clean_terms(terms: Mapping[str, JsonScalar | None]) -> dict[str, JsonScalar]:
    return {key: value for key, value in terms.items() if value is not None}


def _parse_addendum_cliff_terms(text: str) -> dict[str, JsonScalar]:
    sla = _first_float(rf"({_NUM})\s*EUR/h", text)
    cliff = _first_float(rf"cliff of\s+({_NUM})\s*EUR", text)
    if cliff is None:
        cliff = _first_float(
            rf"({_NUM})\s*EUR\s+(?:furnace-restart|stoppage)\s+cliff", text
        )
    if cliff is None:
        cliff = _first_float(rf"({_NUM})\s*EUR[^.;]{{0,60}}?cliff", text)
    threshold = _first_int(r"exceeds\s+(\d+)\s*h\b", text)
    if threshold is None:
        threshold = _first_int(r"after\s+(\d+)\s*h\b", text)
    if threshold is None:
        threshold = _first_int(r"beyond\s+(\d+)\s*h\b", text)
    return _clean_terms(
        {
            "sla_penalty_eur_per_hour": sla,
            "stoppage_cliff_eur": cliff,
            "stoppage_threshold_hours": threshold,
        }
    )


def _parse_force_majeure_terms(text: str) -> dict[str, JsonScalar]:
    wave = _first_float(rf"(?:exceeds?|above)\s+({_NUM})\s*m\b", text)
    if wave is None:
        wave = _first_float(rf"({_NUM})\s*m\b", text)
    duration = _first_int(r"for (?:at least )?(\d+)\s+(?:consecutive\s+)?hours?", text)
    if duration is None:
        duration = _first_int(r"(\d+)\s+consecutive\s+hours?", text)
    wind = _first_float(rf"(?:gusts?|winds?)[^.;]{{0,50}}?({_NUM})\s*km/h", text)
    if wind is None:
        wind = _first_float(rf"({_NUM})\s*km/h", text)
    notice = _first_int(r"within\s+(\d+)\s*h\b", text)
    evidence = "SHA-256 raw telemetry hash" if "sha-256" in text.lower() else None
    return _clean_terms(
        {
            "wave_threshold_m": wave,
            "min_wave_duration_hours": duration,
            "wind_gust_threshold_kmh": wind,
            "notice_window_hours": notice,
            "evidence": evidence,
        }
    )


def _parse_adr_segregation_terms(text: str) -> dict[str, JsonScalar]:
    adr_class = _first_int(r"ADR Class\s+(\d+)", text)
    un_number = _first_int(r"UN\s*(\d{4})", text)
    packing_match = re.search(
        r"Packing Group\s+(III|II|I)\b", text, flags=re.IGNORECASE
    )
    ordered_skus: list[str] = []
    for token in re.findall(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b", text):
        if any(char.isdigit() for char in token) and token not in ordered_skus:
            ordered_skus.append(token)
    skus = sorted(ordered_skus)
    return _clean_terms(
        {
            "adr_class": adr_class,
            "un_number": un_number,
            "packing_group": (
                packing_match.group(1).upper() if packing_match is not None else None
            ),
            "restricted_skus": ordered_skus[0] if ordered_skus else None,
            "segregated_skus": "|".join(skus) if skus else None,
            "co_load_allowed": False if skus or "co-load" in text.lower() else None,
        }
    )


def _parse_adr_handling_terms(text: str) -> dict[str, JsonScalar]:
    adr_class = _first_int(r"ADR Class\s+(\d+)", text)
    charge = _first_float(rf"({_NUM})\s*EUR/t\b", text)
    return _clean_terms(
        {
            "adr_class": adr_class,
            "handling_charge_eur_per_t": charge,
            "segregated_required": True,
            "co_load_allowed": (
                False
                if "co-load" in text.lower() or "prohibited" in text.lower()
                else None
            ),
        }
    )


def _parse_waiver_terms(text: str) -> dict[str, JsonScalar]:
    min_lot = _first_float(rf"waive the\s+({_NUM})\s*t\b", text)
    if min_lot is None:
        min_lot = _first_float(rf"({_NUM})\s*t\s+rail minimum lot", text)
    if min_lot is None:
        min_lot = _first_float(rf"({_NUM})\s*t\s+minimum lot", text)
    fee = _first_float(rf"({_NUM})\s*EUR\s+waiver fee", text)
    if fee is None:
        fee = _first_float(rf"waiver fee[^.;]{{0,30}}?({_NUM})\s*EUR", text)
    window = _first_int(r"per\s+(\d+)\s*h\s+window", text)
    return _clean_terms(
        {
            "rail_min_lot_tonnes": min_lot,
            "waiver_fee_eur": fee,
            "waiver_window_hours": window,
            "waived_constraint": "rail_min_lot_tonnes" if min_lot is not None else None,
        }
    )


def _parse_carrier_surcharge_terms(text: str) -> dict[str, JsonScalar]:
    pct = _first_float(rf"({_NUM})\s*%", text)
    min_lot = _first_float(rf"({_NUM})\s*t\s+minimum lot", text)
    if min_lot is None:
        min_lot = _first_float(rf"minimum lot[^.;]{{0,40}}?({_NUM})\s*t\b", text)
    upper = text.upper()
    modes = [mode for mode in ("TRUCK", "RAIL", "SEA") if mode in upper]
    return _clean_terms(
        {
            "rail_surcharge_pct": pct,
            "rail_min_lot_tonnes": min_lot,
            "applies_to_modes": "|".join(modes) if modes else None,
        }
    )


def _parse_carbon_penalty_terms(text: str) -> dict[str, JsonScalar]:
    threshold = _first_float(rf"({_NUM})\s*gCO2e", text)
    penalty = _first_float(rf"({_NUM})\s*EUR/tCO2e", text)
    return _clean_terms(
        {
            "threshold_gco2e_per_t_km": threshold,
            "penalty_eur_per_tco2e": penalty,
        }
    )


def _parse_base_handling_terms(text: str) -> dict[str, JsonScalar]:
    truck = _first_float(rf"TRUCK[^.]*?handling charge of\s+({_NUM})\s*EUR/t", text)
    rail = _first_float(rf"RAIL[^.]*?handling charge of\s+({_NUM})\s*EUR/t", text)
    return _clean_terms(
        {
            "truck_handling_eur_per_t": truck,
            "rail_handling_eur_per_t": rail,
        }
    )


def _parse_precedence_terms(text: str) -> dict[str, JsonScalar]:
    match = re.search(
        r"Clause\s+([\d.]+).*?superseded.*?Clause\s+([\d.]+)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    terms: dict[str, JsonScalar | None] = {}
    if match is not None:
        terms["superseded_clause"] = match.group(1)
        terms["replacement_clause"] = match.group(2)
    if "prevail" in text.lower():
        terms["addendum_prevails"] = True
    return _clean_terms(terms)


def _parse_cliff_bounds_terms(text: str) -> dict[str, JsonScalar]:
    bounds_top = re.search(
        rf"between\s+{_NUM}\s*EUR\s+and\s+({_NUM})\s*EUR",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    lower = _parse_number(bounds_top.group(1)) if bounds_top is not None else None
    upper = _parse_number(bounds_top.group(2)) if bounds_top is not None else None
    min_hours = _first_int(r"after\s+(\d+)\s*h", text)
    max_hours = _first_int(r"to\s+(\d+)\s*h\b", text)
    return _clean_terms(
        {
            "min_stoppage_cliff_eur": lower,
            "max_stoppage_cliff_eur": upper,
            "min_threshold_hours": min_hours,
            "max_threshold_hours": max_hours,
        }
    )


def _classify_chunk(chunk: _ContractChunk) -> ContractClauseExtraction | None:
    text = chunk.content
    lower = text.lower()
    clause_type: str | None = None
    category: ClauseCategory | None = None
    terms: dict[str, JsonScalar] = {}

    if "force majeure" in lower:
        parsed = _parse_force_majeure_terms(text)
        if (
            parsed.get("wave_threshold_m") is not None
            or parsed.get("wind_gust_threshold_kmh") is not None
        ):
            clause_type = "force_majeure_trigger"
            category = "force_majeure"
            terms = parsed

    if clause_type is None and (
        "carbon excess penalty" in lower
        or ("gco2e" in lower and "penalty" in lower and "eur/tco2e" in lower)
    ):
        parsed = _parse_carbon_penalty_terms(text)
        if parsed:
            clause_type = "scope3_carbon_excess_penalty"
            category = "carbon_penalty"
            terms = parsed

    if clause_type is None and (
        "scope 3" in lower
        and ("gco2/kwh" in lower or "redata" in lower)
        and ("miteco" in lower or "diesel" in lower)
    ):
        clause_type = "scope3_carbon_accounting"
        category = "carbon_accounting"
        terms = {
            "rail_grid_metric": "gCO2/kWh",
            "truck_diesel_source": "MITECO",
            "reporting_unit": "tCO2e",
        }

    if clause_type is None and "adr class" in lower and "handling charge" in lower:
        parsed = _parse_adr_handling_terms(text)
        if parsed:
            clause_type = "adr_handling_charge"
            category = "adr_rule"
            terms = parsed

    if (
        clause_type is None
        and "adr class" in lower
        and ("co-load" in lower or "segregat" in lower)
    ):
        parsed = _parse_adr_segregation_terms(text)
        if parsed:
            clause_type = "adr_segregation"
            category = "adr_rule"
            terms = parsed

    if clause_type is None and (
        "waiver" in lower
        and "fee" in lower
        and ("minimum lot" in lower or "min-lot" in lower)
        and "waive" in lower
    ):
        parsed = _parse_waiver_terms(text)
        if parsed:
            clause_type = "rail_min_lot_waiver"
            category = "waiver"
            terms = parsed

    if clause_type is None and (
        "%" in text and "minimum lot" in lower and "surcharge" in lower
    ):
        parsed = _parse_carrier_surcharge_terms(text)
        if parsed:
            clause_type = "carrier_emergency_surcharge"
            category = "tariff"
            terms = parsed

    if (
        clause_type is None
        and chunk.doc_type == "ADDENDUM"
        and "euR/h".lower() in lower
        and ("cliff" in lower or "stoppage" in lower)
    ):
        parsed = _parse_addendum_cliff_terms(text)
        if parsed.get("sla_penalty_eur_per_hour") is not None and (
            parsed.get("stoppage_cliff_eur") is not None
        ):
            clause_type = "service_level_penalty_cliff"
            category = "stoppage_cliff"
            terms = parsed

    if clause_type is None and "service level penalty of" in lower and "eur/h" in lower:
        parsed = _clean_terms(
            {"sla_penalty_eur_per_hour": _first_float(rf"({_NUM})\s*EUR/h", text)}
        )
        if parsed:
            clause_type = "base_service_level_penalty"
            category = "stoppage_cliff"
            terms = parsed

    if clause_type is None and "handling charge of" in lower and "eur/t" in lower:
        parsed = _parse_base_handling_terms(text)
        if parsed:
            clause_type = "carrier_base_handling"
            category = "tariff"
            terms = parsed

    if clause_type is None and "spot charter" in lower and "eur" in lower:
        fee = _first_float(rf"({_NUM})\s*EUR\s+fee", text)
        mode_match = re.search(r"transport_mode", text)
        parsed = _clean_terms(
            {
                "spot_charter_fee_eur": fee,
                "transport_mode": "TRUCK" if mode_match else None,
            }
        )
        if parsed:
            clause_type = "carrier_spot_charter"
            category = "waiver"
            terms = parsed

    if (
        clause_type is None
        and chunk.doc_type == "ADR_ESG_CHARTER"
        and "furnace-restart cliffs" in lower
        and "eur" in lower
    ):
        parsed = _parse_cliff_bounds_terms(text)
        if parsed:
            clause_type = "stoppage_cliff_bounds"
            category = "stoppage_cliff"
            terms = parsed

    if (
        clause_type is None
        and chunk.doc_type == "ADDENDUM"
        and ("superseded" in lower or "prevail" in lower or "precedence" in lower)
    ):
        parsed = _parse_precedence_terms(text)
        if parsed:
            clause_type = "amendment_precedence"
            category = "precedence"
            terms = parsed

    if clause_type is None or category is None or not terms:
        return None
    return ContractClauseExtraction(
        extraction_id=f"{chunk.chunk_id}:{clause_type}",
        clause_type=clause_type,
        category=category,
        pdf_id=chunk.pdf_id,
        doc_type=chunk.doc_type,
        entity_id=chunk.entity_id,
        page_number=chunk.page_number,
        clause_id=chunk.clause_id,
        section_title=chunk.section_title,
        bbox_json=chunk.bbox_json,
        verbatim_quote=chunk.content,
        terms=terms,
    )


def _coerce_doc_type(value: object) -> DocType:
    if value == "MSA":
        return "MSA"
    if value == "ADDENDUM":
        return "ADDENDUM"
    if value == "CARRIER_TARIFF":
        return "CARRIER_TARIFF"
    if value == "ADR_ESG_CHARTER":
        return "ADR_ESG_CHARTER"
    raise ContractsRagInputError(f"Unsupported contract doc_type: {value!r}")


def _coerce_bbox(value: object) -> BBox:
    if not isinstance(value, list | tuple) or len(value) != 4:
        raise ContractsRagInputError(f"Invalid bbox_json: {value!r}")
    coords = tuple(float(coord) for coord in value)
    return (coords[0], coords[1], coords[2], coords[3])


def _mapping_field(item: Mapping[str, Any], name: str) -> Any:
    if name in item:
        return item[name]
    raise ContractsRagInputError(f"Contract chunk missing field {name!r}")


def _coerce_chunk(item: object) -> _ContractChunk:
    def get(name: str) -> Any:
        if isinstance(item, Mapping):
            return _mapping_field(cast(Mapping[str, Any], item), name)
        if hasattr(item, name):
            return getattr(item, name)
        raise ContractsRagInputError(
            f"Contract chunk {type(item).__name__} lacks field {name!r}"
        )

    bbox = _coerce_bbox(get("bbox_json"))
    return _ContractChunk(
        chunk_id=str(get("chunk_id")),
        pdf_id=str(get("pdf_id")),
        doc_type=_coerce_doc_type(get("doc_type")),
        entity_id=str(get("entity_id")),
        page_number=int(get("page_number")),
        clause_id=str(get("clause_id")),
        section_title=str(get("section_title")),
        content=str(get("content")),
        char_start=int(get("char_start")),
        char_end=int(get("char_end")),
        bbox_json=bbox,
    )


def _chunk_from_row(row: tuple[Any, ...]) -> _ContractChunk:
    return _ContractChunk(
        chunk_id=str(row[0]),
        pdf_id=str(row[1]),
        doc_type=_coerce_doc_type(row[2]),
        entity_id=str(row[3]),
        page_number=int(row[4]),
        clause_id=str(row[5]),
        section_title=str(row[6]),
        content=str(row[7]),
        char_start=int(row[8]),
        char_end=int(row[9]),
        bbox_json=_coerce_bbox(row[10]),
    )


def _resolve_pdf_path(pdf_id: str, pdf_dir: Path) -> Path:
    manifest_path = pdf_dir / "contracts_manifest.json"
    if manifest_path.is_file():
        try:
            raw: Any = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ContractCitationError(
                f"Cannot read contract manifest {manifest_path}: {exc}"
            ) from exc
        if isinstance(raw, dict):
            pdfs = raw.get("pdfs")
            if isinstance(pdfs, list):
                for entry in pdfs:
                    if (
                        isinstance(entry, dict)
                        and entry.get("pdf_id") == pdf_id
                        and isinstance(entry.get("filename"), str)
                    ):
                        return pdf_dir / cast(str, entry["filename"])
    candidate = pdf_dir / f"{pdf_id}.pdf"
    if candidate.is_file():
        return candidate
    raise ContractCitationError(
        f"Missing source PDF for {pdf_id} in {pdf_dir}; cannot verify bbox"
    )


def _clip_rect(
    bbox_json: BBox,
    page_width: float,
    page_height: float,
    padding: float = _CLIP_PADDING_PT,
) -> pymupdf.Rect:
    x0, y0, x1, y1 = bbox_json
    return pymupdf.Rect(  # type: ignore[no-untyped-call]
        max(0.0, x0 * page_width - padding),
        max(0.0, y0 * page_height - padding),
        min(page_width, x1 * page_width + padding),
        min(page_height, y1 * page_height + padding),
    )


def verify_contract_citation(
    citation: ClauseCitation,
    pdf_dir: Path,
) -> None:
    """Verify a bbox citation verbatim against the source PDF with PyMuPDF.

    Args:
        citation: Bbox-grounded citation to verify.
        pdf_dir: Directory containing source contract PDFs/manifest.

    Raises:
        ContractCitationError: If the page, verbatim quote or bbox clipped text
            does not match exactly.
    """
    pdf_path = _resolve_pdf_path(citation.pdf_id, pdf_dir)
    expected = normalize_ws(citation.verbatim_quote)
    with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
        if citation.page_number > doc.page_count:
            raise ContractCitationError(
                f"{citation.pdf_id}: page {citation.page_number} out of range"
            )
        page = doc[citation.page_number - 1]
        page_text = normalize_ws(page.get_text("text"))
        if expected not in page_text:
            raise ContractCitationError(
                f"{citation.pdf_id} p.{citation.page_number} "
                f"clause {citation.clause_id}: verbatim quote not found on page"
            )
        clip = _clip_rect(
            citation.bbox_json,
            float(page.rect.width),
            float(page.rect.height),
        )
        clipped = normalize_ws(page.get_text("text", clip=clip, sort=True))
        if clipped != expected:
            raise ContractCitationError(
                f"{citation.pdf_id} p.{citation.page_number} "
                f"clause {citation.clause_id}: bbox clip does not equal quote; "
                f"got {clipped!r}"
            )


def extract_contract_clauses(
    chunks: Sequence[object],
    *,
    pdf_dir: Path | None = None,
    verify_pdfs: bool = True,
) -> tuple[ContractClauseExtraction, ...]:
    """Classify contract chunks into typed clauses and verify bbox citations.

    Args:
        chunks: Rows from ``rag.contract_chunks`` or equivalent chunk objects.
        pdf_dir: Directory containing source PDFs for bbox verification. It is
            mandatory when ``verify_pdfs`` is true.
        verify_pdfs: Whether to verify each citation against ``pdf_dir``.

    Returns:
        Deterministically sorted typed clause extractions.

    Raises:
        ContractCitationError: If PDF verification is requested without a PDF
            directory or if a PDF bbox verification fails.
    """
    if verify_pdfs and pdf_dir is None:
        raise ContractCitationError(
            "pdf_dir is required to verify bbox citations; pass verify_pdfs=False "
            "only when citations are explicitly left unverified"
        )
    if pdf_dir is not None and not pdf_dir.is_dir():
        raise ContractCitationError(f"Contract PDF directory not found: {pdf_dir}")
    normalised = [_coerce_chunk(item) for item in chunks]
    normalised.sort(
        key=lambda c: (c.pdf_id, c.page_number, c.char_start, c.clause_id, c.chunk_id)
    )
    extractions: list[ContractClauseExtraction] = []
    for chunk in normalised:
        extraction = _classify_chunk(chunk)
        if extraction is None:
            continue
        if pdf_dir is not None and verify_pdfs:
            verify_contract_citation(extraction.citation, pdf_dir)
            extraction = extraction.model_copy(update={"citation_verified": True})
        extractions.append(extraction)
    extractions.sort(
        key=lambda e: (
            e.pdf_id,
            e.page_number,
            e.clause_id,
            e.clause_type,
            e.extraction_id,
        )
    )
    return tuple(extractions)


def _coerce_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ContractsRagInputError(f"Invalid datetime: {value!r}") from exc
    else:
        raise ContractsRagInputError(f"Invalid datetime value: {value!r}")
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _iso_z(dt: datetime) -> str:
    return _coerce_datetime(dt).isoformat().replace("+00:00", "Z")


def _coerce_telemetry(item: object) -> _TelemetryView:
    if isinstance(item, Mapping):
        source = cast(Mapping[str, Any], item)
    elif hasattr(item, "model_dump"):
        dumped = cast(Any, item).model_dump(mode="json")
        if not isinstance(dumped, Mapping):
            raise ContractsRagInputError("Telemetry model_dump must return a mapping")
        source = cast(Mapping[str, Any], dumped)
    else:
        raise ContractsRagInputError(
            f"Unsupported telemetry observation type: {type(item).__name__}"
        )
    observed_at = _coerce_datetime(source.get("observed_at"))
    observed_value = float(source.get("observed_value", 0.0))
    raw_payload: dict[str, JsonScalar] = {
        "feed": str(source.get("feed", "")),
        "node_id": str(source.get("node_id", "")),
        "metric": str(source.get("metric", "")),
        "unit": str(source.get("unit", "")),
        "observed_value": observed_value,
        "observed_at": _iso_z(observed_at),
    }
    return _TelemetryView(
        feed=str(source.get("feed", "")),
        node_id=str(source.get("node_id", "")),
        metric=str(source.get("metric", "")),
        unit=str(source.get("unit", "")),
        observed_value=observed_value,
        observed_at=observed_at,
        payload=raw_payload,
    )


def _as_tuple_str(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Sequence | set | frozenset):
        return tuple(str(item) for item in value)
    return (str(value),)


def _coerce_incident(incident: object | None) -> _IncidentView | None:
    if incident is None:
        return None
    if isinstance(incident, Mapping):
        source = cast(Mapping[str, Any], incident)
    elif hasattr(incident, "model_dump"):
        dumped = cast(Any, incident).model_dump(mode="json")
        if not isinstance(dumped, Mapping):
            raise ContractsRagInputError("Incident model_dump must return a mapping")
        source = cast(Mapping[str, Any], dumped)
    else:
        raise ContractsRagInputError(
            f"Unsupported incident type: {type(incident).__name__}"
        )
    telemetry_raw = source.get("telemetry_observations", ())
    telemetry = (
        tuple(_coerce_telemetry(item) for item in telemetry_raw)
        if isinstance(telemetry_raw, Sequence) and not isinstance(telemetry_raw, str)
        else ()
    )
    return _IncidentView(
        incident_id=(
            str(source["incident_id"])
            if source.get("incident_id") is not None
            else None
        ),
        scenario_code=(
            str(source["scenario_code"])
            if source.get("scenario_code") is not None
            else None
        ),
        feature_tags=_as_tuple_str(source.get("feature_tags")),
        start_bucket=int(source.get("start_bucket", 0)),
        duration_hours=int(source.get("duration_hours", 72)),
        disrupted_node_ids=_as_tuple_str(source.get("disrupted_node_ids")),
        disrupted_edge_ids=_as_tuple_str(source.get("disrupted_edge_ids")),
        disrupted_modes=_as_tuple_str(source.get("disrupted_modes")),
        telemetry=telemetry,
    )


def _record_list(value: object) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        records: list[dict[str, Any]] = []
        for key, row in value.items():
            if isinstance(row, Mapping):
                item = dict(cast(Mapping[str, Any], row))
                item.setdefault("_key", str(key))
            else:
                item = {"_key": str(key), "value": row}
            records.append(item)
        return records
    if isinstance(value, Sequence) and not isinstance(value, str):
        records = []
        for row in value:
            if isinstance(row, Mapping):
                records.append(dict(cast(Mapping[str, Any], row)))
            elif hasattr(row, "model_dump"):
                dumped = cast(Any, row).model_dump(mode="json")
                if isinstance(dumped, Mapping):
                    records.append(dict(cast(Mapping[str, Any], dumped)))
        return records
    return []


def _normalise_customers(value: object) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in _record_list(value):
        customer_id = item.get("customer_id", item.get("_key"))
        if customer_id is None:
            continue
        result[str(customer_id)] = item
    return result


def _normalise_orders(value: object) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in _record_list(value):
        order_id = item.get("order_id", item.get("_key"))
        if order_id is None:
            continue
        result[str(order_id)] = item
    return result


def _normalise_carrier_terms(value: object) -> dict[str, dict[str, Any]]:
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for entity_id, terms in value.items():
        if isinstance(terms, Mapping):
            result[str(entity_id)] = dict(cast(Mapping[str, Any], terms))
    return result


def _coerce_erp_context(context: Mapping[str, Any] | None) -> _ErpState:
    if context is None:
        return _ErpState()
    affected = context.get("affected_order_ids")
    affected_ids: tuple[str, ...] | None = None
    if isinstance(affected, Sequence) and not isinstance(affected, str):
        affected_ids = tuple(str(item) for item in affected)
    adr_flag = context.get("adr_segregation_enforced")
    scope3_value = context.get("scope3_carbon_penalty_eur_per_tco2e")
    fm_flag = context.get("force_majeure_acknowledged")
    return _ErpState(
        customers=_normalise_customers(context.get("customers")),
        orders=_normalise_orders(context.get("orders")),
        shipments=tuple(dict(row) for row in _record_list(context.get("shipments"))),
        carrier_terms=_normalise_carrier_terms(context.get("carrier_terms")),
        adr_segregation_enforced=(
            bool(adr_flag) if isinstance(adr_flag, bool) else None
        ),
        scope3_penalty_eur_per_tco2e=(
            float(cast(int | float | str, scope3_value))
            if scope3_value is not None
            else None
        ),
        force_majeure_acknowledged=(
            bool(fm_flag) if isinstance(fm_flag, bool) else None
        ),
        target_customer_id=(
            str(context["target_customer_id"])
            if context.get("target_customer_id") is not None
            else (
                str(context["target_vip_id"])
                if context.get("target_vip_id") is not None
                else None
            )
        ),
        affected_order_ids=affected_ids,
    )


def _table_exists(conn: psycopg.Connection[Any], schema: str, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema = %s AND table_name = %s",
        (schema, table),
    ).fetchone()
    return row is not None


def _load_chunks_from_conn(
    conn: psycopg.Connection[Any],
) -> tuple[_ContractChunk, ...]:
    if not _table_exists(conn, "rag", "contract_chunks"):
        return ()
    rows = conn.execute(_SELECT_CHUNKS_SQL).fetchall()
    return tuple(_chunk_from_row(tuple(row)) for row in rows)


def _load_erp_from_conn(conn: psycopg.Connection[Any]) -> _ErpState:
    if not _table_exists(conn, "erp", "customers"):
        return _ErpState()
    state = _ErpState(from_database=True)
    customer_rows = conn.execute(
        "SELECT customer_id, tier, sla_penalty_eur_per_hour, "
        "stoppage_cliff_eur, stoppage_threshold_hours FROM erp.customers"
    ).fetchall()
    for row in customer_rows:
        customer_id = str(row[0])
        state.customers[customer_id] = {
            "customer_id": customer_id,
            "tier": str(row[1]),
            "sla_penalty_eur_per_hour": float(row[2]),
            "stoppage_cliff_eur": float(row[3]),
            "stoppage_threshold_hours": int(row[4]),
        }
    order_rows = conn.execute(
        "SELECT order_id, customer_id, sku_id, quantity_t, due_at FROM erp.orders"
    ).fetchall()
    for row in order_rows:
        order_id = str(row[0])
        state.orders[order_id] = {
            "order_id": order_id,
            "customer_id": str(row[1]),
            "sku_id": str(row[2]),
            "quantity_t": float(row[3]),
            "due_at": _coerce_datetime(row[4]),
        }
    shipment_rows = conn.execute(
        "SELECT shipment_id, order_id, origin_node_id, destination_node_id, "
        "mode, sku_id, quantity_t FROM erp.shipments"
    ).fetchall()
    state.shipments = tuple(
        {
            "shipment_id": str(row[0]),
            "order_id": str(row[1]),
            "origin_node_id": str(row[2]),
            "destination_node_id": str(row[3]),
            "mode": str(row[4]),
            "sku_id": str(row[5]),
            "quantity_t": float(row[6]),
        }
        for row in shipment_rows
    )
    if _table_exists(conn, "erp", "execution_ledger"):
        ledger_rows = conn.execute(
            "SELECT DISTINCT incident_id FROM erp.execution_ledger"
        ).fetchall()
        state.ledger_incident_ids = tuple(sorted(str(row[0]) for row in ledger_rows))
    return state


def _order_bucket(order: Mapping[str, Any]) -> int:
    raw_due = order.get("due_at")
    due_at = _coerce_datetime(raw_due)
    return int((due_at - _BASE_TIME).total_seconds() // (_BUCKET_HOURS * 3600)) - 1


def _compute_affected_order_ids(
    incident: _IncidentView,
    erp: _ErpState,
) -> tuple[str, ...]:
    if erp.affected_order_ids is not None:
        return tuple(sorted(erp.affected_order_ids))
    if not erp.orders or not erp.shipments:
        return ()
    start_bucket = incident.start_bucket
    end_bucket = min(
        _BUCKET_COUNT,
        start_bucket + max(1, incident.duration_hours) // _BUCKET_HOURS,
    )
    nodes = set(incident.disrupted_node_ids)
    edges = set(incident.disrupted_edge_ids)
    modes = set(incident.disrupted_modes)
    shipments_by_order: dict[str, list[dict[str, Any]]] = {}
    for shipment_row in erp.shipments:
        shipments_by_order.setdefault(str(shipment_row["order_id"]), []).append(
            shipment_row
        )
    affected: list[str] = []
    for order_id in sorted(erp.orders):
        order = erp.orders[order_id]
        due_value = order.get("due_at")
        if due_value is None:
            continue
        bucket = _order_bucket(order)
        if not start_bucket <= bucket < end_bucket:
            continue
        for shipment in shipments_by_order.get(order_id, []):
            origin = str(shipment.get("origin_node_id", ""))
            destination = str(shipment.get("destination_node_id", ""))
            mode = str(shipment.get("mode", ""))
            edge_id = f"EDGE-{origin}-{destination}-{mode}"
            if (
                origin in nodes
                or destination in nodes
                or edge_id in edges
                or mode in modes
            ):
                affected.append(order_id)
                break
    return tuple(affected)


def _resolve_exposed_customers(
    erp: _ErpState,
    affected_orders: tuple[str, ...],
) -> tuple[str, ...]:
    customers: set[str] = set()
    for order_id in affected_orders:
        order = erp.orders.get(order_id)
        if order is not None and order.get("customer_id") is not None:
            customers.add(str(order["customer_id"]))
    if erp.target_customer_id is not None:
        customers.add(erp.target_customer_id)
    return tuple(sorted(customers))


def _candidate_shipments(
    erp: _ErpState,
    affected_orders: tuple[str, ...],
    *,
    incident: _IncidentView | None,
) -> list[dict[str, Any]]:
    if affected_orders:
        order_ids = set(affected_orders)
        matching = [
            shipment
            for shipment in erp.shipments
            if str(shipment.get("order_id", "")) in order_ids
        ]
        return sorted(matching, key=lambda row: str(row.get("shipment_id", "")))
    if incident is None:
        return sorted(erp.shipments, key=lambda row: str(row.get("shipment_id", "")))
    if erp.has_full_routing_data:
        return []
    return sorted(erp.shipments, key=lambda row: str(row.get("shipment_id", "")))


def _to_citation(clause: ContractClauseExtraction) -> ClauseCitation:
    return clause.citation


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6


def _float_value(value: object, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(cast(int | float | str, value))
    except (TypeError, ValueError):
        return default


def _optional_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(cast(int | float | str, value))
    except (TypeError, ValueError):
        return None


def _parse_modes(value: JsonScalar) -> set[str]:
    if not isinstance(value, str) or not value:
        return set()
    return {part.strip().upper() for part in value.split("|") if part.strip()}


def _int_value(value: object, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return round(float(cast(int | float | str, value)))
    except (TypeError, ValueError):
        return default


def _incident_prefix(incident: _IncidentView | None) -> str:
    if incident is not None and incident.incident_id:
        return incident.incident_id
    return "INCIDENT"


def _detect_addendum(
    clauses: tuple[ContractClauseExtraction, ...],
    incident: _IncidentView | None,
    erp: _ErpState,
    exposed_customers: tuple[str, ...],
    affected_orders: tuple[str, ...],
) -> list[ContractContradiction]:
    del affected_orders
    addendum_clauses = [
        c
        for c in clauses
        if c.clause_type == "service_level_penalty_cliff" and c.doc_type == "ADDENDUM"
    ]
    if not addendum_clauses:
        return []
    if exposed_customers:
        candidates = [c for c in addendum_clauses if c.entity_id in exposed_customers]
    elif incident is None or not erp.has_party_data:
        candidates = addendum_clauses
    elif not erp.has_full_routing_data and erp.customers:
        candidates = [c for c in addendum_clauses if c.entity_id in erp.customers]
    else:
        candidates = []
    results: list[ContractContradiction] = []
    base_clauses = {
        c.entity_id: c
        for c in clauses
        if c.clause_type == "base_service_level_penalty" and c.doc_type == "MSA"
    }
    for clause in candidates:
        customer = erp.customers.get(clause.entity_id)
        if customer is None:
            continue
        contract_rate = _float_value(clause.terms.get("sla_penalty_eur_per_hour"))
        contract_cliff = _float_value(clause.terms.get("stoppage_cliff_eur"))
        contract_threshold = _int_value(
            clause.terms.get("stoppage_threshold_hours"), default=-1
        )
        erp_rate = _float_value(customer.get("sla_penalty_eur_per_hour"))
        erp_cliff = _float_value(customer.get("stoppage_cliff_eur"))
        erp_threshold = _int_value(customer.get("stoppage_threshold_hours"), default=-1)
        mismatched = (
            not _close(erp_rate, contract_rate)
            or not _close(erp_cliff, contract_cliff)
            or (contract_threshold >= 0 and erp_threshold != contract_threshold)
        )
        if not mismatched:
            continue
        base = base_clauses.get(clause.entity_id)
        results.append(
            ContractContradiction(
                contradiction_id=(
                    f"CONTRA-{_incident_prefix(incident)}-ADD-{clause.clause_id}"
                ),
                contradiction_class="stale_erp_vs_addendum_cliff",
                severity="CRITICAL",
                requires_escalation=True,
                entity_table="erp.customers",
                entity_id=clause.entity_id,
                erp_record_pk=clause.entity_id,
                pdf_id=clause.pdf_id,
                doc_type=clause.doc_type,
                page_number=clause.page_number,
                clause_id=clause.clause_id,
                section_title=clause.section_title,
                bbox_json=clause.bbox_json,
                verbatim_quote=clause.verbatim_quote,
                erp_facts={
                    "sla_penalty_eur_per_hour": erp_rate,
                    "stoppage_cliff_eur": erp_cliff,
                },
                contract_facts={
                    "sla_penalty_eur_per_hour": contract_rate,
                    "stoppage_cliff_eur": contract_cliff,
                    "stoppage_threshold_hours": contract_threshold,
                },
                description=(
                    f"{clause.entity_id}: signed Addendum Clause {clause.clause_id} "
                    f"supersedes stale ERP SLA/cliff ({erp_rate} EUR/h, "
                    f"{erp_cliff} EUR cliff) with {contract_rate} EUR/h and "
                    f"{contract_cliff} EUR cliff after {contract_threshold} h."
                ),
                superseded_citation=_to_citation(base) if base is not None else None,
            )
        )
    return results


def _detect_carrier_and_adr(
    clauses: tuple[ContractClauseExtraction, ...],
    incident: _IncidentView | None,
    erp: _ErpState,
    affected_orders: tuple[str, ...],
) -> list[ContractContradiction]:
    results: list[ContractContradiction] = []
    shipments = _candidate_shipments(erp, affected_orders, incident=incident)
    for clause in clauses:
        if clause.clause_type != "carrier_emergency_surcharge":
            continue
        contract_pct = _float_value(clause.terms.get("rail_surcharge_pct"))
        contract_min = _float_value(clause.terms.get("rail_min_lot_tonnes"))
        if contract_pct <= 0.0 and contract_min <= 0.0:
            continue
        explicit = erp.carrier_terms.get(clause.entity_id)
        erp_pct: float | None
        erp_min: float | None
        if explicit is not None:
            erp_pct = _optional_float(
                explicit.get("rail_surcharge_pct", explicit.get("strike_surcharge_pct"))
            )
            erp_min = _optional_float(
                explicit.get("rail_min_lot_tonnes", explicit.get("rail_min_lot_t"))
            )
            if erp_pct is None and erp_min is None:
                continue
        elif erp.from_database:
            erp_pct = None
            erp_min = None
        else:
            continue
        if explicit is not None and (
            (erp_pct is None or contract_pct <= erp_pct + 1e-9)
            and (erp_min is None or contract_min <= erp_min + 1e-9)
        ):
            continue
        modes = _parse_modes(clause.terms.get("applies_to_modes"))
        relevant = [
            shipment
            for shipment in shipments
            if not modes or str(shipment.get("mode", "")).upper() in modes
        ]
        if not relevant:
            continue
        evidence = relevant[0]
        shipment_id = str(evidence.get("shipment_id", ""))
        if not shipment_id:
            continue
        erp_facts: dict[str, JsonScalar] = {
            "shipment_id": shipment_id,
            "mode": str(evidence.get("mode", "")),
            "quantity_t": _float_value(evidence.get("quantity_t")),
            "rail_surcharge_pct": erp_pct,
            "rail_min_lot_tonnes": erp_min,
        }
        results.append(
            ContractContradiction(
                contradiction_id=(
                    f"CONTRA-{_incident_prefix(incident)}-TARIFF-{clause.clause_id}"
                ),
                contradiction_class="hidden_carrier_surcharge_min_lot_adr",
                severity="HIGH",
                requires_escalation=True,
                entity_table="erp.shipments",
                entity_id=clause.entity_id,
                erp_record_pk=shipment_id,
                pdf_id=clause.pdf_id,
                doc_type=clause.doc_type,
                page_number=clause.page_number,
                clause_id=clause.clause_id,
                section_title=clause.section_title,
                bbox_json=clause.bbox_json,
                verbatim_quote=clause.verbatim_quote,
                erp_facts=erp_facts,
                contract_facts=dict(clause.terms),
                description=(
                    f"{clause.entity_id}: shipment {shipment_id} is exposed "
                    f"without the Clause {clause.clause_id} emergency tariff "
                    f"({contract_pct:g}% surcharge, {contract_min:g} t rail "
                    "minimum lot)."
                ),
            )
        )

    for clause in clauses:
        if clause.clause_type != "adr_segregation":
            continue
        erp_enforced = erp.adr_segregation_enforced
        if erp_enforced is True:
            continue
        if erp_enforced is None and not erp.from_database:
            continue
        segregated_raw = clause.terms.get("segregated_skus")
        segregated = (
            {part for part in str(segregated_raw).split("|") if part}
            if isinstance(segregated_raw, str) and segregated_raw
            else set()
        )
        restricted_raw = clause.terms.get("restricted_skus")
        restricted = (
            {part for part in str(restricted_raw).split("|") if part}
            if isinstance(restricted_raw, str) and restricted_raw
            else segregated
        )
        if not segregated or not restricted:
            continue
        relevant = [
            shipment
            for shipment in shipments
            if str(shipment.get("sku_id", "")) in restricted
        ]
        if not relevant:
            continue
        evidence = relevant[0]
        shipment_id = str(evidence.get("shipment_id", ""))
        if not shipment_id:
            continue
        enforcement_state = False if erp_enforced is False else erp_enforced
        results.append(
            ContractContradiction(
                contradiction_id=(
                    f"CONTRA-{_incident_prefix(incident)}-ADR-{clause.clause_id}"
                ),
                contradiction_class="hidden_carrier_surcharge_min_lot_adr",
                severity="HIGH",
                requires_escalation=True,
                entity_table="erp.shipments",
                entity_id=clause.entity_id,
                erp_record_pk=shipment_id,
                pdf_id=clause.pdf_id,
                doc_type=clause.doc_type,
                page_number=clause.page_number,
                clause_id=clause.clause_id,
                section_title=clause.section_title,
                bbox_json=clause.bbox_json,
                verbatim_quote=clause.verbatim_quote,
                erp_facts={
                    "shipment_id": shipment_id,
                    "sku_id": str(evidence.get("sku_id", "")),
                    "mode": str(evidence.get("mode", "")),
                    "quantity_t": _float_value(evidence.get("quantity_t")),
                    "adr_segregation_enforced": enforcement_state,
                },
                contract_facts=dict(clause.terms),
                description=(
                    f"{clause.entity_id}: ADR Class 3 segregation required by "
                    f"Clause {clause.clause_id} is not recorded on ERP shipment "
                    f"{shipment_id} ({evidence.get('sku_id', '')})."
                ),
            )
        )
    return results


def _detect_scope3(
    clauses: tuple[ContractClauseExtraction, ...],
    incident: _IncidentView | None,
    erp: _ErpState,
    affected_orders: tuple[str, ...],
) -> list[ContractContradiction]:
    if erp.has_full_routing_data and not affected_orders:
        return []
    shipments = _candidate_shipments(erp, affected_orders, incident=incident)
    if not shipments:
        return []
    evidence = shipments[0]
    shipment_id = str(evidence.get("shipment_id", ""))
    if not shipment_id:
        return []
    results: list[ContractContradiction] = []
    for clause in clauses:
        if clause.clause_type != "scope3_carbon_excess_penalty":
            continue
        contract_penalty = _float_value(clause.terms.get("penalty_eur_per_tco2e"))
        contract_threshold = _float_value(clause.terms.get("threshold_gco2e_per_t_km"))
        if contract_penalty <= 0.0:
            continue
        erp_penalty = erp.scope3_penalty_eur_per_tco2e
        if erp_penalty is None:
            if not erp.from_database:
                continue
        elif contract_penalty <= erp_penalty + 1e-9:
            continue
        results.append(
            ContractContradiction(
                contradiction_id=(
                    f"CONTRA-{_incident_prefix(incident)}-ESG-{clause.clause_id}"
                ),
                contradiction_class="scope3_carbon_excess_penalty",
                severity="MEDIUM",
                requires_escalation=False,
                entity_table="erp.shipments",
                entity_id=clause.entity_id,
                erp_record_pk=shipment_id,
                pdf_id=clause.pdf_id,
                doc_type=clause.doc_type,
                page_number=clause.page_number,
                clause_id=clause.clause_id,
                section_title=clause.section_title,
                bbox_json=clause.bbox_json,
                verbatim_quote=clause.verbatim_quote,
                erp_facts={
                    "shipment_id": shipment_id,
                    "mode": str(evidence.get("mode", "")),
                    "quantity_t": _float_value(evidence.get("quantity_t")),
                    "scope3_carbon_penalty_eur_per_tco2e": erp_penalty,
                },
                contract_facts=dict(clause.terms),
                description=(
                    f"{clause.entity_id}: shipment {shipment_id} is planned "
                    f"without the Clause {clause.clause_id} Scope 3 carbon "
                    f"penalty of {contract_penalty:g} EUR/tCO2e above "
                    f"{contract_threshold:g} gCO2e/t-km."
                ),
            )
        )
    return results


def _telemetry_matches(
    observation: _TelemetryView,
    terms: Mapping[str, JsonScalar],
    incident_duration_hours: int,
) -> bool:
    metric = observation.metric.lower()
    unit = observation.unit.lower()
    value = observation.observed_value
    min_duration = int(_float_value(terms.get("min_wave_duration_hours"), default=6.0))
    wave_threshold = terms.get("wave_threshold_m")
    if (
        isinstance(wave_threshold, int | float)
        and ("wave" in metric or "swell" in metric or unit in {"m", "meter", "meters"})
        and value > float(wave_threshold)
        and incident_duration_hours >= min_duration
    ):
        return True
    wind_threshold = terms.get("wind_gust_threshold_kmh")
    return bool(
        isinstance(wind_threshold, int | float)
        and ("gust" in metric or "wind" in metric or unit == "km/h")
        and value > float(wind_threshold)
        and incident_duration_hours >= min_duration
    )


def _detect_force_majeure(
    clauses: tuple[ContractClauseExtraction, ...],
    incident: _IncidentView | None,
    erp: _ErpState,
    exposed_customers: tuple[str, ...],
) -> list[ContractContradiction]:
    if incident is None or not incident.telemetry:
        return []
    acknowledged = erp.force_majeure_acknowledged
    ledger_record_found: bool | None = None
    if acknowledged is None and erp.from_database and incident.incident_id is not None:
        ledger_record_found = incident.incident_id in erp.ledger_incident_ids
        acknowledged = ledger_record_found
    if acknowledged is None or acknowledged:
        return []
    fm_clauses = [c for c in clauses if c.clause_type == "force_majeure_trigger"]
    if not fm_clauses:
        return []
    chosen: list[ContractClauseExtraction] = []
    if exposed_customers:
        chosen = [
            c
            for c in fm_clauses
            if c.doc_type == "ADDENDUM" and c.entity_id in exposed_customers
        ]
    elif erp.customers:
        chosen = [
            c
            for c in fm_clauses
            if c.doc_type == "ADDENDUM" and c.entity_id in erp.customers
        ]
    elif not erp.has_party_data:
        chosen = [c for c in fm_clauses if c.doc_type == "ADDENDUM"]
    if not chosen:
        chosen = [c for c in fm_clauses if c.doc_type == "ADR_ESG_CHARTER"][:1]
    if not chosen:
        return []
    results: list[ContractContradiction] = []
    for clause in chosen:
        observation = next(
            (
                obs
                for obs in incident.telemetry
                if _telemetry_matches(obs, clause.terms, incident.duration_hours)
            ),
            None,
        )
        if observation is None:
            continue
        entity_id = clause.entity_id
        if clause.doc_type == "ADDENDUM" and entity_id in erp.customers:
            entity_table = "erp.customers"
            record_pk = entity_id
        else:
            entity_table = "erp.execution_ledger"
            record_pk = incident.incident_id or entity_id
        erp_facts: dict[str, JsonScalar] = {"force_majeure_acknowledged": False}
        if ledger_record_found is not None:
            erp_facts["ledger_record_found"] = ledger_record_found
        facts: dict[str, JsonScalar] = {
            **clause.terms,
            "telemetry_verified": True,
            "telemetry_sha256": observation.sha256,
        }
        threshold = _float_value(clause.terms.get("wave_threshold_m"))
        results.append(
            ContractContradiction(
                contradiction_id=(
                    f"CONTRA-{_incident_prefix(incident)}-FM-{clause.clause_id}"
                ),
                contradiction_class="force_majeure_eligibility",
                severity="HIGH",
                requires_escalation=True,
                entity_table=entity_table,
                entity_id=entity_id,
                erp_record_pk=record_pk,
                pdf_id=clause.pdf_id,
                doc_type=clause.doc_type,
                page_number=clause.page_number,
                clause_id=clause.clause_id,
                section_title=clause.section_title,
                bbox_json=clause.bbox_json,
                verbatim_quote=clause.verbatim_quote,
                erp_facts=erp_facts,
                contract_facts=facts,
                description=(
                    f"{entity_id}: {observation.feed} {observation.metric}="
                    f"{observation.observed_value:g} {observation.unit} at "
                    f"{observation.node_id} satisfies Force Majeure Clause "
                    f"{clause.clause_id} (threshold {threshold:g} m) without "
                    "ERP acknowledgement."
                ),
            )
        )
    return results


def _detect_all(
    clauses: tuple[ContractClauseExtraction, ...],
    incident_view: _IncidentView | None,
    erp: _ErpState,
    affected_order_ids: Sequence[str] | None = None,
) -> tuple[ContractContradiction, ...]:
    if affected_order_ids is not None:
        erp.affected_order_ids = tuple(str(value) for value in affected_order_ids)
    affected_orders = (
        _compute_affected_order_ids(incident_view, erp)
        if incident_view is not None
        else tuple(sorted(erp.affected_order_ids or ()))
    )
    exposed_customers = _resolve_exposed_customers(erp, affected_orders)
    contradictions: list[ContractContradiction] = []
    contradictions.extend(
        _detect_addendum(
            clauses, incident_view, erp, exposed_customers, affected_orders
        )
    )
    contradictions.extend(
        _detect_carrier_and_adr(clauses, incident_view, erp, affected_orders)
    )
    contradictions.extend(_detect_scope3(clauses, incident_view, erp, affected_orders))
    contradictions.extend(
        _detect_force_majeure(clauses, incident_view, erp, exposed_customers)
    )
    deduped: dict[tuple[str, str, str, str], ContractContradiction] = {}
    for item in contradictions:
        key = (
            item.contradiction_class,
            item.entity_id,
            item.pdf_id,
            item.clause_id,
        )
        deduped.setdefault(key, item)
    return tuple(
        sorted(
            deduped.values(),
            key=lambda c: (
                c.contradiction_class,
                c.entity_id,
                c.pdf_id,
                c.page_number,
                c.clause_id,
            ),
        )
    )


def detect_contract_contradictions(
    clauses: Sequence[ContractClauseExtraction],
    *,
    incident: object | None = None,
    erp_context: Mapping[str, Any] | None = None,
    affected_order_ids: Sequence[str] | None = None,
) -> tuple[ContractContradiction, ...]:
    """Detect the four legal trap classes against ERP facts and telemetry.

    Args:
        clauses: Extracted contract clauses.
        incident: Incident payload/model with disruption and telemetry fields.
        erp_context: Explicit ERP snapshot (customers/orders/shipments plus
            optional carrier terms, ADR/carbon flags, affected order overrides).
        affected_order_ids: Optional explicit affected order list override.

    Returns:
        Deterministically sorted contradictions with verified bbox citations.
    """
    return _detect_all(
        tuple(clauses),
        _coerce_incident(incident),
        _coerce_erp_context(erp_context),
        affected_order_ids=affected_order_ids,
    )


def _resolve_chunks(
    *,
    chunks: Sequence[object] | None,
    conn: psycopg.Connection[Any] | None,
    database_url: str | None,
    pdf_dir: Path | None,
) -> tuple[object, ...]:
    if chunks is not None:
        return tuple(chunks)
    if conn is not None:
        loaded = _load_chunks_from_conn(conn)
        if loaded:
            return loaded
        if pdf_dir is not None and pdf_dir.is_dir():
            return build_chunk_records(pdf_dir)
        return loaded
    if database_url is not None:
        with connect(database_url) as own_conn:
            loaded = _load_chunks_from_conn(own_conn)
        if loaded:
            return loaded
        if pdf_dir is not None and pdf_dir.is_dir():
            return build_chunk_records(pdf_dir)
        return loaded
    if pdf_dir is not None and pdf_dir.is_dir():
        return build_chunk_records(pdf_dir)
    from control_tower.config import Settings  # local import keeps graph imports light

    settings = Settings()
    with connect(settings.database_url) as own_conn:
        return _load_chunks_from_conn(own_conn)


def _resolve_erp(
    *,
    conn: psycopg.Connection[Any] | None,
    database_url: str | None,
    erp_context: Mapping[str, Any] | None,
) -> _ErpState:
    if erp_context is not None:
        return _coerce_erp_context(erp_context)
    if conn is not None:
        return _load_erp_from_conn(conn)
    try:
        if database_url is not None:
            with connect(database_url, connect_timeout=1) as own_conn:
                return _load_erp_from_conn(own_conn)
        from control_tower.config import Settings

        settings = Settings()
        with connect(settings.database_url, connect_timeout=1) as own_conn:
            return _load_erp_from_conn(own_conn)
    except psycopg.Error as exc:
        logger.info("ERP state unavailable for contracts RAG (%s)", exc)
        return _ErpState()


def run_contracts_rag(
    incident: object,
    *,
    chunks: Sequence[object] | None = None,
    conn: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
    pdf_dir: Path | None = None,
    erp_context: Mapping[str, Any] | None = None,
    affected_order_ids: Sequence[str] | None = None,
    verify_pdfs: bool = True,
) -> ContractsRagResult:
    """Run extraction + citation verification + contradiction detection.

    Args:
        incident: Incident payload/model or mapping with incident fields.
        chunks: Optional preloaded rows instead of reading Postgres/pdf_dir.
        conn: Optional PostgreSQL connection reused for chunks and ERP reads.
        database_url: Optional PostgreSQL URL when no connection is supplied.
        pdf_dir: Directory of contract PDFs for bbox verification; mandatory
            when ``verify_pdfs`` is true.
        erp_context: Optional explicit ERP snapshot overriding DB reads.
        affected_order_ids: Optional explicit affected order override.
        verify_pdfs: Whether to verify citations against ``pdf_dir``.

    Returns:
        Deterministic ``ContractsRagResult`` envelope.
    """
    resolved_chunks = _resolve_chunks(
        chunks=chunks,
        conn=conn,
        database_url=database_url,
        pdf_dir=pdf_dir,
    )
    clauses = extract_contract_clauses(
        resolved_chunks,
        pdf_dir=pdf_dir,
        verify_pdfs=verify_pdfs,
    )
    erp = _resolve_erp(
        conn=conn,
        database_url=database_url,
        erp_context=erp_context,
    )
    incident_view = _coerce_incident(incident)
    contradictions = _detect_all(
        clauses,
        incident_view,
        erp,
        affected_order_ids=affected_order_ids,
    )
    verified_count = sum(1 for clause in clauses if clause.citation_verified)
    return ContractsRagResult(
        incident_id=incident_view.incident_id if incident_view else None,
        clauses=clauses,
        contradictions=contradictions,
        citations_verified=verified_count,
        pdf_ids=tuple(sorted({clause.pdf_id for clause in clauses})),
    )


def contracts_rag_node(
    state: Mapping[str, Any],
    *,
    chunks: Sequence[object] | None = None,
    conn: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
    pdf_dir: Path | None = None,
    erp_context: Mapping[str, Any] | None = None,
    settings: object | None = None,
) -> dict[str, Any]:
    """LangGraph node wrapper returning JSON-serializable ``contracts_rag``.

    The incident is read from ``state["incident"]`` (or directly from state
    when it carries ``incident_id``). Optional state keys ``contract_chunks``,
    ``erp_context``, ``pdf_dir`` and ``affected_order_ids`` override defaults.
    """
    if database_url is None and settings is not None:
        candidate = getattr(settings, "database_url", None)
        if isinstance(candidate, str) and candidate:
            database_url = candidate
    incident: Any = state.get("incident")
    if incident is None:
        if "incident_id" in state:
            incident = dict(state)
        else:
            raise ValueError("contracts_rag_node state must include 'incident'")
    state_chunks = state.get("contract_chunks")
    resolved_chunks = chunks
    if resolved_chunks is None and isinstance(state_chunks, Sequence):
        resolved_chunks = tuple(state_chunks)
    state_pdf = state.get("pdf_dir")
    resolved_pdf_dir = pdf_dir
    if resolved_pdf_dir is None and isinstance(state_pdf, str | Path):
        resolved_pdf_dir = Path(state_pdf)
    if resolved_pdf_dir is None:
        raise ContractsRagInputError(
            "contracts_rag_node requires an explicit pdf_dir for bbox citation "
            "verification (from argument or state['pdf_dir'])"
        )
    state_erp = state.get("erp_context")
    resolved_erp = erp_context
    if resolved_erp is None and isinstance(state_erp, Mapping):
        resolved_erp = cast(Mapping[str, Any], state_erp)
    state_affected = state.get("affected_order_ids")
    affected_override: Sequence[str] | None = None
    if isinstance(state_affected, Sequence) and not isinstance(state_affected, str):
        affected_override = tuple(str(item) for item in state_affected)
    result = run_contracts_rag(
        incident,
        chunks=resolved_chunks,
        conn=conn,
        database_url=database_url,
        pdf_dir=resolved_pdf_dir,
        erp_context=resolved_erp,
        affected_order_ids=affected_override,
    )
    return {"contracts_rag": result.model_dump(mode="json")}


contracts_rag_agent = contracts_rag_node
