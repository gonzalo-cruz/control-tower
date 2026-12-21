"""Record normalized S1-S5 replay traces from the closed-loop graph.

The recorder builds an isolated deterministic lakehouse workspace (contract PDFs,
Delta v0..v2, DuckDB Gold, PostgreSQL ERP + pgvector RAG), runs the real
LangGraph control tower for each requested headline scenario and persists the
resulting SSE event stream plus compact upstream state through
:func:`control_tower.api.replay.write_replay_trace`.

When an LLM provider is configured (``LLM_API_KEY``), the live LLM adapter is
used and LLM call counts are recorded. Without credentials the graph runs with
its deterministic fallback so CI, offline environments and Replay stay
reproducible.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from control_tower.api.events import SSEEvent
from control_tower.api.replay import write_replay_trace
from control_tower.api.runtime import (
    DEFAULT_REPLAY_DIR,
    DEFAULT_SNAPSHOT_DIR,
    ApiRuntime,
)
from control_tower.api.streaming import stream_graph_execution
from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.evals.runner import contract_specs_from_ground_truth
from control_tower.graph import (
    build_control_tower_graph,
    make_thread_config,
    open_async_postgres_checkpointer,
)
from control_tower.graph.llm import (
    LLMClient,
    LLMMessage,
    LLMResponse,
    resolve_llm_client,
)
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.synthetic.generator import (
    DEFAULT_SEED,
    IncidentSpec,
    generate_dataset,
)
from control_tower.synthetic.pdf_factory import build_contract_corpus

logger = logging.getLogger(__name__)

HEADLINE_SCENARIO_CODES: tuple[str, ...] = ("S1", "S2", "S3", "S4", "S5")


@dataclass(frozen=True, slots=True)
class RecordedReplayTrace:
    """Summary of one persisted replay trace."""

    scenario_code: str
    incident_id: str
    path: Path
    event_count: int
    duration_ms: float
    llm_calls: int


class _CountingLLM:
    """Count chat completions while delegating to the real configured adapter."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.calls = 0

    @property
    def model(self) -> str:
        """Return the wrapped adapter's model identifier."""
        return self._inner.model

    @property
    def provider(self) -> str:
        """Return the wrapped adapter's provider identifier."""
        return self._inner.provider

    def complete(
        self,
        messages: Sequence[Mapping[str, str] | LLMMessage],
        *,
        temperature: float = 0.0,
        response_format_json: bool = False,
    ) -> LLMResponse:
        """Execute one completion and increment the call counter."""
        self.calls += 1
        return self._inner.complete(
            messages,
            temperature=temperature,
            response_format_json=response_format_json,
        )


def _select_scenarios(
    dataset_incidents: Sequence[IncidentSpec], codes: Sequence[str]
) -> dict[str, IncidentSpec]:
    known = {
        incident.scenario_code: incident
        for incident in dataset_incidents
        if incident.scenario_code is not None
    }
    selected: dict[str, IncidentSpec] = {}
    for code in codes:
        normalized = code.strip().upper()
        if normalized not in known:
            raise ValueError(f"Unknown headline scenario code: {code!r}")
        selected[normalized] = known[normalized]
    return selected


async def _record_async(
    *,
    replay_dir: Path,
    scenarios: Sequence[str],
    workspace: Path,
    settings: Settings,
    seed: int,
) -> tuple[RecordedReplayTrace, ...]:
    dataset = generate_dataset(seed=seed)
    incidents = _select_scenarios(dataset.incidents, scenarios)
    record_settings = settings.model_copy(
        update={
            "delta_root": workspace / "delta",
            "external_feeds_mode": "snapshot",
        }
    )
    corpus_dir = workspace / "contracts"
    build_contract_corpus(
        corpus_dir,
        contract_specs_from_ground_truth(dataset.ground_truth.contract_documents),
    )
    warehouse_path = workspace / "control_tower.duckdb"
    pipeline_report = run_pipeline(
        record_settings,
        dataset=dataset,
        snapshot_dir=DEFAULT_SNAPSHOT_DIR,
        warehouse_path=warehouse_path,
        write_report=False,
    )
    if not pipeline_report.healthy:
        raise RuntimeError("Lakehouse pipeline is not healthy during replay recording")

    database_url = record_settings.database_url
    with connect(database_url) as conn:
        apply_migrations(conn)
        seed_erp_postgres(
            dataset=dataset,
            connection=conn,
            database_url=database_url,
        )
        ingest_directory(corpus_dir, conn=conn)
        conn.commit()

    runtime = ApiRuntime(
        record_settings,
        dataset=dataset,
        warehouse_path=warehouse_path,
        pdf_dir=corpus_dir,
        snapshot_dir=DEFAULT_SNAPSHOT_DIR,
        cache_dir=workspace / "cache",
        eval_output_dir=workspace / "evals",
        chaos_report_path=workspace / "outputs" / "chaos_report.json",
        replay_dir=replay_dir,
        database_url=database_url,
    )
    llm_configured = settings.llm_api_key is not None
    counter: _CountingLLM | None = None
    if llm_configured:
        counter = _CountingLLM(resolve_llm_client(settings))
        runtime.llm = counter

    recorded: list[RecordedReplayTrace] = []
    async with open_async_postgres_checkpointer(database_url) as saver:
        graph = build_control_tower_graph(
            runtime.graph_dependencies(),
            checkpointer=saver,
        )
        for code, incident in incidents.items():
            destination = replay_dir / f"{code.lower()}.jsonl"
            if not llm_configured and code == "S1" and destination.is_file():
                logger.info(
                    "Preserving existing S1 fixture %s (LLM_API_KEY not configured)",
                    destination,
                )
                continue
            thread_id = f"record-{code.lower()}-{uuid.uuid4().hex[:8]}"
            initial_state = runtime.initial_state(
                incident,
                thread_id=thread_id,
                branch_id="v1",
            )
            started = time.perf_counter()
            events = [
                event
                async for event in _stream_baseline(
                    graph,
                    initial_state,
                    thread_id=thread_id,
                    incident_id=incident.incident_id,
                )
            ]
            snapshot = await graph.aget_state(make_thread_config(thread_id))
            raw_values = getattr(snapshot, "values", None)
            state = dict(raw_values) if isinstance(raw_values, Mapping) else {}
            if not state:
                raise RuntimeError(
                    f"Empty final state for {code} ({incident.incident_id})"
                )
            duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
            write_replay_trace(
                destination,
                incident_id=incident.incident_id,
                state=state,
                events=events,
                scenario_code=code,
                thread_id=thread_id,
                source="llm-recorded" if llm_configured else "deterministic-recorded",
                llm_calls=counter.calls if counter is not None else 0,
                duration_ms=duration_ms,
            )
            logger.info(
                "Recorded %s replay trace %s (%d events, %.1f ms)",
                code,
                destination,
                len(events),
                duration_ms,
            )
            recorded.append(
                RecordedReplayTrace(
                    scenario_code=code,
                    incident_id=incident.incident_id,
                    path=destination,
                    event_count=len(events),
                    duration_ms=duration_ms,
                    llm_calls=counter.calls if counter is not None else 0,
                )
            )
    return tuple(recorded)


