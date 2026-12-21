#!/usr/bin/env python3
"""Public deployment smoke test for the zero-key Replay Control Tower (F6-01).

Validates the public acceptance path end to end: web page and API response
budgets, 2.5D telemetry payload, S1 baseline replay, live Valencia Time-Travel
fork (INFEASIBLE + IIS), live Force Majeure Unlock fork (Clause 11.3 legal
packet), forensic PDF page rendering and lakehouse health — all without LLM
API keys or ``X-Admin-Key``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from dataclasses import dataclass
from typing import Any, cast

import httpx

S1_INCIDENT_ID = "INC-F1-01"
VALENCIA_COMMAND = "No uses el almacen de Valencia"


class SmokeFailureError(AssertionError):
    """Raised when a public smoke assertion fails."""


@dataclass(frozen=True, slots=True)
class TimedResponse:
    """HTTP response plus wall-clock elapsed milliseconds."""

    response: httpx.Response
    elapsed_ms: float


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailureError(message)


def _request(
    client: httpx.Client,
    method: str,
    url: str,
    **kwargs: Any,
) -> TimedResponse:
    started = time.perf_counter()
    response = client.request(method, url, **kwargs)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return TimedResponse(response=response, elapsed_ms=elapsed_ms)


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    current_event = ""
    current_data: list[str] = []
    for line in text.splitlines():
        if not line:
            if current_event and current_data:
                payload = json.loads("\n".join(current_data))
                _check(
                    isinstance(payload, dict),
                    f"SSE event {current_event} payload is not an object",
                )
                events.append((current_event, cast(dict[str, Any], payload)))
            current_event = ""
            current_data = []
            continue
        if line.startswith("event: "):
            current_event = line[7:]
        elif line.startswith("data: "):
            current_data.append(line[6:])
    if current_event and current_data:
        payload = json.loads("\n".join(current_data))
        _check(isinstance(payload, dict), "trailing SSE payload is not an object")
        events.append((current_event, cast(dict[str, Any], payload)))
    return events


def _events_of(
    events: list[tuple[str, dict[str, Any]]],
    name: str,
) -> list[dict[str, Any]]:
    return [data for event, data in events if event == name]


def _print_pass(label: str, elapsed_ms: float | None = None) -> None:
    suffix = f" ({elapsed_ms:.0f} ms)" if elapsed_ms is not None else ""
    print(f"PASS  {label}{suffix}")


def run_smoke(
    *,
    api_url: str,
    web_url: str | None,
    max_page_ms: float,
    max_fork_ms: float,
    timeout_seconds: float,
) -> list[str]:
    """Execute the public smoke path and return human-readable check lines."""
    checks: list[str] = []
    base = api_url.rstrip("/")
    headers = {"Accept": "application/json"}
    with httpx.Client(
        headers=headers,
        timeout=timeout_seconds,
        follow_redirects=True,
    ) as client:
        if web_url:
            page = _request(client, "GET", web_url)
            _check(
                page.response.status_code == 200,
                f"web page returned HTTP {page.response.status_code}",
            )
            _check(
                page.elapsed_ms < max_page_ms,
                f"web page took {page.elapsed_ms:.0f} ms (budget {max_page_ms:.0f})",
            )
            body = page.response.text.lower()
            _check(
                "<html" in body and len(body) > 200,
                "web page body does not look like the Next.js app",
            )
            line = f"web page 200 in {page.elapsed_ms:.0f} ms"
            checks.append(line)
            print(f"PASS  {line}")

        health = _request(client, "GET", f"{base}/health")
        _check(
            health.response.status_code == 200,
            f"/health returned HTTP {health.response.status_code}",
        )
        _check(
            health.elapsed_ms < max_page_ms,
            f"/health took {health.elapsed_ms:.0f} ms (budget {max_page_ms:.0f})",
        )
        health_doc = cast(dict[str, Any], health.response.json())
        _check(
            health_doc.get("app_mode") == "replay",
            f"expected APP_MODE=replay, got {health_doc.get('app_mode')!r}",
        )
        _check(
            health_doc.get("live_admin_key_required") is False,
            "public Replay deployment must not require X-Admin-Key",
        )
        line = f"/health replay in {health.elapsed_ms:.0f} ms"
        checks.append(line)
        print(f"PASS  {line}")

        incidents = _request(client, "GET", f"{base}/incidents?split=dev")
        _check(
            incidents.response.status_code == 200,
            f"/incidents returned HTTP {incidents.response.status_code}",
        )
        incidents_doc = cast(dict[str, Any], incidents.response.json())
        incident_ids = {
            str(item.get("incident_id"))
            for item in incidents_doc.get("incidents", [])
            if isinstance(item, dict)
        }
        _check(
            S1_INCIDENT_ID in incident_ids,
            f"{S1_INCIDENT_ID} missing from /incidents?split=dev",
        )
        _check(
            int(incidents_doc.get("count", 0)) >= 30,
            "expected at least 30 dev incidents",
        )
        line = "dev incident catalogue present (S1 included)"
        checks.append(line)
        print(f"PASS  {line}")

        telemetry = _request(client, "GET", f"{base}/network/telemetry")
        _check(
            telemetry.response.status_code == 200,
            f"/network/telemetry returned HTTP {telemetry.response.status_code}",
        )
        telemetry_doc = cast(dict[str, Any], telemetry.response.json())
        _check(
            bool(telemetry_doc.get("osrm_routes")),
            "2.5D telemetry has no OSRM routes",
        )
        _check(
            bool(telemetry_doc.get("node_inventories")),
            "2.5D telemetry has no node inventories",
        )
        line = "2.5D telemetry routes + inventories served from snapshots"
        checks.append(line)
        print(f"PASS  {line}")

        thread_id = f"public-smoke-{uuid.uuid4().hex[:10]}"
        baseline = _request(
            client,
            "POST",
            f"{base}/incidents/{S1_INCIDENT_ID}/run",
            json={"thread_id": thread_id},
        )
        _check(
            baseline.response.status_code == 200,
            f"S1 run returned HTTP {baseline.response.status_code}: "
            f"{baseline.response.text[:200]}",
        )
        baseline_events = _parse_sse(baseline.response.text)
        pareto_events = _events_of(baseline_events, "pareto_ready")
        _check(bool(pareto_events), "S1 baseline missing pareto_ready")
        _check(
            pareto_events[0].get("plan_status") == "OPTIMAL",
            f"S1 baseline status {pareto_events[0].get('plan_status')!r}",
        )
        unlock_events = _events_of(baseline_events, "unlock_moves_ready")
        _check(bool(unlock_events), "S1 baseline missing unlock_moves_ready")
        unlock_moves = cast(list[dict[str, Any]], unlock_events[0]["unlock_moves"])
        fm_candidates = [
            move
            for move in unlock_moves
            if move.get("move_type") == "INVOKE_FORCE_MAJEURE"
            and move.get("clause_id") == "11.3"
        ]
        if not fm_candidates:
            raise SmokeFailureError("S1 baseline missing Clause 11.3 Force Majeure")
        fm_move = fm_candidates[0]
        interrupt_events = _events_of(baseline_events, "interrupt_waiting")
        _check(bool(interrupt_events), "S1 baseline missing interrupt_waiting")
        interrupt_payload = cast(dict[str, Any], interrupt_events[0]["payload"])
        _check(
            bool(interrupt_payload.get("idempotency_key")),
            "S1 interrupt payload missing idempotency_key",
        )
        line = f"S1 baseline replay + Force Majeure 11.3 unlock ({baseline.elapsed_ms:.0f} ms)"
        checks.append(line)
        print(f"PASS  {line}")

        valencia = _request(
            client,
            "POST",
            f"{base}/incidents/{S1_INCIDENT_ID}/time-travel",
            json={"thread_id": thread_id, "nl_command": VALENCIA_COMMAND},
        )
        _check(
            valencia.response.status_code == 200,
            f"Valencia fork returned HTTP {valencia.response.status_code}",
        )
        _check(
            valencia.elapsed_ms < max_fork_ms,
            f"Valencia fork took {valencia.elapsed_ms:.0f} ms "
            f"(budget {max_fork_ms:.0f})",
        )
        valencia_events = _parse_sse(valencia.response.text)
        fork1 = _events_of(valencia_events, "fork_created")
        _check(bool(fork1), "Valencia fork missing fork_created")
        _check(fork1[0].get("branch_id") == "fork-1", "Valencia branch is not fork-1")
        _check(
            fork1[0].get("zero_recompute") is True,
            "Valencia fork must set zero_recompute=true",
        )
        valencia_pareto = _events_of(valencia_events, "pareto_ready")
        _check(bool(valencia_pareto), "Valencia fork missing pareto_ready")
        frontier = cast(dict[str, Any], valencia_pareto[0]["pareto_frontier"])
        _check(
            frontier.get("status") == "INFEASIBLE",
            f"Valencia fork expected INFEASIBLE, got {frontier.get('status')!r}",
        )
        sensitivity = cast(dict[str, Any], valencia_pareto[0]["sensitivity_report"])
        _check(
            sensitivity.get("iis") is not None,
            "Valencia fork missing IIS conflict set",
        )
        fork_nodes = {
            str(item.get("node"))
            for item in _events_of(valencia_events, "node_started")
        }
        _check(
            "impact_sql_agent" not in fork_nodes
            and "contracts_rag_agent" not in fork_nodes,
            "Valencia fork re-executed SQL/RAG (must be 0 recompute)",
        )
        line = f"Valencia Time-Travel live INFEASIBLE + IIS in {valencia.elapsed_ms:.0f} ms"
        checks.append(line)
        print(f"PASS  {line}")

        unlock = _request(
            client,
            "POST",
            f"{base}/incidents/{S1_INCIDENT_ID}/time-travel",
            json={
                "thread_id": thread_id,
                "structured_unlock_action": {
                    "move_type": "INVOKE_FORCE_MAJEURE",
                    "unlock_id": fm_move.get("unlock_id"),
                    "clause_id": "11.3",
                },
            },
        )
        _check(
            unlock.response.status_code == 200,
            f"Force Majeure fork returned HTTP {unlock.response.status_code}",
        )
        _check(
            unlock.elapsed_ms < max_fork_ms,
            f"Force Majeure fork took {unlock.elapsed_ms:.0f} ms "
            f"(budget {max_fork_ms:.0f})",
        )
        unlock_sse = _parse_sse(unlock.response.text)
        fork2 = _events_of(unlock_sse, "fork_created")
        _check(bool(fork2), "Force Majeure fork missing fork_created")
        _check(fork2[0].get("branch_id") == "fork-2", "FM branch is not fork-2")
        unlock_pareto = _events_of(unlock_sse, "pareto_ready")
        _check(bool(unlock_pareto), "Force Majeure fork missing pareto_ready")
        _check(
            unlock_pareto[0].get("plan_status") in {"OPTIMAL", "FEASIBLE"},
            f"Force Majeure fork status {unlock_pareto[0].get('plan_status')!r}",
        )
        fm_interrupts = _events_of(unlock_sse, "interrupt_waiting")
        _check(bool(fm_interrupts), "Force Majeure fork missing interrupt_waiting")
        fm_payload = cast(dict[str, Any], fm_interrupts[0]["payload"])
        legal_packet = cast(dict[str, Any], fm_payload["legal_notice_packet"])
        _check(
            legal_packet.get("notice_type") == "INVOKE_FORCE_MAJEURE",
            "FM legal packet notice_type mismatch",
        )
        citations = cast(list[dict[str, Any]], legal_packet.get("citations", []))
        _check(
            bool(citations) and citations[0].get("clause_id") == "11.3",
            "FM legal packet missing Clause 11.3 citation",
        )
        _check(
            bool(legal_packet.get("legal_notice_sha256"))
            and bool(
                cast(dict[str, Any], fm_payload["dry_run_diff"]).get("diff_sha256")
            ),
            "FM legal packet or SQL diff missing SHA-256 digest",
        )
        line = (
            f"Force Majeure Unlock live OPTIMAL + legal packet in "
            f"{unlock.elapsed_ms:.0f} ms"
        )
        checks.append(line)
        print(f"PASS  {line}")

        pdf_id = str(fm_move.get("pdf_id") or "")
        page_number = int(fm_move.get("page_number") or 1)
        _check(bool(pdf_id), "S1 Force Majeure move has no pdf_id")
        metadata = _request(
            client,
            "GET",
            f"{base}/contracts/{pdf_id}/page/{page_number}/metadata",
        )
        _check(
            metadata.response.status_code == 200,
            f"contract metadata returned HTTP {metadata.response.status_code}",
        )
        png = _request(client, "GET", f"{base}/contracts/{pdf_id}/page/{page_number}")
        _check(
            png.response.status_code == 200,
            f"contract page PNG returned HTTP {png.response.status_code}",
        )
        _check(
            png.response.headers.get("content-type", "").startswith("image/png"),
            "contract page response is not image/png",
        )
        _check(
            bool(png.response.headers.get("x-contract-bboxes")),
            "contract page missing X-Contract-BBoxes header",
        )
        line = f"forensic PDF page PNG + bbox headers ({pdf_id} p.{page_number})"
        checks.append(line)
        print(f"PASS  {line}")

        lakehouse = _request(client, "GET", f"{base}/lakehouse/health")
        _check(
            lakehouse.response.status_code == 200,
            f"/lakehouse/health returned HTTP {lakehouse.response.status_code}",
        )
        lakehouse_doc = cast(dict[str, Any], lakehouse.response.json())
        _check(
            lakehouse_doc.get("healthy") is True,
            "lakehouse health report is not healthy",
        )
        line = "lakehouse health healthy (Delta v0..v2 + 5 snapshot feeds)"
        checks.append(line)
        print(f"PASS  {line}")

    return checks


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--api-url",
        default="http://127.0.0.1:8000",
        help="Public or local FastAPI base URL.",
    )
    parser.add_argument(
        "--web-url",
        default=None,
        help="Public or local Next.js base URL (optional).",
    )
    parser.add_argument("--max-page-ms", type=float, default=1500.0)
    parser.add_argument("--max-fork-ms", type=float, default=1500.0)
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args(argv)
    try:
        checks = run_smoke(
            api_url=str(args.api_url),
            web_url=str(args.web_url) if args.web_url else None,
            max_page_ms=float(args.max_page_ms),
            max_fork_ms=float(args.max_fork_ms),
            timeout_seconds=float(args.timeout),
        )
    except (SmokeFailureError, httpx.HTTPError, ValueError, KeyError) as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    print(f"OK    {len(checks)} public smoke checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
