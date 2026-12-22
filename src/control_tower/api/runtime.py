"""Application service runtime: synthetic data, lakehouse, RAG and graph wiring.

``ApiRuntime`` holds only immutable configuration paths and the deterministic
synthetic dataset. Every streamed request opens its own PostgreSQL
checkpointer/graph so concurrent SSE sessions never share connections or
runtime handles (LangGraph state remains strictly JSON/msgpack serializable).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import psycopg

from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.domain.explainability import (
    WhyThisPlanReport,
    build_why_this_plan,
)
from control_tower.domain.force_majeure import (
    DEFAULT_WAVE_THRESHOLD_M,
    DEFAULT_WIND_GUST_THRESHOLD_KMH,
)
from control_tower.domain.models import (
    ParetoFrontierResult,
    SolutionPlan,
    SolverProblem,
)
from control_tower.domain.sensitivity import SensitivityReport
from control_tower.domain.what_if import (
    WhatIfConstraint,
    merge_what_if_dsl,
    validate_what_if_dsl,
)
from control_tower.evals.chaos_models import ChaosReport
from control_tower.evals.metrics import AblationRow, EvalReport, MetricResult
from control_tower.external.dgt_datex2 import DgtTrafficClient
from control_tower.external.open_meteo import OpenMeteoClient
from control_tower.external.osrm import OsrmRouteClient
from control_tower.external.sea_lanes import load_sea_lanes
from control_tower.external.snapshots import load_manifest
from control_tower.graph.nodes.dry_run_diff import (
    DryRunRequest,
    ErpMutation,
    LegalCitation,
    LegalNoticeRequest,
    TelemetryProof,
)
from control_tower.graph.nodes.waiver_arbitrage import WaiverArbitrageConfig
from control_tower.graph.state import ControlTowerState
from control_tower.graph.what_if import (
    network_context_for_problem,
    parse_what_if_nl,
)
from control_tower.lakehouse.health import (
    LakehouseHealthReport,
    build_delta_health_report,
    build_lakehouse_health_report,
    build_quarantine_impact_report,
)
from control_tower.ops.addendum_watcher import AddendumWatcherService
from control_tower.ops.audit import NodeAuditRecord, NodeAuditStore
from control_tower.ops.copilot import OpsCopilotService
from control_tower.ops.memory import IncidentMemoryStore
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.rag.render_page import (
    DEFAULT_DPI,
    RenderedPage,
    normalized_bbox_to_pixels,
    render_page,
)
from control_tower.reporting.post_mortem import (
    PostMortemBranch,
    PostMortemCitation,
    PostMortemContent,
    PostMortemLedgerEntry,
    PostMortemPdfBundle,
    PostMortemTelemetryProof,
    build_post_mortem_pdf,
)
from control_tower.synthetic.generator import (
    BASE_TIME,
    IncidentSpec,
    SyntheticDataset,
    generate_dataset,
)
from control_tower.synthetic.network import (
    IBERIA_LAT_BOUNDS,
    IBERIA_LON_BOUNDS,
    NETWORK,
    Customer,
)
from control_tower.synthetic.pdf_factory import (
    MANIFEST_FILENAME,
    ContractManifest,
    ContractManifestEntry,
    build_contract_corpus,
    normalize_ws,
)

if TYPE_CHECKING:
    from control_tower.graph.builder import GraphDependencies
    from control_tower.graph.llm import LLMClient
    from control_tower.watchdog.service import WatchdogService

from .replay import ReplayEngine
from .schemas import (
    AblationResponse,
    ContractClauseBox,
    ContractPageMetadata,
    DgtIncidentPinView,
    GeospatialTelemetryProvenance,
    GeospatialThresholds,
    IncidentListResponse,
    IncidentSummary,
    LakehouseDeltaDiffResponse,
    NetworkBounds,
    NetworkNodeView,
    NetworkResponse,
    NetworkTelemetryResponse,
    NodeInventoryBaselineView,
    NodeWeatherView,
    OsrmRouteView,
    SeaLaneView,
    SplitFilter,
    WhatIfRequest,
    WhatIfResponse,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"
DEFAULT_PDF_DIR = PROJECT_ROOT / "data" / "contracts"
DEFAULT_CACHE_DIR = PROJECT_ROOT / "data" / "cache" / "pdf_pages"
DEFAULT_EVAL_OUTPUT_DIR = PROJECT_ROOT / "data" / "evals"
DEFAULT_CHAOS_REPORT_PATH = PROJECT_ROOT / "data" / "outputs" / "chaos_report.json"
DEFAULT_REPLAY_DIR = PROJECT_ROOT / "data" / "replays"
DEFAULT_REFERENCE_TIME = datetime(2026, 3, 15, 8, 0, tzinfo=UTC)
LIVE_TELEMETRY_TTL_SECONDS = 300.0
LIVE_TELEMETRY_FETCH_TIMEOUT_SECONDS = 4.0

_PDF_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FEED_NAMES = ("dev", "golden")


class ApiRuntimeError(RuntimeError):
    """Raised when API runtime configuration or backing data is unusable."""


def _parse_effective_at(state: Mapping[str, Any]) -> datetime:
    """Resolve the branch's effective timestamp with a deterministic default."""
    raw = state.get("reference_time")
    if isinstance(raw, str) and raw.strip():
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return DEFAULT_REFERENCE_TIME


def _safe_child(base: Path, relative: str) -> Path | None:
    """Resolve ``relative`` under ``base`` or return ``None`` on traversal."""
    if not relative or relative in {".", ".."} or ".." in Path(relative).parts:
        return None
    base_resolved = base.resolve()
    candidate = (base_resolved / relative).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError:
        return None
    return candidate


def _node_view(node: Any) -> NetworkNodeView:
    """Project any network node model into the unified API node view."""
    if isinstance(node, Customer):
        return NetworkNodeView(
            node_id=node.node_id,
            node_type="customer",
            name=node.name,
            city=node.city,
            province=node.province,
            latitude=node.latitude,
            longitude=node.longitude,
            tier=node.tier,
            sla_penalty_eur_per_hour=node.sla_penalty_eur_per_hour,
            stoppage_cliff_eur=node.stoppage_cliff_eur,
            stoppage_threshold_hours=node.stoppage_threshold_hours,
            served_sku_ids=node.served_sku_ids,
            nominal_daily_demand_t=node.nominal_daily_demand_t,
        )
    return NetworkNodeView(
        node_id=node.node_id,
        node_type=node.node_type,
        name=node.name,
        city=node.city,
        province=node.province,
        latitude=node.latitude,
        longitude=node.longitude,
    )