async def _stream_baseline(
    graph: Any,
    initial_state: Mapping[str, Any],
    *,
    thread_id: str,
    incident_id: str,
) -> AsyncIterator[SSEEvent]:
    async for event in stream_graph_execution(
        graph,
        dict(initial_state),
        make_thread_config(thread_id),
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id="v1",
        mode="run",
    ):
        yield event


def record_replay_traces(
    *,
    replay_dir: Path = DEFAULT_REPLAY_DIR,
    scenarios: Sequence[str] = HEADLINE_SCENARIO_CODES,
    settings: Settings | None = None,
    seed: int = DEFAULT_SEED,
    workspace_dir: Path | None = None,
) -> tuple[RecordedReplayTrace, ...]:
    """Record normalized baseline replay traces for S1-S5.

    Args:
        replay_dir: Destination directory for ``s1.jsonl``..``s5.jsonl``.
        scenarios: Headline scenario codes to record (defaults to S1-S5).
        settings: Optional settings override (otherwise read from environment).
        seed: Synthetic dataset seed.
        workspace_dir: Optional workspace directory for temporary lakehouse
            artifacts; a temporary directory is used when omitted.

    Returns:
        Summaries of the trace files written.
    """
    resolved_settings = settings if settings is not None else Settings()
    if workspace_dir is not None:
        workspace_dir.mkdir(parents=True, exist_ok=True)
        return asyncio.run(
            _record_async(
                replay_dir=replay_dir,
                scenarios=scenarios,
                workspace=workspace_dir,
                settings=resolved_settings,
                seed=seed,
            )
        )
    with tempfile.TemporaryDirectory(prefix="record-replays-") as tmp:
        return asyncio.run(
            _record_async(
                replay_dir=replay_dir,
                scenarios=scenarios,
                workspace=Path(tmp),
                settings=resolved_settings,
                seed=seed,
            )
        )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Record S1-S5 normalized Replay traces into data/replays/s*.jsonl "
            "from the real closed-loop graph."
        )
    )
    parser.add_argument(
        "--replay-dir",
        type=Path,
        default=DEFAULT_REPLAY_DIR,
        help="Destination replay trace directory.",
    )
    parser.add_argument(
        "--scenarios",
        nargs="+",
        default=list(HEADLINE_SCENARIO_CODES),
        help="Headline scenario codes to record (default: S1 S2 S3 S4 S5).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help="Synthetic dataset seed.",
    )
    parser.add_argument(
        "--workspace-dir",
        type=Path,
        default=None,
        help="Optional persistent workspace directory (defaults to a temp dir).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for ``uv run record-replays``."""
    logging.basicConfig(level=logging.INFO)
    args = _build_arg_parser().parse_args(list(argv) if argv is not None else None)
    traces = record_replay_traces(
        replay_dir=args.replay_dir,
        scenarios=tuple(args.scenarios),
        seed=args.seed,
        workspace_dir=args.workspace_dir,
    )
    for trace in traces:
        logger.info(
            "%s -> %s (%d events, llm_calls=%d)",
            trace.scenario_code,
            trace.path,
            trace.event_count,
            trace.llm_calls,
        )
    return 0


__all__ = [
    "HEADLINE_SCENARIO_CODES",
    "RecordedReplayTrace",
    "record_replay_traces",
]


if __name__ == "__main__":
    raise SystemExit(main())
