"""Persistent Proactive Watchdog service and Recommendation Card queue (D23).

Runs deterministic scans over the five public Iberian feeds and ``erp.*``,
persists EWMA baselines, dedupes/cooldowns alerts in a PostgreSQL queue and
emits solver-verified Recommendation Cards. Approve/Reject decisions are
audited in ``audit.events`` and persisted with traceable operator reasons.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

import psycopg

from control_tower.db.postgres import connect
from control_tower.domain.models import SolutionPlan
from control_tower.domain.recommendation import (
    RecommendationBuildError,
    RecommendationCard,
    UnlockMoveEvidence,
    build_recommendation_card,
    compute_card_sha256,
)
from control_tower.domain.sensitivity import SensitivityReport
from control_tower.domain.watchdog import (
    WatchdogAlert,
    WatchdogPolicy,
    alert_sha256,
    build_watchdog_alert,
    canonical_json_sha256,
    default_watchdog_policy,
    evaluate_observation,
)
from control_tower.watchdog.collect import collect_watchdog_observations
from control_tower.watchdog.models import (
    QueueStatus,
    RecommendationStatus,
    WatchdogDecisionResult,
    WatchdogQueueRecord,
    WatchdogRecommendationRecord,
    WatchdogScanResult,
)

if TYPE_CHECKING:
    from control_tower.api.replay import ReplayTrace
    from control_tower.api.runtime import ApiRuntime

logger = logging.getLogger(__name__)

DEFAULT_WATCHDOG_INCIDENT_ID = "INC-F1-01"
WATCHDOG_INCIDENT_BY_SOURCE: Mapping[str, str] = {
    "miteco_fuel_prices": DEFAULT_WATCHDOG_INCIDENT_ID,
    "open_meteo_weather": DEFAULT_WATCHDOG_INCIDENT_ID,
    "osrm_routes": DEFAULT_WATCHDOG_INCIDENT_ID,
    "dgt_datex2": DEFAULT_WATCHDOG_INCIDENT_ID,
    "ree_redata_grid": DEFAULT_WATCHDOG_INCIDENT_ID,
    "erp.inventory": DEFAULT_WATCHDOG_INCIDENT_ID,
    "erp.orders": DEFAULT_WATCHDOG_INCIDENT_ID,
}

_QUEUE_STATUSES: frozenset[str] = frozenset(
    {"queued", "recommended", "approved", "rejected", "expired"}
)
_RECOMMENDATION_STATUSES: frozenset[str] = frozenset(
    {"pending", "approved", "rejected"}
)

_QUEUE_COLUMNS = (
    "queue_id, dedupe_key, source, entity_id, metric, severity, status, "
    "alert_json, alert_sha256, occurrences, first_detected_at, last_detected_at, "
    "cooldown_until, recommendation_id, created_at, updated_at"
)
_RECOMMENDATION_COLUMNS = (
    "recommendation_id, queue_id, dedupe_key, incident_id, thread_id, status, "
    "card_json, card_sha256, actor, reason, branch_id, created_at, updated_at, "
    "decided_at"
)


class WatchdogServiceError(RuntimeError):
    """Base error for watchdog service failures."""


class RecommendationNotFoundError(LookupError):
    """Raised when a recommendation id does not exist."""


class RecommendationStateError(ValueError):
    """Raised when a recommendation is already decided."""


class WatchdogValidationError(ValueError):
    """Raised for invalid operator input such as a blank rejection reason."""


@dataclass(frozen=True, slots=True)
class _EvidenceBundle:
    trace: ReplayTrace
    selected_plan: SolutionPlan
    sensitivity: SensitivityReport
    unlock_move: UnlockMoveEvidence
    dry_run_diff: Mapping[str, Any]
    legal_notice_packet: Mapping[str, Any]
    incident_id: str
    scenario_code: str | None


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _queue_record_from_row(row: Sequence[Any]) -> WatchdogQueueRecord:
    raw_alert = row[7]
    if not isinstance(raw_alert, Mapping):
        raise WatchdogServiceError("watchdog queue alert_json is not a JSON object")
    alert = WatchdogAlert.model_validate(dict(cast(Mapping[str, Any], raw_alert)))
    stored_digest = str(row[8])
    if alert_sha256(alert) != stored_digest:
        raise WatchdogServiceError(f"watchdog queue row {row[0]} alert_sha256 mismatch")
    return WatchdogQueueRecord(
        queue_id=int(row[0]),
        dedupe_key=str(row[1]),
        source=str(row[2]),
        entity_id=str(row[3]),
        metric=str(row[4]),
        severity=str(row[5]),
        status=cast(QueueStatus, str(row[6])),
        alert=alert,
        alert_sha256=stored_digest,
        occurrences=int(row[9]),
        first_detected_at=row[10],
        last_detected_at=row[11],
        cooldown_until=row[12],
        recommendation_id=str(row[13]) if row[13] is not None else None,
        created_at=row[14],
        updated_at=row[15],
    )


def _recommendation_record_from_row(
    row: Sequence[Any],
) -> WatchdogRecommendationRecord:
    raw_card = row[6]
    if not isinstance(raw_card, Mapping):
        raise WatchdogServiceError(
            "watchdog recommendation card_json is not a JSON object"
        )
    card = RecommendationCard.model_validate(dict(cast(Mapping[str, Any], raw_card)))
    stored_digest = str(row[7])
    if compute_card_sha256(card) != stored_digest:
        raise WatchdogServiceError(
            f"recommendation {row[0]} card_sha256 verification failed"
        )
    return WatchdogRecommendationRecord(
        recommendation_id=str(row[0]),
        queue_id=int(row[1]),
        dedupe_key=str(row[2]),
        incident_id=str(row[3]),
        thread_id=str(row[4]),
        status=cast(RecommendationStatus, str(row[5])),
        card=card,
        card_sha256=stored_digest,
        actor=str(row[8]) if row[8] is not None else None,
        reason=str(row[9]) if row[9] is not None else None,
        branch_id=str(row[10]) if row[10] is not None else None,
        created_at=row[11],
        updated_at=row[12],
        decided_at=row[13],
    )


class WatchdogService:
    """Deterministic proactive watchdog + persistent recommendation queue."""

    def __init__(
        self,
        runtime: ApiRuntime,
        *,
        policy: WatchdogPolicy | None = None,
    ) -> None:
        """Bind the watchdog to an API runtime and deterministic policy."""
        self._runtime = runtime
        self.policy = policy if policy is not None else default_watchdog_policy()

    # --- Scan + detection -------------------------------------------------
    def scan(self, *, now: datetime | None = None) -> WatchdogScanResult:
        """Scan 5 feeds + ERP, update EWMA/queue and create recommendations."""
        started = time.perf_counter()
        scan_time = _normalize_utc(now) if now is not None else datetime.now(tz=UTC)
        runtime = self._runtime
        observations = collect_watchdog_observations(
            runtime.settings,
            database_url=runtime.database_url,
            snapshot_dir=runtime.snapshot_dir,
            now=scan_time,
        )
        evidence_cache: dict[str, _EvidenceBundle] = {}
        observations_evaluated = 0
        alerts_detected = 0
        queue_inserted = 0
        queue_deduped = 0
        recommendations: list[RecommendationCard] = []
        inserted_ids: list[int] = []
        deduped_ids: list[int] = []
        sources = tuple(sorted({obs.source for obs in observations}))

        with connect(runtime.database_url) as conn:
            with conn.transaction():
                for observation in observations:
                    threshold = self.policy.threshold_for(
                        observation.source,
                        observation.metric,
                    )
                    if threshold is None:
                        continue
                    # Serialize first-sample EWMA initialization per signal so
                    # concurrent scans cannot clobber each other's state.
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (
                            "watchdog:ewma:"
                            f"{observation.source}:{observation.entity_id}:"
                            f"{observation.metric}",
                        ),
                    )
                    row = conn.execute(
                        "SELECT ewma_value, sample_count "
                        "FROM watchdog.ewma_state "
                        "WHERE source = %s AND entity_id = %s AND metric = %s "
                        "FOR UPDATE",
                        (
                            observation.source,
                            observation.entity_id,
                            observation.metric,
                        ),
                    ).fetchone()
                    previous_ewma = float(row[0]) if row is not None else None
                    previous_count = int(row[1]) if row is not None else 0
                    evaluation = evaluate_observation(
                        observation,
                        threshold,
                        previous_ewma=previous_ewma,
                        sample_count=previous_count,
                    )
                    observations_evaluated += 1
                    conn.execute(
                        """
                        INSERT INTO watchdog.ewma_state (
                            source, entity_id, metric, ewma_value, sample_count,
                            last_observed_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (source, entity_id, metric) DO UPDATE SET
                            ewma_value = EXCLUDED.ewma_value,
                            sample_count = EXCLUDED.sample_count,
                            last_observed_at = EXCLUDED.last_observed_at,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (
                            observation.source,
                            observation.entity_id,
                            observation.metric,
                            evaluation.ewma_value,
                            evaluation.sample_count,
                            observation.observed_at,
                            scan_time,
                        ),
                    )
                    if not evaluation.triggered:
                        continue
                    alert = build_watchdog_alert(observation, threshold, evaluation)
                    alerts_detected += 1
                    alert_digest = alert_sha256(alert)
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (f"watchdog:queue:{alert.dedupe_key}",),
                    )
                    latest = conn.execute(
                        "SELECT queue_id, status, cooldown_until "
                        "FROM watchdog.queue_items "
                        "WHERE dedupe_key = %s "
                        "ORDER BY queue_id DESC LIMIT 1 FOR UPDATE",
                        (alert.dedupe_key,),
                    ).fetchone()
                    if latest is not None:
                        latest_id = int(latest[0])
                        latest_status = str(latest[1])
                        cooldown_until = latest[2]
                        active = latest_status in {"queued", "recommended"}
                        in_cooldown = (
                            isinstance(cooldown_until, datetime)
                            and _normalize_utc(cooldown_until) > scan_time
                        )
                        if active or in_cooldown:
                            conn.execute(
                                "UPDATE watchdog.queue_items "
                                "SET occurrences = occurrences + 1, "
                                "last_detected_at = %s, updated_at = %s "
                                "WHERE queue_id = %s",
                                (scan_time, scan_time, latest_id),
                            )
                            queue_deduped += 1
                            deduped_ids.append(latest_id)
                            continue
                    cooldown_until = scan_time + timedelta(
                        minutes=threshold.cooldown_minutes
                    )
                    alert_json = json.dumps(
                        alert.model_dump(mode="json"),
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    inserted = conn.execute(
                        """
                        INSERT INTO watchdog.queue_items (
                            dedupe_key, source, entity_id, metric, severity,
                            status, alert_json, alert_sha256, occurrences,
                            first_detected_at, last_detected_at, cooldown_until,
                            created_at, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, 'queued', %s::jsonb, %s, 1,
                            %s, %s, %s, %s, %s
                        )
                        RETURNING queue_id
                        """,
                        (
                            alert.dedupe_key,
                            alert.source,
                            alert.entity_id,
                            alert.metric,
                            alert.severity,
                            alert_json,
                            alert_digest,
                            scan_time,
                            scan_time,
                            cooldown_until,
                            scan_time,
                            scan_time,
                        ),
                    ).fetchone()
                    if inserted is None:
                        raise WatchdogServiceError(
                            "INSERT watchdog.queue_items returned no queue_id"
                        )
                    queue_id = int(inserted[0])
                    queue_inserted += 1
                    inserted_ids.append(queue_id)
                    try:
                        card = self._build_card_for_alert(
                            alert=alert,
                            queue_id=queue_id,
                            scan_time=scan_time,
                            evidence_cache=evidence_cache,
                        )
                    except RecommendationBuildError as exc:
                        logger.warning(
                            "Watchdog alert %s queued without recommendation: %s",
                            alert.dedupe_key,
                            exc,
                        )
                        continue
                    card_json = json.dumps(
                        card.model_dump(mode="json"),
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    conn.execute(
                        """
                        INSERT INTO watchdog.recommendations (
                            recommendation_id, queue_id, dedupe_key, incident_id,
                            thread_id, status, card_json, card_sha256, created_at,
                            updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, 'pending', %s::jsonb, %s, %s, %s
                        )
                        ON CONFLICT (recommendation_id) DO NOTHING
                        """,
                        (
                            card.recommendation_id,
                            queue_id,
                            card.dedupe_key,
                            card.incident_id,
                            card.thread_id,
                            card_json,
                            card.card_sha256,
                            card.created_at,
                            scan_time,
                        ),
                    )
                    conn.execute(
                        "UPDATE watchdog.queue_items "
                        "SET status = 'recommended', recommendation_id = %s, "
                        "updated_at = %s WHERE queue_id = %s",
                        (card.recommendation_id, scan_time, queue_id),
                    )
                    recommendations.append(card)
            queue_items: tuple[WatchdogQueueRecord, ...] = ()
            if inserted_ids:
                rows = conn.execute(
                    f"SELECT {_QUEUE_COLUMNS} FROM watchdog.queue_items "  # noqa: S608
                    "WHERE queue_id = ANY(%s::bigint[]) ORDER BY queue_id",
                    (inserted_ids,),
                ).fetchall()
                queue_items = tuple(_queue_record_from_row(row) for row in rows)
        duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return WatchdogScanResult(
            scanned_at=scan_time,
            duration_ms=duration_ms,
            sources=sources,
            observations_evaluated=observations_evaluated,
            alerts_detected=alerts_detected,
            queue_inserted=queue_inserted,
            queue_deduped=queue_deduped,
            recommendations_created=len(recommendations),
            recommendations=tuple(recommendations),
            queue_items=queue_items,
            deduped_queue_ids=tuple(deduped_ids),
        )

    def _load_evidence(self, incident_id: str) -> _EvidenceBundle:
        trace = self._runtime.replay.get_trace(incident_id)
        if trace is None:
            raise RecommendationBuildError(
                f"No deterministic replay evidence trace for incident {incident_id!r}"
            )
        state = self._runtime.replay.trace_evidence_state(trace)
        try:
            selected_plan = SolutionPlan.model_validate(state["selected_plan"])
            sensitivity = SensitivityReport.model_validate(state["sensitivity_report"])
        except Exception as exc:
            raise RecommendationBuildError(
                f"Evidence trace for {incident_id!r} lacks solver outputs: {exc}"
            ) from exc
        raw_moves = state.get("unlock_moves") or []
        if not isinstance(raw_moves, Sequence) or isinstance(raw_moves, str | bytes):
            raw_moves = []
        moves: list[UnlockMoveEvidence] = []
        for raw in raw_moves:
            if not isinstance(raw, Mapping):
                continue
            try:
                moves.append(UnlockMoveEvidence.model_validate(dict(raw)))
            except ValueError as exc:
                logger.warning(
                    "Ignoring invalid unlock move in trace %s: %s",
                    incident_id,
                    exc,
                )
        verified_moves = [
            move
            for move in moves
            if move.verified
            and move.roi_verified
            and move.citation_verified_independently
            and not move.verification_issues
            and move.net_roi_eur > 0.0
        ]
        if not verified_moves:
            raise RecommendationBuildError(
                f"No solver-verified Unlock Move available for {incident_id!r}"
            )
        primary_move = sorted(
            verified_moves,
            key=lambda move: (
                -move.net_roi_eur,
                move.unlock_id,
                move.pdf_id,
                move.fee_eur,
            ),
        )[0]
        dry_run = state.get("dry_run_diff")
        legal_packet = state.get("legal_notice_packet")
        return _EvidenceBundle(
            trace=trace,
            selected_plan=selected_plan,
            sensitivity=sensitivity,
            unlock_move=primary_move,
            dry_run_diff=dict(dry_run) if isinstance(dry_run, Mapping) else {},
            legal_notice_packet=(
                dict(legal_packet) if isinstance(legal_packet, Mapping) else {}
            ),
            incident_id=incident_id,
            scenario_code=trace.meta.scenario_code,
        )

    def _build_card_for_alert(
        self,
        *,
        alert: WatchdogAlert,
        queue_id: int,
        scan_time: datetime,
        evidence_cache: dict[str, _EvidenceBundle],
    ) -> RecommendationCard:
        # Deterministic headline S1 evidence bundle carries the solver-verified
        # FM Unlock Move (ROI + independent PDF bbox) for every feed/ERP trigger.
        incident_id = WATCHDOG_INCIDENT_BY_SOURCE.get(
            alert.source,
            DEFAULT_WATCHDOG_INCIDENT_ID,
        )
        evidence = evidence_cache.get(incident_id)
        if evidence is None:
            evidence = self._load_evidence(incident_id)
            evidence_cache[incident_id] = evidence
        digest = canonical_json_sha256(
            {
                "queue_id": queue_id,
                "dedupe_key": alert.dedupe_key,
                "incident_id": incident_id,
                "unlock_id": evidence.unlock_move.unlock_id,
            }
        )
        recommendation_id = f"REC-{queue_id:06d}-{digest[:12]}"
        thread_id = f"watchdog-{recommendation_id.lower()}"
        return build_recommendation_card(
            recommendation_id=recommendation_id,
            alert=alert,
            incident_id=incident_id,
            scenario_code=evidence.scenario_code,
            thread_id=thread_id,
            source_branch_id="v1",
            selected_plan=evidence.selected_plan,
            sensitivity=evidence.sensitivity,
            unlock_move=evidence.unlock_move,
            dry_run_diff=evidence.dry_run_diff,
            legal_notice_packet=evidence.legal_notice_packet,
            created_at=scan_time,
        )

    # --- Queue + recommendation reads ------------------------------------
    def list_queue(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> tuple[WatchdogQueueRecord, ...]:
        """List persisted watchdog queue rows newest-first."""
        if status is not None and status not in _QUEUE_STATUSES:
            raise WatchdogValidationError(f"Unknown queue status: {status!r}")
        _validate_limit(limit)
        query = f"SELECT {_QUEUE_COLUMNS} FROM watchdog.queue_items"  # noqa: S608
        params: list[Any] = []
        if status is not None:
            query += " WHERE status = %s"
            params.append(status)
        query += " ORDER BY queue_id DESC LIMIT %s"
        params.append(limit)
        with connect(self._runtime.database_url) as conn:
            rows = conn.execute(query, params).fetchall()
        return tuple(_queue_record_from_row(row) for row in rows)

    def list_recommendations(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> tuple[WatchdogRecommendationRecord, ...]:
        """List persisted recommendation cards newest-first."""
        if status is not None and status not in _RECOMMENDATION_STATUSES:
            raise WatchdogValidationError(f"Unknown recommendation status: {status!r}")
        _validate_limit(limit)
        query = f"SELECT {_RECOMMENDATION_COLUMNS} FROM watchdog.recommendations"  # noqa: S608
        params: list[Any] = []
        if status is not None:
            query += " WHERE status = %s"
            params.append(status)
        query += " ORDER BY created_at DESC, recommendation_id DESC LIMIT %s"
        params.append(limit)
        with connect(self._runtime.database_url) as conn:
            rows = conn.execute(query, params).fetchall()
        return tuple(_recommendation_record_from_row(row) for row in rows)

    def get_recommendation(
        self, recommendation_id: str
    ) -> WatchdogRecommendationRecord:
        """Return one persisted recommendation record or raise LookupError."""
        with connect(self._runtime.database_url) as conn:
            row = conn.execute(
                f"SELECT {_RECOMMENDATION_COLUMNS} FROM watchdog.recommendations "  # noqa: S608
                "WHERE recommendation_id = %s",
                (recommendation_id,),
            ).fetchone()
        if row is None:
            raise RecommendationNotFoundError(
                f"Recommendation {recommendation_id!r} not found"
            )
        return _recommendation_record_from_row(row)

    # --- Operator decisions ----------------------------------------------
    def acquire_approval_lock(
        self,
        recommendation_id: str,
    ) -> psycopg.Connection[Any]:
        """Hold a session advisory lock serializing approval of one card."""
        conn = connect(self._runtime.database_url, autocommit=True)
        try:
            conn.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s, 0))",
                (f"watchdog:approve:{recommendation_id}",),
            )
        except BaseException:
            conn.close()
            raise
        return conn

    def release_approval_lock(
        self,
        conn: psycopg.Connection[Any],
        recommendation_id: str,
    ) -> None:
        """Release the approval advisory lock and close its connection."""
        try:
            conn.execute(
                "SELECT pg_advisory_unlock(hashtextextended(%s, 0))",
                (f"watchdog:approve:{recommendation_id}",),
            )
        except psycopg.Error as exc:  # pragma: no cover - defensive cleanup
            logger.warning("Failed to release approval lock: %s", exc)
        finally:
            conn.close()

    def assert_unlock_available(
        self,
        record: WatchdogRecommendationRecord,
    ) -> None:
        """Reject a second approval of the same incident unlock move."""
        with connect(self._runtime.database_url) as conn:
            conflict = _approved_same_unlock(
                conn,
                incident_id=record.incident_id,
                unlock_id=record.card.action.unlock_id,
                exclude_recommendation_id=record.recommendation_id,
            )
        if conflict is not None:
            raise RecommendationStateError(
                f"Unlock move {record.card.action.unlock_id!r} is already "
                f"approved for incident {record.incident_id!r} by "
                f"recommendation {conflict!r}"
            )

    def mark_approved(
        self,
        recommendation_id: str,
        *,
        actor: str,
        branch_id: str,
        now: datetime | None = None,
    ) -> WatchdogDecisionResult:
        """Persist an APPROVED decision + audit event atomically."""
        actor_clean = _require_text(actor, "actor")
        branch_clean = _require_text(branch_id, "branch_id")
        decided_at = _normalize_utc(now) if now is not None else datetime.now(tz=UTC)
        with connect(self._runtime.database_url) as conn, conn.transaction():
            record = self._lock_pending(conn, recommendation_id)
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (
                    "watchdog:unlock:"
                    f"{record.incident_id}:{record.card.action.unlock_id}",
                ),
            )
            conflict = _approved_same_unlock(
                conn,
                incident_id=record.incident_id,
                unlock_id=record.card.action.unlock_id,
                exclude_recommendation_id=record.recommendation_id,
            )
            if conflict is not None:
                raise RecommendationStateError(
                    f"Unlock move {record.card.action.unlock_id!r} is already "
                    f"approved for incident {record.incident_id!r} by "
                    f"recommendation {conflict!r}"
                )
            audit_id = _record_decision(
                conn,
                record=record,
                status="approved",
                actor=actor_clean,
                reason=None,
                branch_id=branch_clean,
                decided_at=decided_at,
            )
        return WatchdogDecisionResult(
            recommendation_id=record.recommendation_id,
            queue_id=record.queue_id,
            status="approved",
            actor=actor_clean,
            reason=None,
            branch_id=branch_clean,
            decided_at=decided_at,
            card_sha256=record.card_sha256,
            audit_event_id=audit_id,
        )

    def reject_recommendation(
        self,
        recommendation_id: str,
        *,
        actor: str,
        reason: str,
        now: datetime | None = None,
    ) -> WatchdogDecisionResult:
        """Persist a REJECTED decision carrying the traceable operator reason."""
        actor_clean = _require_text(actor, "actor")
        reason_clean = _require_text(reason, "reason")
        decided_at = _normalize_utc(now) if now is not None else datetime.now(tz=UTC)
        with connect(self._runtime.database_url) as conn, conn.transaction():
            record = self._lock_pending(conn, recommendation_id)
            audit_id = _record_decision(
                conn,
                record=record,
                status="rejected",
                actor=actor_clean,
                reason=reason_clean,
                branch_id=None,
                decided_at=decided_at,
            )
        return WatchdogDecisionResult(
            recommendation_id=record.recommendation_id,
            queue_id=record.queue_id,
            status="rejected",
            actor=actor_clean,
            reason=reason_clean,
            branch_id=None,
            decided_at=decided_at,
            card_sha256=record.card_sha256,
            audit_event_id=audit_id,
        )

    def _lock_pending(
        self,
        conn: Any,
        recommendation_id: str,
    ) -> WatchdogRecommendationRecord:
        row = conn.execute(
            f"SELECT {_RECOMMENDATION_COLUMNS} FROM watchdog.recommendations "  # noqa: S608
            "WHERE recommendation_id = %s FOR UPDATE",
            (recommendation_id,),
        ).fetchone()
        if row is None:
            raise RecommendationNotFoundError(
                f"Recommendation {recommendation_id!r} not found"
            )
        record = _recommendation_record_from_row(row)
        if record.status != "pending":
            raise RecommendationStateError(
                f"Recommendation {recommendation_id!r} is already {record.status}"
            )
        return record


