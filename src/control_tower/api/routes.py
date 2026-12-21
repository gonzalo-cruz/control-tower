"""FastAPI routes for incidents, HITL, network, lakehouse, contracts, evals."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Mapping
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

from control_tower.domain.explainability import WhyThisPlanReport
from control_tower.evals.chaos_models import ChaosReport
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
from control_tower.rag.render_page import DEFAULT_DPI, PageRenderError
from control_tower.synthetic.generator import IncidentSpec

from .replay import (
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
    RunIncidentRequest,
    SplitFilter,
    ThreadStateResponse,
    TimeTravelRequest,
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
            runtime.replay.pending_hitl(
                incident_id,
                thread_id,
                branch_id=body.branch_id,
            )
        except LookupError as exc:
            raise _not_found(str(exc)) from exc
        except ValueError as exc:
            raise _conflict(str(exc)) from exc
        replay_stream = stream_replay_resume(runtime, incident_id, thread_id, body)
        return StreamingResponse(
            replay_stream,
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    from .streaming import get_pending_hitl, stream_incident_resume

    try:
        await get_pending_hitl(
            runtime,
            incident_id,
            thread_id,
            branch_id=body.branch_id,
        )
    except LookupError as exc:
        raise _not_found(str(exc)) from exc
    except ValueError as exc:
        raise _conflict(str(exc)) from exc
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


__all__ = ["SSE_HEADERS", "public_router", "router"]
