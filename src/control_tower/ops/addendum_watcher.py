"""Addendum Watcher: ``pdf_folder_watcher`` -> ERP rule diff -> human approval.

The bundled ``pdf_folder_watcher`` plugin detects new or modified contract PDFs
and classifies addenda with persisted digest state. For each new/modified
addendum the watcher extracts the updated commercial terms with PyMuPDF,
compares them against the current ``erp.customers`` rule row, and persists a
deterministic *pending* proposal. **No ERP row is ever mutated by a scan**;
an operator must explicitly approve the proposal, which applies the diff in a
single audited transaction.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, Literal

import psycopg
import pymupdf
from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_tower.db.postgres import connect
from control_tower.plugins.pdf_folder_watcher import (
    DetectedPdf,
    PdfFolderWatcherConfig,
    PdfFolderWatcherPlugin,
    PdfFolderWatchRequest,
)
from control_tower.rag.ingest_pdfs import _records_for_pdf

logger = logging.getLogger(__name__)

_FROZEN = ConfigDict(frozen=True, extra="forbid")
ProposalStatus = Literal["pending", "approved", "rejected"]

_CUSTOMER_COLUMNS = (
    "customer_id",
    "name",
    "sla_penalty_eur_per_hour",
    "stoppage_cliff_eur",
    "stoppage_threshold_hours",
)
_EDITABLE_FIELDS = frozenset(
    {"sla_penalty_eur_per_hour", "stoppage_cliff_eur", "stoppage_threshold_hours"}
)
_MONEY = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
_SLA_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        rf"(?:service\s+level\s+penalty|liquidated\s+damages|sla\s+penalty)"
        rf"[^.]{{0,140}}?{_MONEY}\s*EUR\s*(?:per\s+hour|/\s*h\b|/hour)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:service\s+level\s+penalty|liquidated\s+damages|sla\s+penalty)"
        rf"[^.]{{0,140}}?EUR\s*{_MONEY}\s*(?:per\s+hour|/\s*h\b|/hour)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"penalt(?:y|ies)\s+is\s+{_MONEY}\s*EUR\s*(?:per\s+hour|/\s*h\b|/hour)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_MONEY}\s*EUR\s*(?:per\s+hour|/\s*h\b|/hour)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"EUR\s*{_MONEY}\s*(?:per\s+hour|/\s*h\b|/hour)",
        re.IGNORECASE,
    ),
)
_CLIFF_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        rf"(?:furnace[- ]restart\s+)?(?:stoppage\s+)?cliff\s+of\s+EUR\s*{_MONEY}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"EUR\s*{_MONEY}\s*(?:furnace[- ]restart\s+)?(?:stoppage\s+)?cliff",
        re.IGNORECASE,
    ),
    re.compile(
        rf"cliff\s+of\s+{_MONEY}\s*EUR",
        re.IGNORECASE,
    ),
)
_THRESHOLD_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"(?:stockout|stoppage|cliff)[^.]{0,140}?"
        r"(?:exceeds|beyond|threshold\s+of|after)\s+(\d+)\s*h\b",
        re.IGNORECASE,
    ),
    re.compile(r"exceeds\s+(\d+)\s*h\b", re.IGNORECASE),
    re.compile(r"stoppage\s+threshold\s+of\s+(\d+)\s*h\b", re.IGNORECASE),
)
_CUST_ID_RE: Final[re.Pattern[str]] = re.compile(r"\b(CUST-[A-Z0-9-]+)\b")
_PDF_ID_RE: Final[re.Pattern[str]] = re.compile(r"\b(CTR-[A-Z0-9-]+)\b")
_FILENAME_ADDENDUM_RE: Final[re.Pattern[str]] = re.compile(
    r"^CTR-([A-Z0-9-]+?)(?:-\d{4})?-ADD(?:ENDUM)?(?:\.pdf)?$",
    re.IGNORECASE,
)


class AddendumWatcherError(RuntimeError):
    """Base error for Addendum Watcher failures."""


class AddendumValidationError(ValueError):
    """Raised for invalid watcher input such as a folder outside the inbox."""


class ProposalNotFoundError(LookupError):
    """Raised when an addendum proposal id does not exist."""


class ProposalStateError(ValueError):
    """Raised when an addendum proposal has already been decided."""


class ProposalStaleError(ProposalStateError):
    """Raised when erp.* changed since the proposal was scanned."""


class RuleChange(BaseModel):
    """One proposed ``erp.customers`` field change backed by a PDF clause."""

    model_config = _FROZEN

    table: Literal["erp.customers"] = "erp.customers"
    entity_id: str = Field(min_length=1)
    field: Literal[
        "sla_penalty_eur_per_hour",
        "stoppage_cliff_eur",
        "stoppage_threshold_hours",
    ]
    current_value: float | int | None
    proposed_value: float | int
    citation: dict[str, Any] | None = None


class AddendumProposal(BaseModel):
    """Persisted pending/approved/rejected addendum rule diff proposal."""

    model_config = _FROZEN

    proposal_id: str
    source_filename: str
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pdf_id: str
    entity_id: str
    entity_name: str = ""
    status: ProposalStatus = "pending"
    proposed_diff: tuple[RuleChange, ...] = ()
    diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    current_erp: dict[str, Any] = Field(default_factory=dict)
    proposed_erp: dict[str, Any] = Field(default_factory=dict)
    citations: tuple[dict[str, Any], ...] = ()
    scan_action: Literal["new", "modified"] = "new"
    actor: str | None = None
    reason: str | None = None
    created_at: datetime
    decided_at: datetime | None = None
    applied_at: datetime | None = None

    @field_validator("created_at", "decided_at", "applied_at")
    @classmethod
    def _ensure_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class AddendumScanResult(BaseModel):
    """Result of one ``pdf_folder_watcher`` scan and proposal generation."""

    model_config = _FROZEN

    plugin: str = "pdf_folder_watcher"
    folder: str
    scanned_pdfs: int = Field(ge=0)
    detected_addenda: int = Field(ge=0)
    new_addenda: int = Field(ge=0)
    modified_addenda: int = Field(ge=0)
    proposals_created: int = Field(ge=0)
    skipped_unchanged: int = Field(ge=0)
    skipped_no_rule_change: int = Field(ge=0)
    proposals: tuple[AddendumProposal, ...] = ()
    errors: tuple[str, ...] = ()


class AddendumDecisionResult(BaseModel):
    """Outcome of approving or rejecting one addendum proposal."""

    model_config = _FROZEN

    proposal_id: str
    status: Literal["approved", "rejected"]
    actor: str
    reason: str = ""
    applied_rows: int = Field(default=0, ge=0)
    applied_fields: tuple[str, ...] = ()
    audit_event_id: int | None = Field(default=None, ge=1)
    proposal: AddendumProposal


class AddendumScanRequest(BaseModel):
    """Optional inbox-relative folder for ``POST /ops/addendum-watcher/scan``."""

    model_config = ConfigDict(extra="forbid")

    folder: str | None = None


class AddendumDecisionRequest(BaseModel):
    """Human approval/rejection payload for a pending addendum proposal."""

    model_config = ConfigDict(extra="forbid")

    actor: str = Field(default="operator", min_length=1, max_length=120)
    reason: str = Field(default="", max_length=1000)

    @field_validator("actor")
    @classmethod
    def _strip_actor(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("actor must not be blank")
        return cleaned


class AddendumProposalListResponse(BaseModel):
    """Proposal list response envelope."""

    model_config = _FROZEN

    count: int = Field(ge=0)
    proposals: tuple[AddendumProposal, ...] = ()


def _parse_number(raw: str) -> float:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation as exc:
        raise AddendumValidationError(f"Invalid numeric value {raw!r}") from exc
    if not value.is_finite():
        raise AddendumValidationError(f"Non-finite numeric value {raw!r}")
    return float(value)


def _first_number(text: str, patterns: Sequence[re.Pattern[str]]) -> float | None:
    for pattern in patterns:
        match = pattern.search(text)
        if match is not None:
            return _parse_number(match.group(1))
    return None


def _first_int(text: str, patterns: Sequence[re.Pattern[str]]) -> int | None:
    for pattern in patterns:
        match = pattern.search(text)
        if match is not None:
            return int(match.group(1))
    return None


def _extract_pdf_text(path: Path) -> tuple[str, dict[str, str]]:
    with pymupdf.open(path) as doc:  # type: ignore[no-untyped-call]
        metadata = doc.metadata or {}
        pages = [page.get_text("text") for page in doc]
    return "\n".join(pages), {str(key): str(value) for key, value in metadata.items()}


def _extract_rule_changes(
    *,
    text: str,
    entity_id: str,
    current: Mapping[str, Any],
    citations: Sequence[Mapping[str, Any]],
) -> list[RuleChange]:
    sla = _first_number(text, _SLA_PATTERNS)
    cliff = _first_number(text, _CLIFF_PATTERNS)
    threshold = _first_int(text, _THRESHOLD_PATTERNS)
    parsed: dict[str, float | int] = {}
    if sla is not None:
        parsed["sla_penalty_eur_per_hour"] = round(sla, 2)
    if cliff is not None:
        parsed["stoppage_cliff_eur"] = round(cliff, 2)
    if threshold is not None:
        parsed["stoppage_threshold_hours"] = int(threshold)
    if not parsed:
        return []
    matching_citation = _citation_for_rules(citations)
    changes: list[RuleChange] = []
    for field_name in (
        "sla_penalty_eur_per_hour",
        "stoppage_cliff_eur",
        "stoppage_threshold_hours",
    ):
        if field_name not in parsed:
            continue
        proposed = parsed[field_name]
        raw_current = current.get(field_name)
        if raw_current is None:
            current_value: float | int | None = None
        elif field_name == "stoppage_threshold_hours":
            current_value = int(raw_current)
        else:
            current_value = float(raw_current)
        if (
            current_value is not None
            and abs(float(current_value) - float(proposed)) < 1e-9
        ):
            continue
        changes.append(
            RuleChange(
                entity_id=entity_id,
                field=field_name,
                current_value=current_value,
                proposed_value=proposed,
                citation=dict(matching_citation) if matching_citation else None,
            )
        )
    return changes


def _citation_for_rules(
    citations: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    for citation in citations:
        content = str(citation.get("verbatim_quote") or "").lower()
        if (
            "cliff" in content
            or "liquidated damages" in content
            or "penalty" in content
        ):
            return citation
    return citations[0] if citations else None


def _extract_citations(path: Path, pdf_id: str, entity_id: str) -> list[dict[str, Any]]:
    try:
        records = _records_for_pdf(path, {})
    except Exception as exc:
        logger.debug("Addendum clause extraction fallback for %s: %s", path, exc)
        return []
    citations: list[dict[str, Any]] = []
    for record in records:
        citations.append(
            {
                "pdf_id": pdf_id,
                "doc_type": "ADDENDUM",
                "entity_id": entity_id,
                "clause_id": record.clause_id,
                "page_number": record.page_number,
                "bbox_json": list(record.bbox_json),
                "verbatim_quote": record.content,
            }
        )
    return citations


def _canonical_sha256(payload: Any) -> str:
    rendered = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _row_to_proposal(row: Sequence[Any]) -> AddendumProposal:
    diff_value = row[7]
    raw_diff: Sequence[Any] = (
        diff_value
        if isinstance(diff_value, Sequence) and not isinstance(diff_value, str | bytes)
        else ()
    )
    raw_current = row[9] if isinstance(row[9], Mapping) else {}
    raw_proposed = row[10] if isinstance(row[10], Mapping) else {}
    raw_citations = row[11] if isinstance(row[11], Sequence) else []
    raw_citations = (
        [dict(item) for item in raw_citations if isinstance(item, Mapping)]
        if not isinstance(raw_citations, str | bytes)
        else []
    )
    return AddendumProposal(
        proposal_id=str(row[0]),
        source_filename=str(row[1]),
        source_sha256=str(row[2]),
        pdf_id=str(row[3]),
        entity_id=str(row[4]),
        entity_name=str(row[5]),
        status=str(row[6]),  # type: ignore[arg-type]
        proposed_diff=tuple(
            RuleChange.model_validate(item)
            for item in raw_diff
            if isinstance(item, Mapping)
        ),
        diff_sha256=str(row[8]),
        current_erp=dict(raw_current),
        proposed_erp=dict(raw_proposed) if isinstance(raw_proposed, Mapping) else {},
        citations=tuple(raw_citations),
        scan_action=str(row[12]),  # type: ignore[arg-type]
        actor=str(row[13]) if row[13] is not None else None,
        reason=str(row[14]) if row[14] is not None else None,
        created_at=row[15],
        decided_at=row[16],
        applied_at=row[17],
    )


_PROPOSAL_COLUMNS = (
    "proposal_id, source_filename, source_sha256, pdf_id, entity_id, "
    "entity_name, status, proposed_diff_json, diff_sha256, current_erp_json, "
    "proposed_erp_json, citations_json, scan_action, actor, reason, "
    "created_at, decided_at, applied_at"
)


class AddendumWatcherService:
    """Scan watched folders, propose ERP rule diffs and apply them on approval."""

    def __init__(
        self,
        *,
        database_url: str,
        watch_dir: Path,
        state_file: Path,
        plugin: PdfFolderWatcherPlugin | None = None,
    ) -> None:
        """Bind the service to its inbox, state file and PostgreSQL URL."""
        self.database_url = database_url
        self.watch_dir = watch_dir
        self.state_file = state_file
        self.plugin = plugin if plugin is not None else PdfFolderWatcherPlugin()

    def resolve_folder(self, folder: str | None = None) -> Path:
        """Resolve an inbox-relative scan folder and reject path escapes."""
        root = self.watch_dir.expanduser().resolve()
        if folder is None or not folder.strip():
            target = root
        else:
            candidate = Path(folder.strip()).expanduser()
            target = (
                candidate.resolve()
                if candidate.is_absolute()
                else (root / candidate).resolve()
            )
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise AddendumValidationError(
                f"folder must live inside addendum watch inbox {root}"
            ) from exc
        return target

    def scan(self, folder: str | None = None) -> AddendumScanResult:
        """Scan the inbox with ``pdf_folder_watcher`` and persist proposals."""
        target = self.resolve_folder(folder)
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
        config = PdfFolderWatcherConfig(
            extensions=(".pdf",),
            recursive=False,
            state_file=self.state_file.expanduser(),
        )
        watch_result = self.plugin.execute(
            PdfFolderWatchRequest(folder=target, state_file=config.state_file),
            config=config,
        )
        detected = tuple(
            item for item in watch_result.detected if isinstance(item, DetectedPdf)
        )
        addenda = [item for item in detected if item.is_addendum]
        errors = list(watch_result.errors)
        proposals_created = 0
        skipped_unchanged = sum(1 for item in detected if item.status == "unchanged")
        skipped_no_rule_change = 0
        created_proposals: list[AddendumProposal] = []
        with connect(self.database_url) as conn:
            customers = self._load_customers(conn)
            for item in addenda:
                if item.status == "unchanged":
                    continue
                pdf_path = target / item.relative_path
                try:
                    # Savepoint per addendum so one failed INSERT cannot abort
                    # the shared transaction and discard later proposals.
                    with conn.transaction():
                        proposal, created, reason = self._process_addendum(
                            conn,
                            pdf_path=pdf_path,
                            item=item,
                            customers=customers,
                        )
                except Exception as exc:
                    errors.append(f"{item.relative_path}: {exc}")
                    continue
                if proposal is None:
                    if reason == "no_rule_change":
                        skipped_no_rule_change += 1
                    continue
                if created:
                    proposals_created += 1
                    created_proposals.append(proposal)
                else:
                    skipped_unchanged += 1
            conn.commit()
        return AddendumScanResult(
            folder=str(target),
            scanned_pdfs=len(detected),
            detected_addenda=len(addenda),
            new_addenda=sum(1 for item in addenda if item.status == "new"),
            modified_addenda=sum(1 for item in addenda if item.status == "modified"),
            proposals_created=proposals_created,
            skipped_unchanged=skipped_unchanged,
            skipped_no_rule_change=skipped_no_rule_change,
            proposals=tuple(created_proposals),
            errors=tuple(errors),
        )

    def _load_customers(
        self,
        conn: psycopg.Connection[Any],
    ) -> dict[str, dict[str, Any]]:
        rows = conn.execute(
            "SELECT customer_id, name, sla_penalty_eur_per_hour, "
            "stoppage_cliff_eur, stoppage_threshold_hours "
            "FROM erp.customers ORDER BY customer_id"
        ).fetchall()
        return {
            str(row[0]): {
                "customer_id": str(row[0]),
                "name": str(row[1]),
                "sla_penalty_eur_per_hour": float(row[2]),
                "stoppage_cliff_eur": float(row[3]),
                "stoppage_threshold_hours": int(row[4]),
            }
            for row in rows
        }

    def _process_addendum(
        self,
        conn: psycopg.Connection[Any],
        *,
        pdf_path: Path,
        item: DetectedPdf,
        customers: Mapping[str, Mapping[str, Any]],
    ) -> tuple[AddendumProposal | None, bool, str]:
        text, metadata = _extract_pdf_text(pdf_path)
        subject = metadata.get("subject", "")
        pdf_id = self._resolve_pdf_id(pdf_path, text, subject)
        entity_id = self._resolve_entity(
            pdf_path=pdf_path,
            pdf_id=pdf_id,
            text=text,
            customers=customers,
        )
        if entity_id is None:
            raise AddendumValidationError(
                f"cannot resolve erp.customers entity for {item.filename}"
            )
        current = dict(customers[entity_id])
        citations = _extract_citations(pdf_path, pdf_id, entity_id)
        changes = _extract_rule_changes(
            text=text,
            entity_id=entity_id,
            current=current,
            citations=citations,
        )
        if not changes:
            return None, False, "no_rule_change"
        proposed = dict(current)
        proposed_erp_updates: dict[str, float | int] = {}
        for change in changes:
            proposed[change.field] = change.proposed_value
            proposed_erp_updates[change.field] = change.proposed_value
        diff_payload = [change.model_dump(mode="json") for change in changes]
        diff_sha = _canonical_sha256(
            {
                "source_sha256": item.sha256,
                "entity_id": entity_id,
                "changes": [
                    {
                        "field": change.field,
                        "current": change.current_value,
                        "proposed": change.proposed_value,
                    }
                    for change in changes
                ],
            }
        )
        proposal_id = (
            "ADD-"
            + _canonical_sha256(
                {
                    "source_filename": item.filename,
                    "source_sha256": item.sha256,
                    "entity_id": entity_id,
                    "diff_sha256": diff_sha,
                }
            )[:24]
        )
        inserted = conn.execute(
            """
            INSERT INTO ops.addendum_proposals (
                proposal_id, source_filename, source_sha256, pdf_id, entity_id,
                entity_name, status, proposed_diff_json, diff_sha256,
                current_erp_json, proposed_erp_json, citations_json, scan_action
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, 'pending', %s::jsonb, %s,
                %s::jsonb, %s::jsonb, %s::jsonb, %s
            )
            ON CONFLICT (source_filename, source_sha256, entity_id) DO NOTHING
            RETURNING proposal_id
            """,
            (
                proposal_id,
                item.filename,
                item.sha256,
                pdf_id,
                entity_id,
                str(current.get("name") or ""),
                json.dumps(diff_payload, ensure_ascii=False, sort_keys=True),
                diff_sha,
                json.dumps(current, ensure_ascii=False, sort_keys=True),
                json.dumps(proposed_erp_updates, ensure_ascii=False, sort_keys=True),
                json.dumps(citations, ensure_ascii=False, sort_keys=True),
                item.status,
            ),
        ).fetchone()
        if inserted is None:
            return None, False, "existing_proposal"
        proposal = self.get_proposal(str(inserted[0]), conn=conn)
        return proposal, True, "created"

    @staticmethod
    def _resolve_pdf_id(path: Path, text: str, subject: str) -> str:
        for candidate in (subject, text[:1500]):
            match = _PDF_ID_RE.search(candidate)
            if match is not None:
                return match.group(1)
        return path.stem

    @staticmethod
    def _resolve_entity(
        *,
        pdf_path: Path,
        pdf_id: str,
        text: str,
        customers: Mapping[str, Mapping[str, Any]],
    ) -> str | None:
        for candidate in (text[:4000], pdf_id, pdf_path.name):
            for match in _CUST_ID_RE.finditer(candidate):
                entity_id = match.group(1)
                if entity_id in customers:
                    return entity_id
        for source in (pdf_id, pdf_path.name):
            filename_match = _FILENAME_ADDENDUM_RE.match(source)
            key = (
                filename_match.group(1)
                if filename_match is not None
                else source.removesuffix(".pdf")
            )
            key = key.removesuffix("-ADD")
            for suffix in ("", "-2026"):
                candidate = f"CUST-{key.upper()}"
                if candidate in customers:
                    return candidate
                if key.upper().endswith(suffix) and suffix:
                    trimmed = key[: -len(suffix)]
                    candidate = f"CUST-{trimmed.upper()}"
                    if candidate in customers:
                        return candidate
        haystack = text.casefold()
        matches = [
            (len(str(row["name"])), customer_id)
            for customer_id, row in customers.items()
            if len(str(row["name"])) >= 4 and str(row["name"]).casefold() in haystack
        ]
        if matches:
            matches.sort(reverse=True)
            return matches[0][1]
        return None

    def get_proposal(
        self,
        proposal_id: str,
        *,
        conn: psycopg.Connection[Any] | None = None,
    ) -> AddendumProposal:
        """Return one proposal by id or raise :class:`ProposalNotFoundError`."""
        owns_conn = conn is None
        connection = conn if conn is not None else connect(self.database_url)
        try:
            query = (
                f"SELECT {_PROPOSAL_COLUMNS} FROM ops.addendum_proposals "  # noqa: S608
                "WHERE proposal_id = %s"
            )
            row = connection.execute(query, (proposal_id,)).fetchone()
            if row is None:
                raise ProposalNotFoundError(f"Unknown addendum proposal: {proposal_id}")
            return _row_to_proposal(row)
        finally:
            if owns_conn:
                connection.close()

    def list_proposals(
        self,
        *,
        status: ProposalStatus | None = None,
        limit: int = 100,
    ) -> tuple[AddendumProposal, ...]:
        """List persisted proposals newest-first, optionally filtered by status."""
        resolved_limit = max(1, min(int(limit), 500))
        params: list[Any] = []
        where = ""
        if status is not None:
            if status not in {"pending", "approved", "rejected"}:
                raise AddendumValidationError(f"Unknown proposal status: {status!r}")
            where = " WHERE status = %s"
            params.append(status)
        params.append(resolved_limit)
        with connect(self.database_url) as conn:
            query = (
                f"SELECT {_PROPOSAL_COLUMNS} FROM ops.addendum_proposals{where} "  # noqa: S608
                "ORDER BY created_at DESC, proposal_id DESC LIMIT %s"
            )
            rows = conn.execute(query, params).fetchall()
        return tuple(_row_to_proposal(row) for row in rows)

    def approve_proposal(
        self,
        proposal_id: str,
        *,
        actor: str,
        reason: str = "",
    ) -> AddendumDecisionResult:
        """Apply a pending proposal diff to ``erp.customers`` in one transaction."""
        resolved_actor = actor.strip()
        if not resolved_actor:
            raise AddendumValidationError("actor must not be blank")
        with connect(self.database_url) as conn, conn.transaction():
            query = (
                f"SELECT {_PROPOSAL_COLUMNS} FROM ops.addendum_proposals "  # noqa: S608
                "WHERE proposal_id = %s FOR UPDATE"
            )
            row = conn.execute(query, (proposal_id,)).fetchone()
            if row is None:
                raise ProposalNotFoundError(f"Unknown addendum proposal: {proposal_id}")
            proposal = _row_to_proposal(row)
            if proposal.status != "pending":
                raise ProposalStateError(
                    f"Proposal {proposal_id!r} is already {proposal.status}"
                )
            current_row = conn.execute(
                "SELECT sla_penalty_eur_per_hour, stoppage_cliff_eur, "
                "stoppage_threshold_hours FROM erp.customers "
                "WHERE customer_id = %s FOR UPDATE",
                (proposal.entity_id,),
            ).fetchone()
            if current_row is None:
                raise AddendumValidationError(
                    f"erp.customers row {proposal.entity_id!r} no longer exists"
                )
            current_values = {
                "sla_penalty_eur_per_hour": float(current_row[0]),
                "stoppage_cliff_eur": float(current_row[1]),
                "stoppage_threshold_hours": int(current_row[2]),
            }
            stale_fields: list[str] = []
            for field_name in (
                "sla_penalty_eur_per_hour",
                "stoppage_cliff_eur",
                "stoppage_threshold_hours",
            ):
                if field_name not in proposal.current_erp:
                    continue
                snapshot_raw = proposal.current_erp.get(field_name)
                if snapshot_raw is None:
                    continue
                current_value = current_values[field_name]
                if field_name == "stoppage_threshold_hours":
                    matches = int(float(snapshot_raw)) == int(current_value)
                else:
                    matches = abs(float(snapshot_raw) - float(current_value)) < 1e-6
                if not matches:
                    stale_fields.append(
                        f"{field_name}: snapshot={snapshot_raw!r} "
                        f"current={current_value!r}"
                    )
            if stale_fields:
                raise ProposalStaleError(
                    f"Proposal {proposal_id!r} is stale for "
                    f"{proposal.entity_id!r} ({'; '.join(stale_fields)}); "
                    "rescan the addendum inbox and review the new proposal"
                )
            updates: dict[str, float | int] = {}
            for change in proposal.proposed_diff:
                if change.entity_id != proposal.entity_id:
                    raise AddendumValidationError(
                        "proposal diff entity does not match proposal entity"
                    )
                if change.field not in _EDITABLE_FIELDS:
                    raise AddendumValidationError(
                        f"field {change.field!r} is not editable by Addendum Watcher"
                    )
                if change.field == "stoppage_threshold_hours":
                    if int(change.proposed_value) <= 0:
                        raise AddendumValidationError(
                            "stoppage_threshold_hours must be > 0"
                        )
                    updates[change.field] = int(change.proposed_value)
                else:
                    if float(change.proposed_value) < 0:
                        raise AddendumValidationError(f"{change.field} must be >= 0")
                    updates[change.field] = round(float(change.proposed_value), 2)
            if not updates:
                raise AddendumValidationError("proposal has no rule changes to apply")
            set_clause = ", ".join(f"{field} = %s" for field in sorted(updates))
            params: list[Any] = [updates[field] for field in sorted(updates)]
            params.append(proposal.entity_id)
            update_sql = (
                f"UPDATE erp.customers SET {set_clause}, updated_at = now() "  # noqa: S608
                "WHERE customer_id = %s"
            )
            cursor = conn.execute(update_sql, params)
            applied_rows = max(int(cursor.rowcount), 0)
            if applied_rows != 1:
                raise AddendumValidationError(
                    f"Expected to update one erp.customers row for "
                    f"{proposal.entity_id!r}, updated {applied_rows}"
                )
            now = datetime.now(tz=UTC)
            conn.execute(
                "UPDATE ops.addendum_proposals "
                "SET status = 'approved', actor = %s, reason = %s, "
                "decided_at = %s, applied_at = %s WHERE proposal_id = %s",
                (resolved_actor, reason, now, now, proposal_id),
            )
            audit_row = conn.execute(
                "INSERT INTO audit.events "
                "(incident_id, thread_id, branch_id, node_name, event_type, actor, "
                "payload_json) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) "
                "RETURNING event_id",
                (
                    f"addendum:{proposal_id}",
                    proposal_id,
                    "addendum-watcher",
                    "addendum_watcher",
                    "ADDENDUM_RULE_APPROVED",
                    resolved_actor,
                    json.dumps(
                        {
                            "proposal_id": proposal_id,
                            "entity_id": proposal.entity_id,
                            "applied_fields": sorted(updates),
                            "diff_sha256": proposal.diff_sha256,
                            "source_sha256": proposal.source_sha256,
                            "reason": reason,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                ),
            ).fetchone()
        updated = self.get_proposal(proposal_id)
        return AddendumDecisionResult(
            proposal_id=proposal_id,
            status="approved",
            actor=resolved_actor,
            reason=reason,
            applied_rows=applied_rows,
            applied_fields=tuple(sorted(updates)),
            audit_event_id=int(audit_row[0]) if audit_row is not None else None,
            proposal=updated,
        )

    def reject_proposal(
        self,
        proposal_id: str,
        *,
        actor: str,
        reason: str = "",
    ) -> AddendumDecisionResult:
        """Reject a pending proposal without mutating ``erp.*``."""
        resolved_actor = actor.strip()
        if not resolved_actor:
            raise AddendumValidationError("actor must not be blank")
        with connect(self.database_url) as conn, conn.transaction():
            query = (
                f"SELECT {_PROPOSAL_COLUMNS} FROM ops.addendum_proposals "  # noqa: S608
                "WHERE proposal_id = %s FOR UPDATE"
            )
            row = conn.execute(query, (proposal_id,)).fetchone()
            if row is None:
                raise ProposalNotFoundError(f"Unknown addendum proposal: {proposal_id}")
            proposal = _row_to_proposal(row)
            if proposal.status != "pending":
                raise ProposalStateError(
                    f"Proposal {proposal_id!r} is already {proposal.status}"
                )
            now = datetime.now(tz=UTC)
            conn.execute(
                "UPDATE ops.addendum_proposals "
                "SET status = 'rejected', actor = %s, reason = %s, decided_at = %s "
                "WHERE proposal_id = %s",
                (resolved_actor, reason, now, proposal_id),
            )
            audit_row = conn.execute(
                "INSERT INTO audit.events "
                "(incident_id, thread_id, branch_id, node_name, event_type, actor, "
                "payload_json) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) "
                "RETURNING event_id",
                (
                    f"addendum:{proposal_id}",
                    proposal_id,
                    "addendum-watcher",
                    "addendum_watcher",
                    "ADDENDUM_RULE_REJECTED",
                    resolved_actor,
                    json.dumps(
                        {
                            "proposal_id": proposal_id,
                            "entity_id": proposal.entity_id,
                            "diff_sha256": proposal.diff_sha256,
                            "reason": reason,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                ),
            ).fetchone()
        updated = self.get_proposal(proposal_id)
        return AddendumDecisionResult(
            proposal_id=proposal_id,
            status="rejected",
            actor=resolved_actor,
            reason=reason,
            proposal=updated,
            audit_event_id=int(audit_row[0]) if audit_row is not None else None,
        )


__all__ = [
    "AddendumDecisionRequest",
    "AddendumDecisionResult",
    "AddendumProposal",
    "AddendumProposalListResponse",
    "AddendumScanRequest",
    "AddendumScanResult",
    "AddendumValidationError",
    "AddendumWatcherError",
    "AddendumWatcherService",
    "ProposalNotFoundError",
    "ProposalStaleError",
    "ProposalStateError",
    "RuleChange",
]