def _approved_same_unlock(
    conn: Any,
    *,
    incident_id: str,
    unlock_id: str,
    exclude_recommendation_id: str,
) -> str | None:
    row = conn.execute(
        "SELECT recommendation_id FROM watchdog.recommendations "
        "WHERE status = 'approved' AND incident_id = %s "
        "AND recommendation_id <> %s "
        "AND card_json -> 'action' ->> 'unlock_id' = %s LIMIT 1",
        (incident_id, exclude_recommendation_id, unlock_id),
    ).fetchone()
    return str(row[0]) if row is not None else None


def _validate_limit(limit: int) -> None:
    if not 1 <= limit <= 500:
        raise WatchdogValidationError("limit must be between 1 and 500")


def _require_text(value: str, field_name: str) -> str:
    cleaned = value.strip() if isinstance(value, str) else ""
    if not cleaned:
        raise WatchdogValidationError(f"{field_name} must not be blank")
    return cleaned


def _record_decision(
    conn: Any,
    *,
    record: WatchdogRecommendationRecord,
    status: Literal["approved", "rejected"],
    actor: str,
    reason: str | None,
    branch_id: str | None,
    decided_at: datetime,
) -> int:
    conn.execute(
        """
        UPDATE watchdog.recommendations
        SET status = %s, actor = %s, reason = %s, branch_id = %s,
            updated_at = %s, decided_at = %s
        WHERE recommendation_id = %s
        """,
        (
            status,
            actor,
            reason,
            branch_id,
            decided_at,
            decided_at,
            record.recommendation_id,
        ),
    )
    conn.execute(
        "UPDATE watchdog.queue_items SET status = %s, updated_at = %s "
        "WHERE queue_id = %s",
        (status, decided_at, record.queue_id),
    )
    payload = {
        "recommendation_id": record.recommendation_id,
        "queue_id": record.queue_id,
        "dedupe_key": record.dedupe_key,
        "card_sha256": record.card_sha256,
        "actor": actor,
        "reason": reason,
        "branch_id": branch_id,
        "decided_at": decided_at.isoformat(),
    }
    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    audit_row = conn.execute(
        """
        INSERT INTO audit.events (
            incident_id, thread_id, branch_id, node_name, event_type, actor,
            payload_json
        ) VALUES (%s, %s, %s, 'watchdog', %s, %s, %s::jsonb)
        RETURNING event_id
        """,
        (
            record.incident_id,
            record.thread_id,
            branch_id,
            "watchdog_recommendation_approved"
            if status == "approved"
            else "watchdog_recommendation_rejected",
            actor,
            payload_json,
        ),
    ).fetchone()
    if audit_row is None:
        raise WatchdogServiceError("audit.events insert returned no event_id")
    return int(audit_row[0])


__all__ = [
    "DEFAULT_WATCHDOG_INCIDENT_ID",
    "WATCHDOG_INCIDENT_BY_SOURCE",
    "RecommendationNotFoundError",
    "RecommendationStateError",
    "WatchdogService",
    "WatchdogServiceError",
    "WatchdogValidationError",
    "collect_watchdog_observations",
]