class ApiRuntime:
    """Resolved service dependencies shared by the FastAPI routes."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        dataset: SyntheticDataset | None = None,
        warehouse_path: Path | None = None,
        pdf_dir: Path | None = None,
        snapshot_dir: Path | None = None,
        cache_dir: Path | None = None,
        eval_output_dir: Path | None = None,
        chaos_report_path: Path | None = None,
        replay_dir: Path | None = None,
        database_url: str | None = None,
        arbitrage_config: WaiverArbitrageConfig | None = None,
        telemetry_ttl_seconds: float = LIVE_TELEMETRY_TTL_SECONDS,
    ) -> None:
        """Create a runtime with explicit paths and deterministic dataset."""
        self.settings = settings if settings is not None else Settings()
        self.dataset = dataset if dataset is not None else generate_dataset()
        self.warehouse_path = (
            warehouse_path
            if warehouse_path is not None
            else self.settings.delta_root.parent / "control_tower.duckdb"
        )
        self.pdf_dir = pdf_dir if pdf_dir is not None else DEFAULT_PDF_DIR
        self.snapshot_dir = (
            snapshot_dir if snapshot_dir is not None else DEFAULT_SNAPSHOT_DIR
        )
        self.cache_dir = cache_dir if cache_dir is not None else DEFAULT_CACHE_DIR
        self.eval_output_dir = (
            eval_output_dir if eval_output_dir is not None else DEFAULT_EVAL_OUTPUT_DIR
        )
        self.chaos_report_path = (
            chaos_report_path
            if chaos_report_path is not None
            else DEFAULT_CHAOS_REPORT_PATH
        )
        self.replay_dir = replay_dir if replay_dir is not None else DEFAULT_REPLAY_DIR
        self.replay = ReplayEngine(self.replay_dir)
        self.database_url = (
            database_url if database_url is not None else self.settings.database_url
        )
        self.audit_store = NodeAuditStore(self.database_url)
        self.memory = IncidentMemoryStore(self.database_url)
        self.copilot = OpsCopilotService(
            self,
            rate_limit_per_minute=self.settings.copilot_rate_limit_per_minute,
        )
        self.addendum_watcher = AddendumWatcherService(
            database_url=self.database_url,
            watch_dir=self.settings.addendum_watch_dir,
            state_file=self.settings.addendum_watch_state_file,
        )
        self._ops_schema_lock = threading.Lock()
        self._ops_schema_ready = False
        self.arbitrage_config = (
            arbitrage_config
            if arbitrage_config is not None
            else WaiverArbitrageConfig(max_re_solves=3)
        )
        self.incidents_by_id: dict[str, IncidentSpec] = {
            incident.incident_id: incident for incident in self.dataset.incidents
        }
        self.llm: LLMClient | None = None
        if self.settings.app_mode == "live" and self.settings.llm_api_key is not None:
            from control_tower.graph.llm import resolve_llm_client

            self.llm = resolve_llm_client(self.settings)
        self._contracts_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._telemetry_lock = threading.Lock()
        self._telemetry_ttl_seconds = max(0.0, float(telemetry_ttl_seconds))
        self._telemetry_cache: NetworkTelemetryResponse | None = None
        self._telemetry_cached_at: float | None = None
        self._reserved_threads: set[str] = set()
        self._reserved_branches: dict[str, set[str]] = {}
        self._watchdog: WatchdogService | None = None

    def ensure_ops_schema(self) -> None:
        """Apply pending migrations once so v2.1 ops tables are available."""
        with self._ops_schema_lock:
            if self._ops_schema_ready:
                return
            with connect(self.database_url, autocommit=True) as conn:
                apply_migrations(conn)
            self._ops_schema_ready = True

    def record_node_audit(self, record: NodeAuditRecord) -> None:
        """Best-effort persistence for one live per-node audit record."""
        try:
            if not self._ops_schema_ready:
                self.ensure_ops_schema()
            self.audit_store.record(record)
        except Exception as exc:  # pragma: no cover - never break graph execution
            logger.debug(
                "Node audit persistence skipped for %s: %s", record.node_name, exc
            )

    def remember_incident_memory(
        self,
        state: Mapping[str, Any],
        *,
        source: str = "replay",
    ) -> None:
        """Best-effort pgvector incident memory upsert from branch state."""
        incident_id = str(state.get("incident_id") or "").strip()
        thread_id = str(state.get("thread_id") or "").strip()
        branch_id = str(state.get("branch_id") or "v1").strip()
        if not incident_id or not thread_id:
            return
        try:
            if not self._ops_schema_ready:
                self.ensure_ops_schema()
            frontier = state.get("pareto_frontier") or {}
            selected = state.get("selected_plan") or {}
            metrics = selected.get("metrics") if isinstance(selected, Mapping) else None
            plan_status = (
                str(frontier.get("status"))
                if isinstance(frontier, Mapping) and frontier.get("status")
                else "UNKNOWN"
            )
            selected_plan_id = (
                str(selected.get("plan_id"))
                if isinstance(selected, Mapping) and selected.get("plan_id")
                else ""
            )
            execution = state.get("erp_execution") or {}
            decision = state.get("hitl_decision") or {}
            outcome = (
                "committed"
                if isinstance(execution, Mapping) and execution.get("applied")
                else str(decision.get("decision"))
                if isinstance(decision, Mapping) and decision.get("decision")
                else "replay_baseline"
            )
            customer_ids = (
                state.get("sql_impact", {}).get("affected_customer_ids")
                if isinstance(state.get("sql_impact"), Mapping)
                else None
            )
            entity_id = (
                str(customer_ids[0])
                if isinstance(customer_ids, Sequence)
                and not isinstance(customer_ids, str | bytes)
                and customer_ids
                else ""
            )
            summary = (
                f"Incident {incident_id} branch {branch_id} {source}: "
                f"plan_status={plan_status} selected_plan={selected_plan_id or 'none'} "
                f"outcome={outcome}"
            )
            self.memory.remember_incident(
                incident_id=incident_id,
                thread_id=thread_id,
                branch_id=branch_id,
                outcome=outcome,
                summary=summary,
                scenario_code=str(
                    (state.get("incident") or {}).get("scenario_code")
                    if isinstance(state.get("incident"), Mapping)
                    else ""
                ),
                entity_id=entity_id,
                payload={
                    "plan_status": plan_status,
                    "selected_plan_id": selected_plan_id,
                    "metrics": dict(metrics) if isinstance(metrics, Mapping) else {},
                    "branch_kind": str(state.get("branch_kind") or "baseline"),
                    "parent_branch_id": state.get("parent_branch_id"),
                    "node_execution_counts": dict(
                        state.get("node_execution_counts") or {}
                    ),
                },
            )
        except Exception as exc:  # pragma: no cover - memory must not break runs
            logger.debug("Incident memory upsert skipped for %s: %s", incident_id, exc)

    def remember_decision_memory(
        self,
        *,
        incident_id: str,
        thread_id: str,
        branch_id: str,
        decision: Literal["APPROVED", "REJECTED"],
        actor: str,
        notes: str = "",
        entity_id: str = "",
        idempotency_key: str | None = None,
        action: Mapping[str, Any] | None = None,
        summary: str | None = None,
    ) -> None:
        """Best-effort pgvector decision memory upsert."""
        try:
            if not self._ops_schema_ready:
                self.ensure_ops_schema()
            self.memory.remember_decision(
                incident_id=incident_id,
                thread_id=thread_id,
                branch_id=branch_id,
                decision=decision,
                actor=actor,
                notes=notes,
                entity_id=entity_id,
                idempotency_key=idempotency_key,
                action=action,
                summary=summary,
            )
        except Exception as exc:  # pragma: no cover - memory must not break runs
            logger.debug("Decision memory upsert skipped for %s: %s", incident_id, exc)

    @property
    def watchdog(self) -> WatchdogService:
        """Return the lazily constructed persistent Proactive Watchdog service."""
        if self._watchdog is None:
            from control_tower.watchdog.service import WatchdogService

            self._watchdog = WatchdogService(self)
        return self._watchdog

    def try_reserve_thread(self, thread_id: str) -> bool:
        """Reserve a fresh thread id so concurrent runs cannot interleave."""
        with self._state_lock:
            if thread_id in self._reserved_threads:
                return False
            self._reserved_threads.add(thread_id)
            return True

    def release_thread(self, thread_id: str) -> None:
        """Release a thread reservation after its SSE stream terminates."""
        with self._state_lock:
            self._reserved_threads.discard(thread_id)

    def reserve_fork_branch(
        self,
        thread_id: str,
        existing: set[str],
        requested_branch_id: str | None,
    ) -> str:
        """Atomically reserve the next ``fork-N`` name for a thread."""
        with self._state_lock:
            reserved = self._reserved_branches.setdefault(thread_id, set())
            taken = existing | reserved
            if requested_branch_id is not None:
                if requested_branch_id in taken:
                    raise FileExistsError(
                        f"Branch {requested_branch_id!r} already exists for "
                        f"thread {thread_id!r}"
                    )
                reserved.add(requested_branch_id)
                return requested_branch_id
            index = 1
            while f"fork-{index}" in taken:
                index += 1
            branch_id = f"fork-{index}"
            reserved.add(branch_id)
            return branch_id

    def release_fork_branch(self, thread_id: str, branch_id: str) -> None:
        """Release a branch reservation after its SSE stream terminates."""
        with self._state_lock:
            reserved = self._reserved_branches.get(thread_id)
            if reserved is None:
                return
            reserved.discard(branch_id)
            if not reserved:
                self._reserved_branches.pop(thread_id, None)

    # --- Incidents & network -------------------------------------------------
    def list_incidents(self, split: SplitFilter = "dev") -> IncidentListResponse:
        """Return the filtered synthetic incident catalogue."""
        if split == "all":
            selected = self.dataset.incidents
        else:
            selected = tuple(
                incident
                for incident in self.dataset.incidents
                if incident.split == split
            )
        counts_by_split = {
            name: sum(1 for item in self.dataset.incidents if item.split == name)
            for name in _FEED_NAMES
        }
        family_counter = Counter(item.family.value for item in selected)
        return IncidentListResponse(
            split=split,
            seed=self.dataset.seed,
            count=len(selected),
            counts_by_split=counts_by_split,
            counts_by_family=dict(sorted(family_counter.items())),
            incidents=tuple(IncidentSummary.from_spec(item) for item in selected),
        )

    def get_incident(self, incident_id: str) -> IncidentSpec:
        """Return one synthetic incident or raise ``KeyError``."""
        try:
            return self.incidents_by_id[incident_id]
        except KeyError as exc:
            raise KeyError(f"Unknown incident_id: {incident_id}") from exc

    def network(self) -> NetworkResponse:
        """Return the full synthetic Iberian network topology."""
        return NetworkResponse(
            nodes=tuple(_node_view(node) for node in NETWORK.nodes),
            edges=NETWORK.edges,
            skus=NETWORK.skus,
            bounds=NetworkBounds(
                min_latitude=IBERIA_LAT_BOUNDS[0],
                max_latitude=IBERIA_LAT_BOUNDS[1],
                min_longitude=IBERIA_LON_BOUNDS[0],
                max_longitude=IBERIA_LON_BOUNDS[1],
            ),
            counts={
                "terminals": len(NETWORK.terminals),
                "hubs": len(NETWORK.hubs),
                "customers": len(NETWORK.customers),
                "nodes": len(NETWORK.nodes),
                "edges": len(NETWORK.edges),
                "skus": len(NETWORK.skus),
            },
        )

    def network_telemetry(
        self,
        *,
        max_dgt_pins: int = 80,
    ) -> NetworkTelemetryResponse:
        """Return cached real OSRM polylines, Open-Meteo, DGT pins and stock."""
        feed_mode: Literal["live", "snapshot"] = (
            "snapshot"
            if self.settings.app_mode == "replay"
            else self.settings.external_feeds_mode
        )
        now = time.monotonic()
        with self._telemetry_lock:
            cached = self._telemetry_cache
            cached_at = self._telemetry_cached_at
            if cached is not None and (
                feed_mode == "snapshot"
                or (
                    cached_at is not None
                    and (now - cached_at) < self._telemetry_ttl_seconds
                )
            ):
                return cached

        # Fetch external telemetry outside the lock with bounded timeouts so live
        # callers never stall other requests or wait minutes before snapshot fallback.
        osrm_snap = OsrmRouteClient(
            snapshot_dir=self.snapshot_dir,
            timeout_seconds=LIVE_TELEMETRY_FETCH_TIMEOUT_SECONDS,
            max_attempts=1,
            persist_snapshots=False,
        ).fetch(mode=feed_mode)
        meteo_snap = OpenMeteoClient(
            snapshot_dir=self.snapshot_dir,
            timeout_seconds=LIVE_TELEMETRY_FETCH_TIMEOUT_SECONDS,
            max_attempts=1,
            persist_snapshots=False,
        ).fetch(mode=feed_mode)
        dgt_snap = DgtTrafficClient(
            snapshot_dir=self.snapshot_dir,
            timeout_seconds=LIVE_TELEMETRY_FETCH_TIMEOUT_SECONDS,
            max_attempts=1,
            persist_snapshots=False,
        ).fetch(mode=feed_mode)

        osrm_routes = tuple(
            OsrmRouteView(
                route_id=route.route_id,
                source_node_id=route.source_node_id,
                target_node_id=route.target_node_id,
                corridor=route.corridor,
                distance_km=route.distance_km,
                duration_hours=route.duration_hours,
                coordinates=tuple(
                    (float(coord[0]), float(coord[1]))
                    for coord in route.geometry.coordinates
                ),
            )
            for route in osrm_snap.records
            if len(route.geometry.coordinates) >= 2
        )

        sea_lane_collection = load_sea_lanes(snapshot_dir=self.snapshot_dir)
        sea_lane_manifest = load_manifest(self.snapshot_dir).snapshots.get(
            "sea_lanes.geojson"
        )
        sea_lanes = tuple(
            SeaLaneView(
                edge_id=feature.properties.edge_id,
                source_node_id=feature.properties.source_node_id,
                target_node_id=feature.properties.target_node_id,
                corridor=feature.properties.corridor,
                basin=feature.properties.basin,
                version=feature.properties.version,
                coordinates=feature.geometry.coordinates,
            )
            for feature in sea_lane_collection.features
        )

        marine_weather = tuple(
            NodeWeatherView(
                node_id=obs.node_id,
                wave_height_m=obs.wave_height_m,
                wind_gusts_kmh=obs.wind_gusts_kmh,
                wind_speed_kmh=obs.wind_speed_kmh,
                temperature_c=obs.temperature_c,
                precipitation_mm=obs.precipitation_mm,
                storm_alert=bool(
                    (
                        obs.wave_height_m is not None
                        and obs.wave_height_m >= DEFAULT_WAVE_THRESHOLD_M
                    )
                    or (
                        obs.wind_gusts_kmh is not None
                        and obs.wind_gusts_kmh >= DEFAULT_WIND_GUST_THRESHOLD_KMH
                    )
                ),
            )
            for obs in meteo_snap.records
        )

        alert_rank = {
            "NEGRO": 0,
            "ROJO": 1,
            "NARANJA": 2,
            "AMARILLO": 3,
            "BLANCO": 4,
        }
        sorted_dgt = sorted(
            dgt_snap.incidents,
            key=lambda item: (
                0 if item.force_majeure_eligible else 1,
                0 if item.is_full_closure else (1 if item.is_closure else 2),
                alert_rank.get(item.alert_level, 5),
                item.distance_to_corridor_km,
                item.incident_id,
            ),
        )
        dgt_pins = tuple(
            DgtIncidentPinView(
                incident_id=item.incident_id,
                road_name=item.road_name,
                corridor_id=item.corridor_id,
                latitude=item.latitude,
                longitude=item.longitude,
                province=item.province,
                municipality=item.municipality,
                cause_type=item.cause_type,
                alert_level=item.alert_level,
                is_closure=item.is_closure,
                is_full_closure=item.is_full_closure,
                force_majeure_eligible=item.force_majeure_eligible,
                telemetry_sha256=item.telemetry_sha256,
            )
            for item in sorted_dgt[:max_dgt_pins]
        )

        by_node_sku: dict[str, dict[str, float]] = {}
        for row in self.dataset.erp_baseline.inventory:
            node_bucket = by_node_sku.setdefault(row.node_id, {})
            node_bucket[row.sku_id] = round(
                node_bucket.get(row.sku_id, 0.0) + float(row.quantity_t),
                2,
            )

        storage_specs: list[tuple[str, float]] = [
            *((term.node_id, 500.0) for term in NETWORK.terminals),
            *((hub.node_id, 360.0) for hub in NETWORK.hubs),
        ]
        node_inventories = tuple(
            NodeInventoryBaselineView(
                node_id=node_id,
                total_tonnes=round(
                    sum(by_node_sku.get(node_id, {}).values(), 0.0),
                    2,
                ),
                capacity_tonnes=capacity_t,
                by_sku_tonnes=dict(sorted(by_node_sku.get(node_id, {}).items())),
            )
            for node_id, capacity_t in storage_specs
        )

        effective_mode: Literal["live", "snapshot"] = (
            "live"
            if osrm_snap.mode == "live"
            and meteo_snap.mode == "live"
            and dgt_snap.mode == "live"
            else "snapshot"
        )
        telemetry = NetworkTelemetryResponse(
            osrm_routes=osrm_routes,
            sea_lanes=sea_lanes,
            marine_weather=marine_weather,
            dgt_incidents=dgt_pins,
            dgt_total_count=len(dgt_snap.incidents),
            dgt_force_majeure_count=sum(
                1 for item in dgt_snap.incidents if item.force_majeure_eligible
            ),
            node_inventories=node_inventories,
            thresholds=GeospatialThresholds(
                wave_storm_m=DEFAULT_WAVE_THRESHOLD_M,
                wave_swell_warn_m=round(DEFAULT_WAVE_THRESHOLD_M * 0.72, 2),
                wind_gust_storm_kmh=DEFAULT_WIND_GUST_THRESHOLD_KMH,
            ),
            provenance=GeospatialTelemetryProvenance(
                mode=effective_mode,
                osrm_sha256=osrm_snap.snapshot_sha256,
                open_meteo_sha256=meteo_snap.snapshot_sha256,
                dgt_sha256=dgt_snap.snapshot_sha256,
                sea_lanes_sha256=(
                    sea_lane_manifest.sha256
                    if sea_lane_manifest is not None
                    else "0" * 64
                ),
            ),
        )
        with self._telemetry_lock:
            self._telemetry_cache = telemetry
            self._telemetry_cached_at = time.monotonic()
        return telemetry

    # --- Lakehouse -----------------------------------------------------------
    def delta_diff(self) -> LakehouseDeltaDiffResponse:
        """Compute Delta ``v0..v2`` diffs plus quarantine counterfactual impact."""
        bronze_dir = self.settings.delta_bronze_dir
        if not bronze_dir.is_dir():
            raise FileNotFoundError(
                f"Delta Bronze directory not found: {bronze_dir}; run make pipeline"
            )
        delta = build_delta_health_report(bronze_dir)
        quarantine = build_quarantine_impact_report(
            self.warehouse_path,
            dataset=self.dataset,
            bronze_dir=bronze_dir,
        )
        versions = sorted(
            {version for table in delta.tables for version in table.versions}
        )
        return LakehouseDeltaDiffResponse(
            bronze_dir=delta.bronze_dir,
            versions=tuple(versions),
            latest_version=delta.latest_version,
            tables=delta.tables,
            transitions=delta.transitions,
            quarantine=quarantine,
            healthy=delta.healthy and quarantine.healthy,
        )

    def lakehouse_health(self) -> LakehouseHealthReport:
        """Compute the full Medallion health report (Delta, feeds, quarantine)."""
        return build_lakehouse_health_report(
            self.settings,
            dataset=self.dataset,
            snapshot_dir=self.snapshot_dir,
            warehouse_path=self.warehouse_path,
        )

    # --- Contracts PDF + bbox ------------------------------------------------
    def _load_manifest(self) -> ContractManifest | None:
        manifest_path = self.pdf_dir / MANIFEST_FILENAME
        if not manifest_path.is_file():
            return None
        return ContractManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )

    def resolve_pdf(self, pdf_id: str) -> tuple[Path, ContractManifestEntry | None]:
        """Resolve ``pdf_id`` safely to a PDF under ``self.pdf_dir``."""
        if not _PDF_ID_RE.fullmatch(pdf_id) or ".." in pdf_id:
            raise ValueError(f"Invalid pdf_id: {pdf_id!r}")
        manifest = self._load_manifest()
        entry: ContractManifestEntry | None = None
        if manifest is not None:
            try:
                entry = manifest.pdf(pdf_id)
            except KeyError:
                entry = None
        filename = entry.filename if entry is not None else f"{pdf_id}.pdf"
        candidate = _safe_child(self.pdf_dir, filename)
        if candidate is None:
            raise ValueError(f"Unsafe contract filename for {pdf_id!r}")
        if not candidate.is_file():
            raise FileNotFoundError(f"Contract PDF not found: {pdf_id}")
        return candidate, entry

    def contract_page(
        self,
        pdf_id: str,
        page_number: int,
        *,
        dpi: int = DEFAULT_DPI,
    ) -> tuple[ContractPageMetadata, RenderedPage]:
        """Render one PDF page and return typed metadata + cached PNG path."""
        pdf_path, entry = self.resolve_pdf(pdf_id)
        rendered = render_page(
            pdf_path,
            page_number,
            cache_dir=self.cache_dir,
            dpi=dpi,
        )
        clauses: list[ContractClauseBox] = []
        if entry is not None:
            for clause in entry.clauses:
                if clause.page_number != page_number:
                    continue
                quotes = clause.verbatim_quote or clause.content
                clauses.append(
                    ContractClauseBox(
                        clause_id=clause.clause_id,
                        section_title=clause.section_title,
                        bbox_json=clause.bbox_json,
                        pixel_bbox=normalized_bbox_to_pixels(
                            clause.bbox_json,
                            rendered.width_px,
                            rendered.height_px,
                        ),
                        verbatim_quote=normalize_ws(quotes),
                    )
                )
        metadata = ContractPageMetadata(
            pdf_id=pdf_id,
            filename=pdf_path.name,
            doc_type=entry.doc_type if entry is not None else None,
            entity_id=entry.entity_id if entry is not None else None,
            page_number=page_number,
            page_count=entry.page_count if entry is not None else None,
            dpi=rendered.dpi,
            width_pt=rendered.width_pt,
            height_pt=rendered.height_pt,
            width_px=rendered.width_px,
            height_px=rendered.height_px,
            pdf_sha256=rendered.pdf_sha256,
            image_url=f"/contracts/{pdf_id}/page/{page_number}",
            metadata_url=f"/contracts/{pdf_id}/page/{page_number}/metadata",
            clauses=tuple(clauses),
        )
        return metadata, rendered

    # --- Ablation & chaos workbench -----------------------------------------
    def ablation(self, split: Literal["dev", "golden"]) -> AblationResponse:
        """Read the persisted System 1 vs System 2 ablation artifact."""
        ablation_path = self.eval_output_dir / f"ablation_{split}.json"
        eval_path = self.eval_output_dir / f"eval_{split}.json"
        if not ablation_path.is_file():
            return AblationResponse(
                split=split,
                available=False,
                source_path=str(ablation_path),
            )
        raw: Any = json.loads(ablation_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"Ablation artifact must be a JSON list: {ablation_path}")
        rows = tuple(AblationRow.model_validate(item) for item in raw)
        metrics: tuple[MetricResult, ...] = ()
        all_passed: bool | None = None
        if eval_path.is_file():
            report = EvalReport.model_validate_json(
                eval_path.read_text(encoding="utf-8")
            )
            metrics = report.metrics
            all_passed = report.all_passed
        generated_at = datetime.fromtimestamp(ablation_path.stat().st_mtime, tz=UTC)
        return AblationResponse(
            split=split,
            available=True,
            source_path=str(ablation_path),
            generated_at=generated_at,
            rows=rows,
            metrics=metrics,
            all_passed=all_passed,
        )

    def chaos_report(self) -> ChaosReport:
        """Read the persisted 6-scenario Chaos Harness JSON report."""
        if not self.chaos_report_path.is_file():
            raise FileNotFoundError(
                f"Chaos report not found at {self.chaos_report_path}; run uv run chaos"
            )
        return ChaosReport.model_validate_json(
            self.chaos_report_path.read_text(encoding="utf-8")
        )

    # --- Contracts RAG corpus readiness -------------------------------------
    def ensure_contracts(self) -> None:
        """Build the contract corpus when absent and index missing chunks."""
        with self._contracts_lock:
            manifest_path = self.pdf_dir / MANIFEST_FILENAME
            if not manifest_path.is_file():
                from control_tower.evals.runner import contract_specs_from_ground_truth

                specs = contract_specs_from_ground_truth(
                    self.dataset.ground_truth.contract_documents
                )
                build_contract_corpus(self.pdf_dir, specs)
            manifest = ContractManifest.model_validate_json(
                manifest_path.read_text(encoding="utf-8")
            )
            expected_pdf_ids = {entry.pdf_id for entry in manifest.pdfs}
            with connect(self.database_url) as conn:
                apply_migrations(conn)
                rows = conn.execute(
                    "SELECT DISTINCT pdf_id FROM rag.contract_chunks"
                ).fetchall()
                conn.commit()
            present_pdf_ids = {str(row[0]) for row in rows}
            if not expected_pdf_ids <= present_pdf_ids:
                ingest_directory(self.pdf_dir, database_url=self.database_url)

    # --- Graph state & dependencies -----------------------------------------
    def initial_state(
        self,
        incident: IncidentSpec,
        *,
        thread_id: str,
        branch_id: str = "v1",
        reference_time: datetime | None = None,
    ) -> ControlTowerState:
        """Build the deterministic initial state for a baseline incident run."""
        from control_tower.evals.runner import (
            build_force_majeure_evaluations,
            build_incident_problem,
        )

        problem = build_incident_problem(self.dataset, incident)
        fm_evals = build_force_majeure_evaluations(self.dataset, incident)
        resolved_time = reference_time or BASE_TIME
        if resolved_time.tzinfo is None:
            resolved_time = resolved_time.replace(tzinfo=UTC)
        else:
            resolved_time = resolved_time.astimezone(UTC)
        return {
            "incident": incident.model_dump(mode="json"),
            "incident_id": incident.incident_id,
            "thread_id": thread_id,
            "branch_id": branch_id,
            "reference_time": resolved_time.isoformat(),
            "pdf_dir": str(self.pdf_dir.resolve()),
            "base_solver_problem": problem.model_dump(mode="json"),
            "force_majeure_evaluations": [
                evaluation.model_dump(mode="json") for evaluation in fm_evals
            ],
        }

    def graph_dependencies(self) -> GraphDependencies:
        """Build request-scoped LangGraph dependencies (no shared handles)."""
        from control_tower.graph.builder import GraphDependencies
        from control_tower.graph.decision_engine import (
            DeterministicDecisionEngine,
            resolve_decision_engine,
        )
        from control_tower.graph.llm import LLMBudgetPolicy

        decision_engine = (
            DeterministicDecisionEngine()
            if self.settings.app_mode == "replay"
            else resolve_decision_engine(self.settings)
        )
        return GraphDependencies(
            warehouse_path=self.warehouse_path,
            llm=self.llm,
            legal_llm=self.llm if self.settings.app_mode == "live" else None,
            budget_policy=LLMBudgetPolicy.from_settings(self.settings),
            decision_engine=decision_engine,
            pdf_dir=self.pdf_dir,
            database_url=self.database_url,
            snapshot_dir=self.snapshot_dir,
            settings=self.settings,
            arbitrage_config=self.arbitrage_config,
            dry_run_request_builder=self.build_dry_run_request,
            node_audit_sink=self.record_node_audit,
        )

    def _select_primary_move(
        self,
        state: Mapping[str, Any],
    ) -> Mapping[str, Any] | None:
        unlock_actions = state.get("unlock_actions") or []
        available = state.get("available_unlocks") or state.get("unlock_moves") or []
        if isinstance(unlock_actions, Sequence) and not isinstance(
            unlock_actions, str | bytes
        ):
            for action in unlock_actions:
                if not isinstance(action, Mapping):
                    continue
                target_uid = action.get("unlock_id")
                target_cid = action.get("clause_id")
                for candidate in available:
                    if not isinstance(candidate, Mapping):
                        continue
                    if (target_uid and candidate.get("unlock_id") == target_uid) or (
                        target_cid and candidate.get("clause_id") == target_cid
                    ):
                        return candidate
        moves = state.get("unlock_moves") or []
        if isinstance(moves, Sequence) and not isinstance(moves, str | bytes):
            for item in moves:
                if isinstance(item, Mapping):
                    return item
        return None

    def _legal_citation(
        self,
        state: Mapping[str, Any],
        primary_move: Mapping[str, Any] | None,
    ) -> LegalCitation | None:
        if primary_move is not None:
            bbox_raw = primary_move.get("bbox_json") or ()
            bbox = tuple(float(value) for value in bbox_raw)
            if len(bbox) == 4 and primary_move.get("verbatim_quote"):
                return LegalCitation(
                    pdf_id=str(primary_move["pdf_id"]),
                    doc_type=cast(Any, primary_move["doc_type"]),
                    entity_id=str(primary_move["entity_id"]),
                    clause_id=str(primary_move["clause_id"]),
                    page_number=int(primary_move["page_number"]),
                    bbox_json=(bbox[0], bbox[1], bbox[2], bbox[3]),
                    verbatim_quote=str(primary_move["verbatim_quote"]),
                )
        contracts = state.get("contracts_rag") or {}
        clauses = contracts.get("clauses") if isinstance(contracts, Mapping) else ()
        if isinstance(clauses, Sequence) and not isinstance(clauses, str | bytes):
            for clause in clauses:
                if not isinstance(clause, Mapping):
                    continue
                raw_bbox = clause.get("bbox_json") or clause.get("bbox")
                quote = clause.get("verbatim_quote")
                if not raw_bbox or not quote:
                    continue
                coords = tuple(float(value) for value in raw_bbox)
                if len(coords) != 4:
                    continue
                return LegalCitation(
                    pdf_id=str(clause["pdf_id"]),
                    doc_type=cast(Any, clause["doc_type"]),
                    entity_id=str(clause["entity_id"]),
                    clause_id=str(clause["clause_id"]),
                    page_number=int(clause["page_number"]),
                    bbox_json=(coords[0], coords[1], coords[2], coords[3]),
                    verbatim_quote=str(quote),
                )
        return None

    def _plan_mutations(
        self,
        state: Mapping[str, Any],
        *,
        connection: psycopg.Connection[Any] | None = None,
    ) -> tuple[ErpMutation, ...]:
        frontier = state.get("pareto_frontier") or {}
        status = str(frontier.get("status") or "").upper()
        if status not in {"OPTIMAL", "FEASIBLE"}:
            return ()
        sql_impact = state.get("sql_impact") or {}
        raw_affected = sql_impact.get("affected_order_ids") or ()
        affected = (
            [str(item) for item in raw_affected if isinstance(item, str) and item]
            if isinstance(raw_affected, Sequence)
            and not isinstance(raw_affected, str | bytes)
            else []
        )
        rows: list[Any]
        if connection is not None:
            conn = connection
            if affected:
                rows = conn.execute(
                    "SELECT shipment_id FROM erp.shipments "
                    "WHERE order_id = ANY(%s::text[]) "
                    "ORDER BY shipment_id LIMIT 2",
                    (affected,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT shipment_id FROM erp.shipments ORDER BY shipment_id LIMIT 2"
                ).fetchall()
        else:
            with connect(self.database_url) as owned_conn:
                if affected:
                    rows = owned_conn.execute(
                        "SELECT shipment_id FROM erp.shipments "
                        "WHERE order_id = ANY(%s::text[]) "
                        "ORDER BY shipment_id LIMIT 2",
                        (affected,),
                    ).fetchall()
                else:
                    rows = owned_conn.execute(
                        "SELECT shipment_id FROM erp.shipments "
                        "ORDER BY shipment_id LIMIT 2"
                    ).fetchall()
        mutations = tuple(
            ErpMutation(
                table="erp.shipments",
                operation="UPDATE",
                key={"shipment_id": str(row[0])},
                values={"status": "REROUTED"},
            )
            for row in rows
        )
        return mutations

    def build_dry_run_request(
        self,
        state: ControlTowerState,
        *,
        connection: psycopg.Connection[Any] | None = None,
    ) -> DryRunRequest | None:
        """Construct the dual dry-run request (SQL diff + legal packet)."""
        state_map: Mapping[str, Any] = state
        primary_move = self._select_primary_move(state_map)
        citation = self._legal_citation(state_map, primary_move)
        if citation is None:
            return None
        incident_id = str(state_map.get("incident_id") or "")
        thread_id = str(state_map.get("thread_id") or f"thread-{incident_id}")
        branch_id = str(state_map.get("branch_id") or "v1")
        selected_plan = state_map.get("selected_plan") or state_map.get("plan")
        plan_id = "INFEASIBLE"
        if isinstance(selected_plan, Mapping):
            raw_plan_id = selected_plan.get("plan_id")
            if raw_plan_id:
                plan_id = str(raw_plan_id)
        notice_type: Literal["INVOKE_FORCE_MAJEURE", "APPLY_WAIVER"] = (
            "INVOKE_FORCE_MAJEURE"
            if primary_move is not None
            and primary_move.get("move_type") == "INVOKE_FORCE_MAJEURE"
            else "APPLY_WAIVER"
        )
        raw_proofs = state_map.get("telemetry_proofs") or ()
        proofs = tuple(TelemetryProof.model_validate(item) for item in raw_proofs)
        legal_notice = LegalNoticeRequest(
            notice_type=notice_type,
            entity_id=citation.entity_id,
            counterparty=str(state_map.get("legal_counterparty") or citation.entity_id),
            subject=f"{incident_id} {branch_id} {notice_type}",
            citations=(citation,),
            telemetry_proofs=proofs,
            unlock_id=(
                str(primary_move["unlock_id"])
                if primary_move is not None and primary_move.get("unlock_id")
                else None
            ),
            fee_eur=(
                float(primary_move.get("fee_eur", 0.0))
                if primary_move is not None
                else 0.0
            ),
            gross_savings_eur=(
                float(primary_move["gross_savings_eur"])
                if primary_move is not None
                and primary_move.get("gross_savings_eur") is not None
                else None
            ),
            net_roi_eur=(
                float(primary_move["net_roi_eur"])
                if primary_move is not None
                and primary_move.get("net_roi_eur") is not None
                else None
            ),
        )
        return DryRunRequest(
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=branch_id,
            plan_id=plan_id,
            selected_plan=plan_id,
            effective_at=_parse_effective_at(state_map),
            mutations=self._plan_mutations(state_map, connection=connection),
            legal_notice=legal_notice,
        )

    # --- What-If NL DSL + Why-this-plan explainability (D22, D25) --------
    def _base_problem(self, incident: IncidentSpec) -> SolverProblem:
        from control_tower.evals.runner import build_incident_problem

        return build_incident_problem(self.dataset, incident)

    def _resolve_state(
        self,
        incident_id: str,
        thread_id: str | None,
        branch_id: str | None,
        *,
        state: Mapping[str, Any] | None = None,
        branches: Sequence[Any] = (),
    ) -> tuple[dict[str, Any] | None, tuple[Any, ...], str | None]:
        if state is not None:
            state_map = dict(state)
            resolved_branch = branch_id
            if resolved_branch is None:
                raw_branch = state_map.get("branch_id")
                resolved_branch = str(raw_branch) if raw_branch else None
            return state_map, tuple(branches), resolved_branch
        if thread_id is not None and self.replay.session_exists(thread_id):
            view = self.replay.inspect_thread_state(
                thread_id,
                branch_id=branch_id,
                expected_incident_id=incident_id,
            )
            return dict(view.state), tuple(view.branches), view.branch_id
        return None, tuple(branches), branch_id

    def what_if(
        self,
        incident_id: str,
        request: WhatIfRequest,
        *,
        state: Mapping[str, Any] | None = None,
    ) -> WhatIfResponse:
        """Parse multi-restriction NL/DSL and solve the effective MILP problem."""
        incident = self.get_incident(incident_id)
        problem = self._base_problem(incident)
        resolved_branch = request.branch_id
        state_map: Mapping[str, Any] | None = state
        if (
            state_map is None
            and request.thread_id is not None
            and (self.replay.session_exists(request.thread_id))
        ):
            view = self.replay.inspect_thread_state(
                request.thread_id,
                branch_id=request.branch_id,
                expected_incident_id=incident_id,
            )
            state_map = view.state
            resolved_branch = view.branch_id
        if isinstance(state_map, Mapping):
            raw_branch = state_map.get("branch_id")
            if resolved_branch is None and raw_branch:
                resolved_branch = str(raw_branch)
            raw_problem = state_map.get("base_solver_problem") or state_map.get(
                "solver_problem"
            )
            if isinstance(raw_problem, Mapping):
                problem = SolverProblem.model_validate(raw_problem)
        nl_items = [
            item.strip()
            for item in (
                request.nl_command,
                request.nl_text,
                *request.pending_nl_constraints,
            )
            if item and item.strip()
        ]
        nl_dsl = (
            parse_what_if_nl(
                nl_items,
                network_context=network_context_for_problem(problem),
                incident_id=incident_id,
            )
            if nl_items
            else None
        )
        structured = tuple(
            WhatIfConstraint(
                kind=item.kind,
                target_id=item.target_id,
                nl_text=item.nl_text,
            )
            for item in request.constraints
        )
        dsl = merge_what_if_dsl(
            nl_dsl=nl_dsl,
            structured_constraints=structured,
            raw_text="; ".join(nl_items) if nl_items else None,
        )
        validate_what_if_dsl(dsl, problem)
        effective = dsl.apply_to_problem(problem)
        frontier, sensitivity, selected = self.replay.solve_problem(effective)
        feasible = frontier.status in {"OPTIMAL", "FEASIBLE"}
        iis = sensitivity.iis if not feasible and sensitivity is not None else None
        return WhatIfResponse(
            incident_id=incident_id,
            thread_id=request.thread_id,
            branch_id=resolved_branch,
            dsl=dsl,
            operator_constraints=effective.operator_constraints,
            warnings=dsl.warnings,
            requires_review=dsl.requires_review,
            status=frontier.status,
            feasible=feasible,
            selected_plan=selected,
            pareto_frontier=frontier,
            sensitivity_report=sensitivity,
            iis=iis,
            cost_eur=0.0,
            deterministic=True,
        )

    def why_this_plan(
        self,
        incident_id: str,
        *,
        thread_id: str | None = None,
        branch_id: str | None = None,
        state: Mapping[str, Any] | None = None,
        branches: Sequence[Any] = (),
    ) -> WhyThisPlanReport:
        """Return discarded alternatives and marginal constraint costs."""
        incident = self.get_incident(incident_id)
        state_map, _records, resolved_branch = self._resolve_state(
            incident_id,
            thread_id,
            branch_id,
            state=state,
            branches=branches,
        )
        problem: SolverProblem | None = None
        frontier: ParetoFrontierResult | None = None
        selected: SolutionPlan | None = None
        sensitivity: SensitivityReport | None = None
        if isinstance(state_map, Mapping):
            raw_problem = state_map.get("solver_problem") or state_map.get(
                "base_solver_problem"
            )
            if isinstance(raw_problem, Mapping):
                problem = SolverProblem.model_validate(raw_problem)
            raw_frontier = state_map.get("pareto_frontier")
            if isinstance(raw_frontier, Mapping):
                frontier = ParetoFrontierResult.model_validate(raw_frontier)
            raw_selected = state_map.get("selected_plan") or state_map.get("plan")
            if isinstance(raw_selected, Mapping):
                selected = SolutionPlan.model_validate(raw_selected)
            raw_sensitivity = state_map.get("sensitivity_report")
            if isinstance(raw_sensitivity, Mapping):
                sensitivity = SensitivityReport.model_validate(raw_sensitivity)
        if problem is None:
            problem = self._base_problem(incident)
        if frontier is None:
            frontier, sensitivity, selected = self.replay.solve_problem(problem)
        elif selected is None and frontier.plans:
            for anchor in ("PROTECT_VIP", "MIN_COST", "MIN_DELAY", "MIN_CARBON"):
                match = next(
                    (plan for plan in frontier.plans if plan.anchor == anchor),
                    None,
                )
                if match is not None:
                    selected = match
                    break
            if selected is None:
                selected = frontier.plans[0]
        return build_why_this_plan(
            problem,
            frontier,
            selected,
            sensitivity=sensitivity,
            branch_id=resolved_branch,
        )

    # --- Deterministic signed Post-mortem PDF (D23, D25) ------------------
    def _ledger_entries(
        self,
        incident_id: str,
        thread_id: str,
        branch_id: str | None,
    ) -> tuple[PostMortemLedgerEntry, ...]:
        columns = (
            "idempotency_key, incident_id, thread_id, branch_id, selected_plan, "
            "diff_sha256, legal_notice_sha256, rows_affected, executed_by, "
            "executed_at"
        )
        with connect(self.database_url) as conn:
            if branch_id is not None:
                rows = conn.execute(
                    f"SELECT {columns} FROM erp.execution_ledger "  # noqa: S608
                    "WHERE incident_id = %s AND thread_id = %s AND branch_id = %s "
                    "ORDER BY executed_at, idempotency_key",
                    (incident_id, thread_id, branch_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT {columns} FROM erp.execution_ledger "  # noqa: S608
                    "WHERE incident_id = %s AND thread_id = %s "
                    "ORDER BY executed_at, idempotency_key",
                    (incident_id, thread_id),
                ).fetchall()
        entries = tuple(
            PostMortemLedgerEntry(
                idempotency_key=str(row[0]),
                incident_id=str(row[1]),
                thread_id=str(row[2]),
                branch_id=str(row[3]),
                selected_plan=str(row[4]),
                diff_sha256=str(row[5]),
                legal_notice_sha256=str(row[6]),
                rows_affected=int(row[7]),
                executed_by=str(row[8]),
                executed_at=row[9],
            )
            for row in rows
        )
        if not entries:
            raise LookupError(
                f"No execution ledger receipt for incident={incident_id!r}, "
                f"thread={thread_id!r}, branch={branch_id!r}"
            )
        return entries

    @staticmethod
    def _collect_postmortem_citations(
        state_map: Mapping[str, Any] | None,
    ) -> tuple[PostMortemCitation, ...]:
        if not isinstance(state_map, Mapping):
            return ()
        raw_candidates: list[Mapping[str, Any]] = []
        legal = state_map.get("legal_notice_packet")
        if isinstance(legal, Mapping):
            legal_citations = legal.get("citations")
            if isinstance(legal_citations, Sequence) and not isinstance(
                legal_citations, str | bytes
            ):
                raw_candidates.extend(
                    item for item in legal_citations if isinstance(item, Mapping)
                )
        contracts = state_map.get("contracts_rag")
        if isinstance(contracts, Mapping):
            clauses = contracts.get("clauses")
            if isinstance(clauses, Sequence) and not isinstance(clauses, str | bytes):
                raw_candidates.extend(
                    item for item in clauses if isinstance(item, Mapping)
                )
        moves = state_map.get("unlock_moves")
        if isinstance(moves, Sequence) and not isinstance(moves, str | bytes):
            raw_candidates.extend(item for item in moves if isinstance(item, Mapping))
        citations: list[PostMortemCitation] = []
        seen: set[tuple[str, str, int, str]] = set()
        for item in raw_candidates:
            pdf_id = item.get("pdf_id")
            clause_id = item.get("clause_id")
            page_number = item.get("page_number")
            quote = item.get("verbatim_quote")
            if (
                not isinstance(pdf_id, str)
                or not isinstance(clause_id, str)
                or not isinstance(page_number, int)
                or not isinstance(quote, str)
                or not quote.strip()
            ):
                continue
            key = (pdf_id, clause_id, page_number, quote)
            if key in seen:
                continue
            seen.add(key)
            raw_bbox = item.get("bbox_json")
            bbox: tuple[float, float, float, float] | None = None
            if isinstance(raw_bbox, Sequence) and not isinstance(raw_bbox, str):
                values = tuple(float(value) for value in raw_bbox)
                if len(values) == 4:
                    bbox = (values[0], values[1], values[2], values[3])
            citations.append(
                PostMortemCitation(
                    pdf_id=pdf_id,
                    clause_id=clause_id,
                    page_number=page_number,
                    verbatim_quote=quote,
                    bbox_json=bbox,
                )
            )
        return tuple(citations)

    @staticmethod
    def _collect_postmortem_proofs(
        state_map: Mapping[str, Any] | None,
    ) -> tuple[PostMortemTelemetryProof, ...]:
        if not isinstance(state_map, Mapping):
            return ()
        raw_proofs = state_map.get("telemetry_proofs")
        if not isinstance(raw_proofs, Sequence) or isinstance(raw_proofs, str | bytes):
            return ()
        proofs: list[PostMortemTelemetryProof] = []
        seen: set[tuple[str, str]] = set()
        for item in raw_proofs:
            if not isinstance(item, Mapping):
                continue
            feed = item.get("feed")
            sha256 = item.get("sha256")
            if not isinstance(feed, str) or not isinstance(sha256, str):
                continue
            key = (feed, sha256)
            if key in seen:
                continue
            seen.add(key)
            proofs.append(PostMortemTelemetryProof(feed=feed, sha256=sha256))
        return tuple(proofs)

    @staticmethod
    def _branch_views(branches: Sequence[Any]) -> tuple[PostMortemBranch, ...]:
        def _field(item: Any, name: str, default: Any = None) -> Any:
            if isinstance(item, Mapping):
                return item.get(name, default)
            return getattr(item, name, default)

        views: list[PostMortemBranch] = []
        for item in branches:
            branch_id = _field(item, "branch_id")
            if not isinstance(branch_id, str) or not branch_id:
                continue
            views.append(
                PostMortemBranch(
                    branch_id=branch_id,
                    parent_branch_id=_field(item, "parent_branch_id"),
                    branch_kind=str(_field(item, "branch_kind", "") or ""),
                    status=_field(item, "status"),
                    total_cost_eur=_field(item, "total_cost_eur"),
                    total_delay_hours=_field(item, "total_delay_hours"),
                    total_co2_t=_field(item, "total_co2_t"),
                    sql_executions=int(_field(item, "sql_executions", 0) or 0),
                    rag_executions=int(_field(item, "rag_executions", 0) or 0),
                )
            )
        return tuple(views)

    def post_mortem_pdf(
        self,
        incident_id: str,
        thread_id: str,
        *,
        branch_id: str | None = None,
        state: Mapping[str, Any] | None = None,
        branches: Sequence[Any] = (),
    ) -> PostMortemPdfBundle:
        """Build a deterministic signed Post-mortem PDF from ledger hashes."""
        self.get_incident(incident_id)
        ledger_entries = self._ledger_entries(incident_id, thread_id, branch_id)
        resolved_branch = branch_id or ledger_entries[-1].branch_id
        try:
            state_map, branch_records, _ = self._resolve_state(
                incident_id,
                thread_id,
                resolved_branch,
                state=state,
                branches=branches,
            )
        except LookupError:
            state_map, branch_records = None, ()
        citations = self._collect_postmortem_citations(state_map)
        proofs = self._collect_postmortem_proofs(state_map)
        plan_metrics: dict[str, Any] = {}
        decision: dict[str, Any] = {}
        if isinstance(state_map, Mapping):
            selected_plan = state_map.get("selected_plan") or state_map.get("plan")
            if isinstance(selected_plan, Mapping):
                raw_metrics = selected_plan.get("metrics")
                if isinstance(raw_metrics, Mapping):
                    plan_metrics = dict(raw_metrics)
            raw_decision = state_map.get("hitl_decision")
            if isinstance(raw_decision, Mapping):
                decision = dict(raw_decision)
        content = PostMortemContent(
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=resolved_branch,
            selected_plan=ledger_entries[-1].selected_plan,
            ledger_entries=ledger_entries,
            branches=self._branch_views(branch_records),
            citations=citations,
            telemetry_proofs=proofs,
            plan_metrics=plan_metrics,
            decision=decision,
            deterministic=True,
            cost_eur=0.0,
        )
        return build_post_mortem_pdf(content)


__all__ = [
    "DEFAULT_CACHE_DIR",
    "DEFAULT_CHAOS_REPORT_PATH",
    "DEFAULT_EVAL_OUTPUT_DIR",
    "DEFAULT_PDF_DIR",
    "DEFAULT_REPLAY_DIR",
    "DEFAULT_SNAPSHOT_DIR",
    "PROJECT_ROOT",
    "ApiRuntime",
    "ApiRuntimeError",
]
