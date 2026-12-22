"""FastAPI routes for incidents, HITL, network, lakehouse, contracts, evals."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Annotated, Any, Literal

import psycopg
from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Query,
    Request,
)
from fastapi import Path as PathParam
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from control_tower.domain.events import (
    StochasticEvent,
    compute_events_sha256,
    generate_events,
)
from control_tower.domain.explainability import WhyThisPlanReport
from control_tower.domain.models import SolutionPlan, SolverProblem
from control_tower.domain.risk import (
    RiskScenarioMetrics,
    aggregate_risk_envelope,
    iter_risk_scenarios,
)
from control_tower.domain.solver import solve_single
from control_tower.evals.chaos_models import ChaosReport
from control_tower.lakehouse.delta_io import DeltaVersionError
from control_tower.lakehouse.event_ingest import (
    SimEventIngestReport,
    ingest_sim_events,
)
from control_tower.lakehouse.health import (
    FeedFreshnessReport,
    LakehouseHealthReport,
    MedallionFlowReport,
    QuarantineImpactReport,
    QuarantineRecordsReport,
    build_feed_freshness_report,
    build_medallion_flow_report,
    read_quarantine_records,
)
from control_tower.ops.addendum_watcher import (
    AddendumDecisionRequest,
    AddendumDecisionResult,
    AddendumProposal,
    AddendumProposalListResponse,
    AddendumScanRequest,
    AddendumScanResult,
    AddendumValidationError,
    AddendumWatcherError,
    ProposalNotFoundError,
    ProposalStateError,
)
from control_tower.ops.audit import (
    NodeAuditRecord,
    NodeAuditResponse,
    derive_records_from_sse,
)
from control_tower.ops.copilot import (
    CopilotAnswerResponse,
    CopilotAskRequest,
    CopilotRateLimitError,
)
from control_tower.ops.gc import (
    BranchGCRequest,
    BranchGCResponse,
    BranchGCResult,
    gc_thread_branches,
    replay_sessions_for_incident,
)
from control_tower.ops.memory import (
    CarrierReliabilityResponse,
    MemoryKind,
    MemorySearchRequest,
    MemorySearchResponse,
)
from control_tower.plugins.protocol import PluginError
from control_tower.rag.render_page import DEFAULT_DPI, PageRenderError
from control_tower.synthetic.generator import IncidentSpec
from control_tower.watchdog.service import (
    RecommendationNotFoundError,
    RecommendationStateError,
    WatchdogValidationError,
)

from .replay import (
    ReplayTraceError,
    stream_replay_incident_run,
    stream_replay_resume,
    stream_replay_time_travel,
)
from .runtime import ApiRuntime
from .schemas import (
    AblationResponse,
    BranchListResponse,
    ContractPageMetadata,
    HealthResponse,
    HitlPayloadResponse,
    HitlResumeRequest,
    IncidentListResponse,
    LakehouseDeltaDiffResponse,
    NetworkResponse,
    NetworkTelemetryResponse,
    RiskEnvelopeFrame,
    RiskEnvelopeRequest,
    RiskScenarioFrame,
    RunIncidentRequest,
    SimEventBatchSummary,
    SimEventsRequest,
    SplitFilter,
    StructuredUnlockAction,
    ThreadStateResponse,
    TimeTravelRequest,
    WatchdogApproveRequest,
    WatchdogDecisionResult,
    WatchdogQueueListResponse,
    WatchdogRecommendationDetailResponse,
    WatchdogRecommendationListResponse,
    WatchdogRejectRequest,
    WatchdogScanRequest,
    WatchdogScanResult,
    WhatIfRequest,
    WhatIfResponse,
)
from .security import require_admin_key

logger = logging.getLogger(__name__)

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

public_router = APIRouter(tags=["health"])
router = APIRouter(dependencies=[Depends(require_admin_key)])


def _runtime(request: Request) -> ApiRuntime:
    runtime = request.app.state.runtime
    if not isinstance(runtime, ApiRuntime):
        raise HTTPException(status_code=503, detail="API runtime not initialized")
    return runtime


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=404, detail=detail)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=409, detail=detail)


async def _release_after(
    stream: AsyncIterator[str],
    cleanup: Callable[[], None],
) -> AsyncIterator[str]:
    """Release in-memory thread/branch reservations when a stream ends."""
    try:
        async for chunk in stream:
            yield chunk
    finally:
        cleanup()


@public_router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    """Public liveness endpoint (never exposes secrets)."""
    settings = request.app.state.settings
    return HealthResponse(
        app_mode=settings.app_mode,
        external_feeds_mode=settings.external_feeds_mode,
        decision_engine=settings.decision_engine,
        effective_decision_engine=settings.effective_decision_engine,
        live_admin_key_required=settings.app_mode == "live",
    )


# --- Incidents & HITL -------------------------------------------------------
@router.get("/incidents", response_model=IncidentListResponse)
def list_incidents(
    request: Request,
    split: Annotated[SplitFilter, Query()] = "dev",
) -> IncidentListResponse:
    """List synthetic incidents filtered by deterministic split."""
    return _runtime(request).list_incidents(split)


@router.get("/incidents/{incident_id}", response_model=IncidentSpec)
def get_incident(request: Request, incident_id: str) -> IncidentSpec:
    """Return one synthetic incident payload."""
    try:
        return _runtime(request).get_incident(incident_id)
    except KeyError as exc:
        raise _not_found(str(exc)) from exc


@router.post("/incidents/{incident_id}/run")
async def run_incident(
    request: Request,
    incident_id: str,
    body: Annotated[RunIncidentRequest | None, Body()] = None,
) -> StreamingResponse:
    """Execute a fresh baseline ``v1`` run and stream normalized SSE events."""
    runtime = _runtime(request)
    payload = body if body is not None else RunIncidentRequest()
    try:
        incident = runtime.get_incident(incident_id)
    except KeyError as exc:
        raise _not_found(str(exc)) from exc
    thread_id = payload.thread_id or f"thread-{incident_id}"
    trace = (
        runtime.replay.get_trace(incident_id, incident.scenario_code)
        if runtime.settings.app_mode == "replay"
        else None
    )
    if trace is not None:
        if not runtime.try_reserve_thread(thread_id):
            raise _conflict(
                f"Thread {thread_id!r} is already being started; use time-travel "
                "or resume"
            )
        if runtime.replay.session_exists(thread_id):
            runtime.release_thread(thread_id)
            raise _conflict(
                f"Thread {thread_id!r} already exists; use time-travel or resume"
            )
        replay_stream = stream_replay_incident_run(
            runtime,
            trace,
            incident_id,
            thread_id,
            payload,
        )
        return StreamingResponse(
            _release_after(
                replay_stream,
                lambda: runtime.release_thread(thread_id),
            ),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    if not runtime.try_reserve_thread(thread_id):
        raise _conflict(
            f"Thread {thread_id!r} is already being started; use time-travel or resume"
        )
    from .streaming import stream_incident_run, thread_exists

    try:
        exists = await thread_exists(runtime, thread_id)
    except HTTPException:
        runtime.release_thread(thread_id)
        raise
    except Exception as exc:
        runtime.release_thread(thread_id)
        raise HTTPException(
            status_code=503, detail=f"Thread lookup failed: {exc}"
        ) from exc
    if exists:
        runtime.release_thread(thread_id)
        raise _conflict(
            f"Thread {thread_id!r} already exists; use time-travel or resume"
        )
    stream = stream_incident_run(runtime, incident_id, thread_id, payload)
    return StreamingResponse(
        _release_after(stream, lambda: runtime.release_thread(thread_id)),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.get(
    "/incidents/{incident_id}/hitl/{thread_id}",
    response_model=HitlPayloadResponse,
)
async def pending_hitl(
    request: Request,
    incident_id: str,
    thread_id: str,
    branch_id: Annotated[str | None, Query()] = None,
) -> HitlPayloadResponse:
    """Return the pending ``interrupt()`` payload for a paused thread."""
    runtime = _runtime(request)
    if runtime.replay.session_exists(thread_id):
        try:
            return runtime.replay.pending_hitl(
                incident_id,
                thread_id,
                branch_id=branch_id,
            )
        except LookupError as exc:
            raise _not_found(str(exc)) from exc
        except ValueError as exc:
            raise _conflict(str(exc)) from exc
    from .streaming import get_pending_hitl

    try:
        return await get_pending_hitl(
            runtime,
            incident_id,
            thread_id,
            branch_id=branch_id,
        )
    except LookupError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise _conflict(str(exc)) from exc


@router.post("/incidents/{incident_id}/hitl/{thread_id}/resume")
async def resume_hitl(
    request: Request,
    incident_id: str,
    thread_id: str,
    body: HitlResumeRequest,
) -> StreamingResponse:
    """Resume a paused HITL interrupt (approve/reject) over SSE."""
    runtime = _runtime(request)
    if runtime.replay.session_exists(thread_id):
        try:
            pending = runtime.replay.pending_hitl(
                incident_id,
                thread_id,
                branch_id=body.branch_id,
            )
        except LookupError as exc:
            raise _not_found(str(exc)) from exc
        except ValueError as exc:
            raise _conflict(str(exc)) from exc
        runtime.remember_decision_memory(
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=pending.branch_id,
            decision=body.decision,
            actor=body.actor,
            notes=body.notes,
            idempotency_key=body.idempotency_key_override
            or (pending.payload or {}).get("idempotency_key"),
            action={
                "selected_plan_id": body.selected_plan_id,
                "notes": body.notes,
            },
            summary=(
                f"{body.decision} HITL decision on {incident_id} "
                f"branch {pending.branch_id} by {body.actor}"
                + (f": {body.notes}" if body.notes else "")
            ),
        )
        replay_stream = stream_replay_resume(runtime, incident_id, thread_id, body)
        return StreamingResponse(
            replay_stream,
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    from .streaming import get_pending_hitl, stream_incident_resume

    try:
        pending = await get_pending_hitl(
            runtime,
            incident_id,
            thread_id,
            branch_id=body.branch_id,
        )
    except LookupError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise _conflict(str(exc)) from exc
    runtime.remember_decision_memory(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=pending.branch_id,
        decision=body.decision,
        actor=body.actor,
        notes=body.notes,
        idempotency_key=body.idempotency_key_override
        or (pending.payload or {}).get("idempotency_key"),
        action={"selected_plan_id": body.selected_plan_id, "notes": body.notes},
        summary=(
            f"{body.decision} HITL decision on {incident_id} "
            f"branch {pending.branch_id} by {body.actor}"
            + (f": {body.notes}" if body.notes else "")
        ),
    )
    stream = stream_incident_resume(runtime, incident_id, thread_id, body)
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/incidents/{incident_id}/time-travel")
async def time_travel(
    request: Request,
    incident_id: str,
    body: TimeTravelRequest,
) -> StreamingResponse:
    """Fork an immutable branch at ``evidence_join`` and stream the result."""
    runtime = _runtime(request)
    is_replay_session = runtime.replay.session_exists(body.thread_id)
    try:
        runtime.get_incident(incident_id)
        if is_replay_session:
            existing = set(
                runtime.replay.branch_ids(
                    body.thread_id,
                    expected_incident_id=incident_id,
                )
            )
        else:
            from .streaming import inspect_thread_state

            state = await inspect_thread_state(
                runtime,
                body.thread_id,
                expected_incident_id=incident_id,
            )
            existing = {record.branch_id for record in state.branches}
    except (KeyError, LookupError) as exc:
        raise _not_found(str(exc)) from exc
    if body.parent_branch_id not in existing:
        raise _conflict(
            f"Parent branch {body.parent_branch_id!r} not found for "
            f"thread {body.thread_id!r}"
        )
    try:
        branch_id = runtime.reserve_fork_branch(
            body.thread_id,
            existing,
            body.branch_id,
        )
    except FileExistsError as exc:
        raise _conflict(str(exc)) from exc
    if is_replay_session:
        stream = stream_replay_time_travel(
            runtime,
            incident_id,
            body.thread_id,
            branch_id,
            body,
        )
    else:
        from .streaming import stream_incident_time_travel

        stream = stream_incident_time_travel(
            runtime,
            incident_id,
            body.thread_id,
            branch_id,
            body,
        )
    return StreamingResponse(
        _release_after(
            stream,
            lambda: runtime.release_fork_branch(body.thread_id, branch_id),
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.get(
    "/incidents/{incident_id}/branches/{thread_id}",
    response_model=BranchListResponse,
)
async def branches(
    request: Request,
    incident_id: str,
    thread_id: str,
) -> BranchListResponse:
    """List immutable branch lineage records for a thread."""
    runtime = _runtime(request)
    if runtime.replay.session_exists(thread_id):
        try:
            state = runtime.replay.inspect_thread_state(
                thread_id,
                expected_incident_id=incident_id,
            )
        except LookupError as exc:
            raise _not_found(str(exc)) from exc
        return BranchListResponse(thread_id=thread_id, branches=state.branches)
    from .streaming import inspect_thread_state

    try:
        state = await inspect_thread_state(
            runtime,
            thread_id,
            expected_incident_id=incident_id,
        )
    except LookupError as exc:
        raise _not_found(str(exc)) from exc
    return BranchListResponse(thread_id=thread_id, branches=state.branches)


@router.get(
    "/incidents/{incident_id}/state/{thread_id}",
    response_model=ThreadStateResponse,
)
async def thread_state(
    request: Request,
    incident_id: str,
    thread_id: str,
    branch_id: Annotated[str | None, Query()] = None,
) -> ThreadStateResponse:
    """Return latest checkpoint state, pending interrupts and branch tree."""
    runtime = _runtime(request)
    if runtime.replay.session_exists(thread_id):
        try:
            return runtime.replay.inspect_thread_state(
                thread_id,
                branch_id=branch_id,
                expected_incident_id=incident_id,
            )
        except LookupError as exc:
            raise _not_found(str(exc)) from exc
    from .streaming import inspect_thread_state

    try:
        return await inspect_thread_state(
            runtime,
            thread_id,
            branch_id=branch_id,
            expected_incident_id=incident_id,
        )
    except LookupError as exc:
        raise _not_found(str(exc)) from exc


# --- What-If NL DSL, Why-this-plan & signed Post-mortem PDF ---------------
@router.post("/incidents/{incident_id}/what-if", response_model=WhatIfResponse)
async def what_if(
    request: Request,
    incident_id: str,
    body: WhatIfRequest,
) -> WhatIfResponse:
    """Parse multi-restriction NL/DSL and solve the OR-Tools problem/IIS."""
    runtime = _runtime(request)
    state: Mapping[str, Any] | None = None
    try:
        runtime.get_incident(incident_id)
        if body.thread_id is not None and not runtime.replay.session_exists(
            body.thread_id
        ):
            from .streaming import inspect_thread_state

            try:
                view = await inspect_thread_state(
                    runtime,
                    body.thread_id,
                    branch_id=body.branch_id,
                    expected_incident_id=incident_id,
                )
            except LookupError as exc:
                raise _not_found(str(exc)) from exc
            state = view.state
        return runtime.what_if(incident_id, body, state=state)
    except KeyError as exc:
        raise _not_found(str(exc)) from exc
    except LookupError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get(
    "/incidents/{incident_id}/why-this-plan",
    response_model=WhyThisPlanReport,
)
async def why_this_plan(
    request: Request,
    incident_id: str,
    thread_id: Annotated[str | None, Query()] = None,
    branch_id: Annotated[str | None, Query()] = None,
) -> WhyThisPlanReport:
    """Return discarded alternatives and marginal cost of active constraints."""
    runtime = _runtime(request)
    try:
        runtime.get_incident(incident_id)
        if thread_id is not None and runtime.replay.session_exists(thread_id):
            return runtime.why_this_plan(
                incident_id,
                thread_id=thread_id,
                branch_id=branch_id,
            )
        state: dict[str, Any] | None = None
        branches: tuple[Any, ...] = ()
        if thread_id is not None:
            from .streaming import inspect_thread_state

            try:
                view = await inspect_thread_state(
                    runtime,
                    thread_id,
                    branch_id=branch_id,
                    expected_incident_id=incident_id,
                )
            except LookupError as exc:
                raise _not_found(str(exc)) from exc
            state = view.state
            branches = view.branches
        return runtime.why_this_plan(
            incident_id,
            thread_id=thread_id,
            branch_id=branch_id,
            state=state,
            branches=branches,
        )
    except KeyError as exc:
        raise _not_found(str(exc)) from exc
    except LookupError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/incidents/{incident_id}/post-mortem/{thread_id}")
async def post_mortem_pdf(
    request: Request,
    incident_id: str,
    thread_id: str,
    branch_id: Annotated[str | None, Query()] = None,
) -> Response:
    """Export a deterministic ReportLab Post-mortem PDF signed from the ledger."""
    runtime = _runtime(request)
    state: dict[str, Any] | None = None
    branches: tuple[Any, ...] = ()
    try:
        runtime.get_incident(incident_id)
        if not runtime.replay.session_exists(thread_id):
            from .streaming import inspect_thread_state

            try:
                view = await inspect_thread_state(
                    runtime,
                    thread_id,
                    branch_id=branch_id,
                    expected_incident_id=incident_id,
                )
                state = view.state
                branches = view.branches
            except LookupError:
                state = None
        try:
            bundle = runtime.post_mortem_pdf(
                incident_id,
                thread_id,
                branch_id=branch_id,
                state=state,
                branches=branches,
            )
        except LookupError as exc:
            raise _not_found(str(exc)) from exc
        except psycopg.Error as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Execution ledger unavailable: {exc}",
            ) from exc
    except KeyError as exc:
        raise _not_found(str(exc)) from exc
    safe_thread = re.sub(r"[^A-Za-z0-9._-]", "_", thread_id)
    safe_incident = re.sub(r"[^A-Za-z0-9._-]", "_", incident_id)
    headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": (
            f'attachment; filename="post-mortem-{safe_incident}-{safe_thread}.pdf"'
        ),
        "X-Postmortem-SHA256": bundle.pdf_sha256,
        "X-Postmortem-Signature": bundle.signature,
        "X-Postmortem-Content-SHA256": bundle.content_sha256,
        "X-Postmortem-Ledger-Signature": bundle.ledger_signature,
        "X-Postmortem-Cost-EUR": "0.00",
    }
    return Response(
        content=bundle.pdf_bytes,
        media_type="application/pdf",
        headers=headers,
    )


# --- Network ----------------------------------------------------------------
@router.get("/network", response_model=NetworkResponse)
def network(request: Request) -> NetworkResponse:
    """Return synthetic Iberian terminals, hubs, customers, SKUs and edges."""
    return _runtime(request).network()


@router.get("/network/telemetry", response_model=NetworkTelemetryResponse)
def network_telemetry(request: Request) -> NetworkTelemetryResponse:
    """Return OSRM polylines, Open-Meteo marine, DGT pins and node stock."""
    return _runtime(request).network_telemetry()


# --- Lakehouse --------------------------------------------------------------
@router.get("/lakehouse/delta-diff", response_model=LakehouseDeltaDiffResponse)
def lakehouse_delta_diff(request: Request) -> LakehouseDeltaDiffResponse:
    """Return Delta ``_delta_log`` ``v0..v2`` diffs + quarantine counterfactual."""
    try:
        return _runtime(request).delta_diff()
    except FileNotFoundError as exc:
        raise _not_found(str(exc)) from exc


@router.get("/lakehouse/quarantine", response_model=QuarantineImpactReport)
def lakehouse_quarantine(request: Request) -> QuarantineImpactReport:
    """Return counterfactual quarantine impact for corrupt/malformed rows."""
    try:
        return _runtime(request).delta_diff().quarantine
    except FileNotFoundError as exc:
        raise _not_found(str(exc)) from exc


@router.get("/lakehouse/quarantine/records", response_model=QuarantineRecordsReport)
def lakehouse_quarantine_records(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    source_table: Annotated[str | None, Query()] = None,
    rejection_rule: Annotated[str | None, Query()] = None,
) -> QuarantineRecordsReport:
    """Return individual rows from ``silver.quarantine_records`` with counts."""
    runtime = _runtime(request)
    return read_quarantine_records(
        runtime.warehouse_path,
        limit=limit,
        source_table=source_table,
        rejection_rule=rejection_rule,
    )


@router.get("/lakehouse/medallion", response_model=MedallionFlowReport)
def lakehouse_medallion(request: Request) -> MedallionFlowReport:
    """Return real Medallion Bronze -> Silver -> Gold table and row counts."""
    runtime = _runtime(request)
    return build_medallion_flow_report(
        runtime.settings.delta_bronze_dir,
        runtime.warehouse_path,
    )


@router.get("/lakehouse/health", response_model=LakehouseHealthReport)
def lakehouse_health(request: Request) -> LakehouseHealthReport:
    """Return the full Medallion health report (Delta, feeds, quarantine)."""
    return _runtime(request).lakehouse_health()


@router.get("/lakehouse/feeds", response_model=FeedFreshnessReport)
def lakehouse_feeds(request: Request) -> FeedFreshnessReport:
    """Return the five Iberian feed provenance/freshness monitors."""
    runtime = _runtime(request)
    return build_feed_freshness_report(
        runtime.settings.delta_bronze_dir,
        snapshot_dir=runtime.snapshot_dir,
    )


# --- Contracts PDF + bbox ---------------------------------------------------
@router.get(
    "/contracts/{pdf_id}/page/{page_number}/metadata",
    response_model=ContractPageMetadata,
)
def contract_page_metadata(
    request: Request,
    pdf_id: str,
    page_number: Annotated[int, PathParam(ge=1)],
    dpi: Annotated[int, Query(ge=72, le=300)] = DEFAULT_DPI,
) -> ContractPageMetadata:
    """Return page geometry + normalized bbox citations without PNG bytes."""
    try:
        metadata, _rendered = _runtime(request).contract_page(
            pdf_id,
            page_number,
            dpi=dpi,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FileNotFoundError, PageRenderError) as exc:
        raise _not_found(str(exc)) from exc
    return metadata


@router.get("/contracts/{pdf_id}/page/{page_number}")
def contract_page_png(
    request: Request,
    pdf_id: str,
    page_number: Annotated[int, PathParam(ge=1)],
    dpi: Annotated[int, Query(ge=72, le=300)] = DEFAULT_DPI,
) -> Response:
    """Render ``pdf_id`` page ``page_number`` as PNG + bbox metadata headers."""
    try:
        metadata, rendered = _runtime(request).contract_page(
            pdf_id,
            page_number,
            dpi=dpi,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FileNotFoundError, PageRenderError) as exc:
        raise _not_found(str(exc)) from exc
    bbox_header = json.dumps(
        [
            {
                "clause_id": clause.clause_id,
                "bbox_json": list(clause.bbox_json),
                "pixel_bbox": list(clause.pixel_bbox),
            }
            for clause in metadata.clauses
        ],
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "Content-Disposition": f'inline; filename="{pdf_id}-p{page_number}.png"',
        "X-PDF-SHA256": metadata.pdf_sha256,
        "X-Contract-Page-Number": str(metadata.page_number),
        "X-Contract-Page-DPI": str(metadata.dpi),
        "X-Contract-Width-Px": str(metadata.width_px),
        "X-Contract-Height-Px": str(metadata.height_px),
        "X-Contract-Width-Pt": f"{metadata.width_pt:.3f}",
        "X-Contract-Height-Pt": f"{metadata.height_pt:.3f}",
        "X-Contract-BBoxes": bbox_header,
    }
    return Response(
        content=rendered.png_path.read_bytes(),
        media_type="image/png",
        headers=headers,
    )


# --- Stochastic event simulation -------------------------------------------
async def _sim_events_stream(
    events: Sequence[StochasticEvent],
    summary: SimEventBatchSummary,
) -> AsyncIterator[str]:
    """Serialize one deterministic event batch as typed SSE frames."""
    for event in events:
        yield (
            f"id: {event.stream_id}:{event.sequence}\n"
            f"event: sim_event\n"
            f"data: {event.model_dump_json()}\n\n"
        )
    yield (
        f"id: {summary.stream_id}:{summary.event_count + 1}\n"
        f"event: sim_completed\n"
        f"data: {summary.model_dump_json()}\n\n"
    )


@router.post("/sim/events")
def stream_sim_events(
    request: Request,
    body: Annotated[SimEventsRequest | None, Body()] = None,
) -> StreamingResponse:
    """Generate deterministic events, ingest to Delta Bronze and stream SSE.

    The stream emits one ``sim_event`` frame per :class:`StochasticEvent`
    followed by a terminal ``sim_completed`` summary frame. When ``persist``
    is true (default), the batch is appended to ``bronze.sim_events_raw``
    before streaming starts so clients can audit the exact emitted payloads.
    """
    runtime = _runtime(request)
    payload = body if body is not None else SimEventsRequest()
    events = generate_events(
        payload.seed,
        payload.scenario,
        payload.event_rate,
        horizon_hours=payload.horizon_hours,
    )
    report: SimEventIngestReport | None = None
    if payload.persist:
        try:
            report = ingest_sim_events(runtime.settings.delta_bronze_dir, events)
        except (OSError, ValueError, DeltaVersionError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Simulation event ingestion failed: {exc}",
            ) from exc
    summary = SimEventBatchSummary(
        stream_id=events[0].stream_id,
        seed=payload.seed,
        scenario=payload.scenario,
        event_rate=payload.event_rate,
        horizon_hours=payload.horizon_hours,
        event_count=len(events),
        event_types=tuple(event.event_type for event in events),
        events_sha256=compute_events_sha256(events),
        persisted=report is not None,
        bronze_table=report.table_name if report is not None else None,
        bronze_version=report.version_after if report is not None else None,
        rows_written=report.rows_written if report is not None else 0,
    )
    return StreamingResponse(
        _sim_events_stream(events, summary),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


# --- Asynchronous Monte Carlo risk envelope (velocity 2, D22) --------------
def _resolve_risk_problem(
    runtime: ApiRuntime,
    payload: RiskEnvelopeRequest,
) -> tuple[SolverProblem, SolutionPlan]:
    """Resolve the active branch problem/plan or fall back to a fresh baseline."""
    problem: SolverProblem | None = None
    baseline_plan: SolutionPlan | None = None
    if payload.branch_id is not None and payload.thread_id is None:
        raise ValueError("branch_id requires thread_id for branch risk")
    if payload.thread_id is not None:
        if not runtime.replay.session_exists(payload.thread_id):
            raise KeyError(f"Replay thread {payload.thread_id!r} not found")
        session = runtime.replay.get_session(payload.thread_id)
        if session.incident_id != payload.incident_id:
            raise ValueError(
                f"Thread {payload.thread_id!r} belongs to incident "
                f"{session.incident_id!r}, not {payload.incident_id!r}"
            )
        branch_id = payload.branch_id or (session.order[-1] if session.order else "v1")
        branch = session.branches.get(branch_id)
        if branch is None:
            raise KeyError(
                f"Branch {branch_id!r} not found for thread {payload.thread_id!r}"
            )
        state = branch.state
        for key in ("solver_problem", "base_solver_problem"):
            raw_problem = state.get(key)
            if not isinstance(raw_problem, Mapping):
                continue
            try:
                problem = SolverProblem.model_validate(raw_problem)
                break
            except ValueError as exc:
                logger.warning(
                    "Skipping invalid %s on replay branch %s: %s",
                    key,
                    branch_id,
                    exc,
                )
        for key in ("selected_plan", "baseline_plan", "plan"):
            raw_plan = state.get(key)
            if not isinstance(raw_plan, Mapping):
                continue
            try:
                baseline_plan = SolutionPlan.model_validate(raw_plan)
                break
            except ValueError as exc:
                logger.warning(
                    "Skipping invalid %s on replay branch %s: %s",
                    key,
                    branch_id,
                    exc,
                )
    if problem is None:
        incident = runtime.get_incident(payload.incident_id)
        from control_tower.evals.runner import build_incident_problem

        problem = build_incident_problem(runtime.dataset, incident)
    if baseline_plan is None:
        baseline_plan = solve_single(problem, anchor="MIN_COST")
    if baseline_plan is None:
        raise ValueError(
            f"Incident {payload.incident_id!r} has no feasible baseline plan "
            "for risk envelope evaluation"
        )
    return problem, baseline_plan


async def _risk_envelope_stream(
    problem: SolverProblem,
    baseline_plan: SolutionPlan,
    payload: RiskEnvelopeRequest,
) -> AsyncIterator[str]:
    """Stream per-scenario risk metrics then the aggregated P50/P90/VaR envelope."""
    stream_id = uuid.uuid4().hex
    started = time.perf_counter()
    seq = 0
    iterator = iter_risk_scenarios(
        problem,
        baseline_plan,
        seed=payload.seed,
        scenario=payload.scenario,
        event_rate=payload.event_rate,
        n_scenarios=payload.n_scenarios,
    )
    collected: list[RiskScenarioMetrics] = []
    while True:
        metrics = await asyncio.to_thread(next, iterator, None)
        if metrics is None:
            break
        collected.append(metrics)
        seq += 1
        frame = RiskScenarioFrame(
            stream_id=stream_id,
            seq=seq,
            metrics=metrics,
        )
        yield (
            f"id: {stream_id}:{seq}\n"
            f"event: risk_scenario\n"
            f"data: {frame.model_dump_json()}\n\n"
        )
    envelope = await asyncio.to_thread(
        aggregate_risk_envelope,
        problem,
        baseline_plan,
        collected,
        seed=payload.seed,
        scenario=payload.scenario,
        event_rate=payload.event_rate,
    )
    seq += 1
    completed_frame = RiskEnvelopeFrame(
        stream_id=stream_id,
        seq=seq,
        envelope=envelope,
        total_compute_ms=round((time.perf_counter() - started) * 1000.0, 3),
    )
    yield (
        f"id: {stream_id}:{seq}\n"
        f"event: risk_completed\n"
        f"data: {completed_frame.model_dump_json()}\n\n"
    )


@router.post("/risk/envelope")
@router.post("/sim/risk", include_in_schema=False)
async def stream_risk_envelope(
    request: Request,
    body: Annotated[RiskEnvelopeRequest | None, Body()] = None,
) -> StreamingResponse:
    """Stream an asynchronous Monte Carlo P50/P90/VaR envelope over SSE.

    Velocidad 2 runs purely over the deterministic Event Engine and never
    acquires the interactive solver lock, so the ``<300 ms`` Time-Travel fork
    SLA is preserved. Each sampled scenario emits a ``risk_scenario`` frame and
    the stream terminates with one ``risk_completed`` envelope frame.
    """
    runtime = _runtime(request)
    payload = body if body is not None else RiskEnvelopeRequest()
    try:
        problem, baseline_plan = await asyncio.to_thread(
            _resolve_risk_problem,
            runtime,
            payload,
        )
    except KeyError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise _conflict(str(exc)) from exc
    return StreamingResponse(
        _risk_envelope_stream(problem, baseline_plan, payload),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


# --- Proactive Watchdog & Recommendation Cards (D23) -----------------------
@router.post("/watchdog/scan", response_model=WatchdogScanResult)
def watchdog_scan(
    request: Request,
    body: Annotated[WatchdogScanRequest | None, Body()] = None,
) -> WatchdogScanResult:
    """Run one deterministic 5-feed + ``erp.*`` Watchdog scan."""
    runtime = _runtime(request)
    try:
        return runtime.watchdog.scan(now=body.now if body is not None else None)
    except (RuntimeError, psycopg.Error) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/watchdog/queue", response_model=WatchdogQueueListResponse)
def watchdog_queue(
    request: Request,
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> WatchdogQueueListResponse:
    """List persistent deduped/cooldown queue items newest-first."""
    runtime = _runtime(request)
    try:
        items = runtime.watchdog.list_queue(status=status, limit=limit)
    except WatchdogValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return WatchdogQueueListResponse(count=len(items), items=items)


@router.get(
    "/watchdog/recommendations",
    response_model=WatchdogRecommendationListResponse,
)
def watchdog_recommendations(
    request: Request,
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> WatchdogRecommendationListResponse:
    """List persisted Recommendation Card records newest-first."""
    runtime = _runtime(request)
    try:
        items = runtime.watchdog.list_recommendations(status=status, limit=limit)
    except WatchdogValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return WatchdogRecommendationListResponse(count=len(items), items=items)


@router.get(
    "/watchdog/recommendations/{recommendation_id}",
    response_model=WatchdogRecommendationDetailResponse,
)
def watchdog_recommendation(
    request: Request,
    recommendation_id: str,
) -> WatchdogRecommendationDetailResponse:
    """Return one Recommendation Card record and its decision trail."""
    runtime = _runtime(request)
    try:
        record = runtime.watchdog.get_recommendation(recommendation_id)
    except RecommendationNotFoundError as exc:
        raise _not_found(str(exc)) from exc
    return WatchdogRecommendationDetailResponse(recommendation=record)


@router.post("/watchdog/recommendations/{recommendation_id}/approve")
async def approve_watchdog_recommendation(
    request: Request,
    recommendation_id: str,
    body: WatchdogApproveRequest,
) -> StreamingResponse:
    """Approve a Recommendation Card and fork at ``evidence_join`` (0 SQL/RAG).

    The approval decision is committed only after the fork branch is
    materialized, and a per-recommendation advisory lock serializes concurrent
    approvals. Any failure before branch creation leaves the card pending.
    """
    runtime = _runtime(request)
    lock_conn = runtime.watchdog.acquire_approval_lock(recommendation_id)
    reserved_branch: str | None = None
    reserved_thread: str | None = None
    try:
        try:
            record = runtime.watchdog.get_recommendation(recommendation_id)
        except RecommendationNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        if record.status != "pending":
            raise _conflict(
                f"Recommendation {recommendation_id!r} is already {record.status}"
            )
        try:
            runtime.watchdog.assert_unlock_available(record)
        except RecommendationStateError as exc:
            raise _conflict(str(exc)) from exc
        card = record.card
        incident_id = card.incident_id
        thread_id = card.thread_id
        parent_branch_id = card.source_branch_id
        structured = StructuredUnlockAction(
            move_type=card.action.move_type,
            unlock_id=card.action.unlock_id,
            clause_id=card.action.clause_id,
        )
        # Recommendation cards always carry deterministic trace evidence, so
        # approval forks the replay evidence_join in both Replay and Live mode.
        trace = runtime.replay.get_trace(incident_id, card.scenario_code)
        if trace is None:
            raise HTTPException(
                status_code=503,
                detail=f"No replay trace for incident {incident_id!r}",
            )
        if not runtime.replay.session_exists(thread_id):
            baseline_request = RunIncidentRequest(
                thread_id=thread_id,
                branch_id=parent_branch_id,
            )
            try:
                await run_in_threadpool(
                    runtime.replay.prepare_baseline,
                    runtime,
                    trace,
                    incident_id,
                    thread_id,
                    baseline_request,
                )
            except ReplayTraceError as exc:
                raise _conflict(str(exc)) from exc
        try:
            existing = set(
                runtime.replay.branch_ids(
                    thread_id,
                    expected_incident_id=incident_id,
                )
            )
        except LookupError as exc:
            raise _not_found(str(exc)) from exc
        if parent_branch_id not in existing:
            raise _conflict(
                f"Parent branch {parent_branch_id!r} not found for thread {thread_id!r}"
            )
        try:
            reserved_branch = runtime.reserve_fork_branch(thread_id, existing, None)
        except FileExistsError as exc:
            raise _conflict(str(exc)) from exc
        reserved_thread = thread_id
        branch_id = reserved_branch
        fork_request = TimeTravelRequest(
            thread_id=thread_id,
            branch_id=branch_id,
            parent_branch_id=parent_branch_id,
            structured_unlock_action=structured,
            fork_reason=card.action.fork_reason,
        )

        def _mark_approved() -> None:
            runtime.watchdog.mark_approved(
                recommendation_id,
                actor=body.actor,
                branch_id=branch_id,
            )
            runtime.remember_decision_memory(
                incident_id=incident_id,
                thread_id=thread_id,
                branch_id=branch_id,
                decision="APPROVED",
                actor=body.actor,
                notes="",
                idempotency_key=card.action.unlock_id or card.action.clause_id,
                action={
                    "recommendation_id": recommendation_id,
                    "move_type": card.action.move_type,
                    "unlock_id": card.action.unlock_id,
                    "clause_id": card.action.clause_id,
                },
                summary=(
                    f"APPROVED watchlist recommendation {recommendation_id} "
                    f"for {incident_id} branch {branch_id}: "
                    f"{card.action.move_type}"
                ),
            )

        replay_stream = stream_replay_time_travel(
            runtime,
            incident_id,
            thread_id,
            branch_id,
            fork_request,
            on_branch_committed=_mark_approved,
        )
    except BaseException:
        if reserved_branch is not None and reserved_thread is not None:
            runtime.release_fork_branch(reserved_thread, reserved_branch)
        runtime.watchdog.release_approval_lock(lock_conn, recommendation_id)
        raise

    def _cleanup() -> None:
        runtime.release_fork_branch(thread_id, branch_id)
        runtime.watchdog.release_approval_lock(lock_conn, recommendation_id)

    return StreamingResponse(
        _release_after(replay_stream, _cleanup),
        media_type="text/event-stream",
        headers={
            **SSE_HEADERS,
            "X-Recommendation-Id": recommendation_id,
            "X-Fork-Branch-Id": branch_id,
        },
    )


@router.post(
    "/watchdog/recommendations/{recommendation_id}/reject",
    response_model=WatchdogDecisionResult,
)
def reject_watchdog_recommendation(
    request: Request,
    recommendation_id: str,
    body: WatchdogRejectRequest,
) -> WatchdogDecisionResult:
    """Reject a Recommendation Card storing a traceable operator reason."""
    runtime = _runtime(request)
    try:
        record = runtime.watchdog.get_recommendation(recommendation_id)
        result = runtime.watchdog.reject_recommendation(
            recommendation_id,
            actor=body.actor,
            reason=body.reason,
        )
    except RecommendationNotFoundError as exc:
        raise _not_found(str(exc)) from exc
    except RecommendationStateError as exc:
        raise _conflict(str(exc)) from exc
    except WatchdogValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    card = record.card
    runtime.remember_decision_memory(
        incident_id=card.incident_id,
        thread_id=card.thread_id,
        branch_id=card.source_branch_id,
        decision="REJECTED",
        actor=body.actor,
        notes=body.reason,
        action={
            "recommendation_id": recommendation_id,
            "move_type": card.action.move_type,
            "unlock_id": card.action.unlock_id,
            "clause_id": card.action.clause_id,
        },
        summary=(
            f"REJECTED recommendation {recommendation_id} for {card.incident_id}: "
            f"{body.reason}"
        ),
    )
    return result


# --- Evaluations & chaos ----------------------------------------------------
@router.get("/ablation", response_model=AblationResponse)
def ablation(
    request: Request,
    split: Annotated[Literal["dev", "golden"], Query()] = "dev",
) -> AblationResponse:
    """Return persisted System 1 (Jev) vs System 2 (DeepSeek) ablation rows."""
    try:
        return _runtime(request).ablation(split)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/chaos", response_model=ChaosReport)
def chaos(request: Request) -> ChaosReport:
    """Return the persisted 6-scenario Chaos Harness JSON report."""
    try:
        return _runtime(request).chaos_report()
    except FileNotFoundError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# --- v2.1 Ops Copilot, pgvector memory, Addendum Watcher, audit & GC --------
def _node_audit_response(
    runtime: ApiRuntime,
    *,
    incident_id: str | None = None,
    thread_id: str | None = None,
    branch_id: str | None = None,
    node_name: str | None = None,
    source: str | None = None,
    limit: int = 200,
) -> NodeAuditResponse:
    """Load persisted audit rows, deriving Replay baseline rows when needed."""
    runtime.ensure_ops_schema()
    runs: list[NodeAuditRecord] = list(
        runtime.audit_store.list(
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=branch_id,
            node_name=node_name,
            source=source,
            limit=limit,
        )
    )
    if not runs and source in {None, "replay"}:
        derived: list[NodeAuditRecord] = []
        if thread_id and runtime.replay.session_exists(thread_id):
            session = runtime.replay.get_session(thread_id)
            resolved_incident = incident_id or session.incident_id
            target_branch = branch_id or (session.order[-1] if session.order else "v1")
            branch = session.branches.get(target_branch)
            if branch is not None:
                branch_events = (
                    session.trace.events
                    if branch.parent_branch_id is None
                    else branch.audit_events
                )
                if branch_events:
                    derived = list(
                        derive_records_from_sse(
                            incident_id=resolved_incident,
                            thread_id=thread_id,
                            branch_id=target_branch,
                            state=branch.state,
                            events=branch_events,
                            source="replay",
                        )
                    )
        elif incident_id:
            try:
                incident = runtime.get_incident(incident_id)
                trace = runtime.replay.get_trace(
                    incident_id,
                    incident.scenario_code,
                )
            except KeyError:
                trace = None
            if trace is not None:
                derived = list(
                    derive_records_from_sse(
                        incident_id=incident_id,
                        thread_id=thread_id or f"thread-{incident_id}",
                        branch_id=branch_id or "v1",
                        state=trace.meta.state,
                        events=trace.events,
                        source="replay",
                    )
                )
        filtered_derived = [
            record
            for record in derived
            if (node_name is None or record.node_name == node_name)
            and (branch_id is None or record.branch_id == branch_id)
            and (incident_id is None or record.incident_id == incident_id)
        ]
        bounded = max(1, min(limit, 2000))
        runs = list(reversed(filtered_derived[-bounded:]))
    selected = tuple(runs[: max(1, min(limit, 2000))])
    return NodeAuditResponse(
        count=len(selected),
        total_cost_eur=round(sum(item.cost_eur for item in selected), 8),
        total_latency_ms=round(sum(item.latency_ms for item in selected), 3),
        runs=selected,
    )


@router.get("/copilot/tools")
def copilot_tools(request: Request) -> dict[str, Any]:
    """List the read-only Ops Copilot tool catalogue."""
    runtime = _runtime(request)
    return {"read_only": True, "tools": list(runtime.copilot.tool_catalog())}


@router.post("/copilot/ask", response_model=CopilotAnswerResponse)
async def copilot_ask(
    request: Request,
    body: CopilotAskRequest,
) -> CopilotAnswerResponse:
    """Ask the read-only Ops Copilot with per-client rate limiting."""
    runtime = _runtime(request)
    client_key = request.client.host if request.client is not None else "unknown"
    allowed, remaining, reset_after = runtime.copilot.check_rate_limit(client_key)
    if not allowed:
        retry_after = max(1, int(reset_after + 0.999))
        raise HTTPException(
            status_code=429,
            detail="Ops Copilot rate limit exceeded; retry after window reset",
            headers={
                "Retry-After": str(retry_after),
                "X-Copilot-RateLimit-Remaining": "0",
            },
        )
    try:
        runtime.ensure_ops_schema()
        return await runtime.copilot.ask(
            body,
            client_key=client_key,
            rate_limit_remaining=remaining,
        )
    except CopilotRateLimitError as exc:
        retry_after = max(1, int(exc.retry_after_seconds + 0.999))
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(retry_after)},
        ) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/ops/memory/search", response_model=MemorySearchResponse)
def search_memory(
    request: Request,
    body: MemorySearchRequest,
) -> MemorySearchResponse:
    """Search pgvector incident/decision/carrier reliability memory."""
    runtime = _runtime(request)
    try:
        runtime.ensure_ops_schema()
        return runtime.memory.search(
            body.query,
            kinds=body.kinds,
            entity_id=body.entity_id,
            incident_id=body.incident_id,
            limit=body.limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/ops/memory/search", response_model=MemorySearchResponse)
def search_memory_get(
    request: Request,
    q: Annotated[str, Query(max_length=2000)] = "",
    kind: Annotated[
        Literal["incident", "decision", "carrier_reliability"] | None, Query()
    ] = None,
    entity_id: Annotated[str | None, Query()] = None,
    incident_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 5,
) -> MemorySearchResponse:
    """GET alias for read-only pgvector memory search."""
    runtime = _runtime(request)
    kinds: tuple[MemoryKind, ...] = (
        (kind,) if kind is not None else ("incident", "decision", "carrier_reliability")
    )
    try:
        runtime.ensure_ops_schema()
        return runtime.memory.search(
            q,
            kinds=kinds,
            entity_id=entity_id,
            incident_id=incident_id,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/ops/memory/carriers", response_model=CarrierReliabilityResponse)
def memory_carriers(
    request: Request,
    carrier_id: Annotated[str | None, Query()] = None,
) -> CarrierReliabilityResponse:
    """Aggregate historical carrier reliability records."""
    runtime = _runtime(request)
    try:
        runtime.ensure_ops_schema()
        summaries = runtime.memory.carrier_reliability_summary(carrier_id=carrier_id)
        return CarrierReliabilityResponse(
            count=len(summaries),
            carriers=summaries,
        )
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/ops/addendum-watcher/scan", response_model=AddendumScanResult)
def addendum_watcher_scan(
    request: Request,
    body: Annotated[AddendumScanRequest | None, Body()] = None,
) -> AddendumScanResult:
    """Scan the addendum inbox via ``pdf_folder_watcher`` and propose diffs."""
    runtime = _runtime(request)
    try:
        runtime.ensure_ops_schema()
        return runtime.addendum_watcher.scan(body.folder if body is not None else None)
    except (AddendumValidationError, AddendumWatcherError, PluginError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get(
    "/ops/addendum-watcher/proposals",
    response_model=AddendumProposalListResponse,
)
def addendum_watcher_proposals(
    request: Request,
    status: Annotated[
        Literal["pending", "approved", "rejected"] | None, Query()
    ] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> AddendumProposalListResponse:
    """List Addendum Watcher proposals newest-first."""
    runtime = _runtime(request)
    try:
        runtime.ensure_ops_schema()
        proposals = runtime.addendum_watcher.list_proposals(status=status, limit=limit)
    except AddendumValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return AddendumProposalListResponse(count=len(proposals), proposals=proposals)


@router.get(
    "/ops/addendum-watcher/proposals/{proposal_id}",
    response_model=AddendumProposal,
)
def addendum_watcher_proposal(
    request: Request,
    proposal_id: str,
) -> AddendumProposal:
    """Return one Addendum Watcher proposal with its rule diff."""
    runtime = _runtime(request)
    try:
        runtime.ensure_ops_schema()
        return runtime.addendum_watcher.get_proposal(proposal_id)
    except ProposalNotFoundError as exc:
        raise _not_found(str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "/ops/addendum-watcher/proposals/{proposal_id}/approve",
    response_model=AddendumDecisionResult,
)
def approve_addendum_proposal(
    request: Request,
    proposal_id: str,
    body: AddendumDecisionRequest,
) -> AddendumDecisionResult:
    """Apply a pending addendum rule diff to ``erp.customers`` after approval."""
    runtime = _runtime(request)
    try:
        runtime.ensure_ops_schema()
        result = runtime.addendum_watcher.approve_proposal(
            proposal_id,
            actor=body.actor,
            reason=body.reason,
        )
    except ProposalNotFoundError as exc:
        raise _not_found(str(exc)) from exc
    except ProposalStateError as exc:
        raise _conflict(str(exc)) from exc
    except AddendumValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    runtime.remember_decision_memory(
        incident_id=f"addendum:{proposal_id}",
        thread_id=proposal_id,
        branch_id="addendum-watcher",
        decision="APPROVED",
        actor=body.actor,
        notes=body.reason,
        entity_id=result.proposal.entity_id,
        action={
            "proposal_id": proposal_id,
            "applied_fields": list(result.applied_fields),
            "diff_sha256": result.proposal.diff_sha256,
        },
        summary=(
            f"APPROVED addendum ERP rule diff {proposal_id} for "
            f"{result.proposal.entity_id}: {', '.join(result.applied_fields)}"
        ),
    )
    return result


@router.post(
    "/ops/addendum-watcher/proposals/{proposal_id}/reject",
    response_model=AddendumDecisionResult,
)
def reject_addendum_proposal(
    request: Request,
    proposal_id: str,
    body: AddendumDecisionRequest,
) -> AddendumDecisionResult:
    """Reject a pending addendum proposal without mutating ``erp.*``."""
    runtime = _runtime(request)
    try:
        runtime.ensure_ops_schema()
        result = runtime.addendum_watcher.reject_proposal(
            proposal_id,
            actor=body.actor,
            reason=body.reason,
        )
    except ProposalNotFoundError as exc:
        raise _not_found(str(exc)) from exc
    except ProposalStateError as exc:
        raise _conflict(str(exc)) from exc
    except AddendumValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    runtime.remember_decision_memory(
        incident_id=f"addendum:{proposal_id}",
        thread_id=proposal_id,
        branch_id="addendum-watcher",
        decision="REJECTED",
        actor=body.actor,
        notes=body.reason,
        entity_id=result.proposal.entity_id,
        action={"proposal_id": proposal_id},
        summary=(
            f"REJECTED addendum ERP rule diff {proposal_id} for "
            f"{result.proposal.entity_id}: {body.reason}"
        ),
    )
    return result


@router.get("/ops/audit/runs", response_model=NodeAuditResponse)
def node_audit_runs(
    request: Request,
    incident_id: Annotated[str | None, Query()] = None,
    thread_id: Annotated[str | None, Query()] = None,
    branch_id: Annotated[str | None, Query()] = None,
    node: Annotated[str | None, Query()] = None,
    source: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> NodeAuditResponse:
    """Per-node replay/audit trail: input, output, cost, latency, prompt hash."""
    runtime = _runtime(request)
    try:
        return _node_audit_response(
            runtime,
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=branch_id,
            node_name=node,
            source=source,
            limit=limit,
        )
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get(
    "/incidents/{incident_id}/audit/{thread_id}",
    response_model=NodeAuditResponse,
)
def incident_node_audit(
    request: Request,
    incident_id: str,
    thread_id: str,
    branch_id: Annotated[str | None, Query()] = None,
    node: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> NodeAuditResponse:
    """Incident-scoped alias for the per-node audit trail."""
    runtime = _runtime(request)
    try:
        return _node_audit_response(
            runtime,
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=branch_id,
            node_name=node,
            limit=limit,
        )
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/ops/branches/gc", response_model=BranchGCResponse)
def gc_branches(
    request: Request,
    body: BranchGCRequest,
) -> BranchGCResponse:
    """Garbage-collect old Time-Travel branches (Replay or Postgres)."""
    runtime = _runtime(request)
    if body.thread_id is None and body.incident_id is None:
        raise HTTPException(
            status_code=400,
            detail="thread_id or incident_id is required for branch GC",
        )
    thread_ids: list[str]
    if body.thread_id is not None:
        thread_ids = [body.thread_id]
    else:
        incident_id = body.incident_id
        if incident_id is None:
            raise HTTPException(
                status_code=400,
                detail="thread_id or incident_id is required for branch GC",
            )
        thread_ids = list(replay_sessions_for_incident(runtime, incident_id))
    results: list[BranchGCResult] = []
    try:
        for thread_id in thread_ids:
            results.append(
                gc_thread_branches(
                    runtime,
                    thread_id,
                    keep_branches=body.keep_branches,
                    keep_latest=body.keep_latest,
                    max_age_seconds=body.max_age_seconds,
                    dry_run=body.dry_run,
                )
            )
    except LookupError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return BranchGCResponse(count=len(results), results=tuple(results))


__all__ = ["SSE_HEADERS", "public_router", "router"]
