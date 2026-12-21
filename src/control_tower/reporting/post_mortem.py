"""Deterministic ReportLab post-mortem PDFs signed from ledger hashes (D23, D25).

The post-mortem is a pure 0-EUR artifact: no LLM, no wall-clock timestamp and no
randomness. Its visible content is serialized canonically to derive a
``content_sha256``, the ``erp.execution_ledger`` rows derive a deterministic
``ledger_signature``, and both feed a final SHA-256 ``signature`` embedded in
the PDF text and response headers. Building the same content twice yields
byte-identical PDFs (ReportLab ``invariant=1``).
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import datetime
from typing import Any
from xml.sax.saxutils import escape

import pymupdf
from pydantic import BaseModel, ConfigDict, Field, field_validator
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    XPreformatted,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_SIGNATURE_PREFIX = "postmortem-v1"
_HEX_RE = re.compile(r"([0-9a-f](?:\s*[0-9a-f]){63})")
_FIELD_PATTERNS: dict[str, re.Pattern[str]] = {
    "signature": re.compile(r"Post-Mortem-Signature:\s*([0-9a-f\s]{64,})"),
    "content_sha256": re.compile(r"Content-SHA256:\s*([0-9a-f\s]{64,})"),
    "ledger_signature": re.compile(r"Ledger-Signature:\s*([0-9a-f\s]{64,})"),
}


def _validate_printable(value: str) -> str:
    """Reject control characters that cannot be safely rendered in a PDF."""
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("post-mortem text fields must not contain control chars")
    return value


class PostMortemLedgerEntry(BaseModel):
    """One immutable ``erp.execution_ledger`` receipt included in the PDF."""

    model_config = _FROZEN

    idempotency_key: str = Field(min_length=1)
    incident_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    selected_plan: str = Field(min_length=1)
    diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    legal_notice_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rows_affected: int = Field(ge=0)
    executed_by: str = Field(min_length=1)
    executed_at: datetime

    @field_validator(
        "idempotency_key",
        "incident_id",
        "thread_id",
        "branch_id",
        "selected_plan",
        "executed_by",
    )
    @classmethod
    def _printable(cls, value: str) -> str:
        return _validate_printable(value)


class PostMortemBranch(BaseModel):
    """Branch lineage summary included in the post-mortem."""

    model_config = _FROZEN

    branch_id: str = Field(min_length=1)
    parent_branch_id: str | None = None
    branch_kind: str = ""
    status: str | None = None
    total_cost_eur: float | None = None
    total_delay_hours: float | None = None
    total_co2_t: float | None = None
    sql_executions: int = Field(default=0, ge=0)
    rag_executions: int = Field(default=0, ge=0)


class PostMortemCitation(BaseModel):
    """Verbatim bbox-grounded contract citation included in the PDF."""

    model_config = _FROZEN

    pdf_id: str = Field(min_length=1)
    clause_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    verbatim_quote: str = Field(min_length=1)
    bbox_json: tuple[float, float, float, float] | None = None


class PostMortemTelemetryProof(BaseModel):
    """Telemetry feed provenance hash included in the PDF."""

    model_config = _FROZEN

    feed: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("feed")
    @classmethod
    def _printable_feed(cls, value: str) -> str:
        return _validate_printable(value)


class PostMortemContent(BaseModel):
    """Canonical content hashed and rendered into the signed PDF."""

    model_config = _FROZEN

    schema_version: str = "1.0"
    incident_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    selected_plan: str = Field(min_length=1)
    title: str = "Control Tower Operational Post-Mortem"
    ledger_entries: tuple[PostMortemLedgerEntry, ...] = ()
    branches: tuple[PostMortemBranch, ...] = ()
    citations: tuple[PostMortemCitation, ...] = ()
    telemetry_proofs: tuple[PostMortemTelemetryProof, ...] = ()
    plan_metrics: dict[str, Any] = Field(default_factory=dict)
    decision: dict[str, Any] = Field(default_factory=dict)
    deterministic: bool = True
    cost_eur: float = Field(default=0.0, ge=0.0)


class PostMortemPdfBundle(BaseModel):
    """Signed PDF artifact plus hashes surfaced in HTTP headers."""

    model_config = _FROZEN

    pdf_bytes: bytes
    pdf_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    ledger_signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    cost_eur: float = 0.0


class PostMortemVerification(BaseModel):
    """Result of re-opening a post-mortem PDF and re-deriving its signature."""

    model_config = _FROZEN

    valid: bool
    issues: tuple[str, ...] = ()
    pdf_sha256: str | None = None
    content_sha256: str | None = None
    ledger_signature: str | None = None
    signature: str | None = None


def _canonical_json(payload: Any) -> str:
    return json.dumps(
        payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_ledger_signature(
    entries: tuple[PostMortemLedgerEntry, ...] | list[PostMortemLedgerEntry],
) -> str:
    """Return the deterministic SHA-256 digest of canonical ledger receipts."""
    ordered = sorted(entries, key=lambda item: item.idempotency_key)
    payload = [
        {
            "idempotency_key": item.idempotency_key,
            "incident_id": item.incident_id,
            "thread_id": item.thread_id,
            "branch_id": item.branch_id,
            "selected_plan": item.selected_plan,
            "diff_sha256": item.diff_sha256,
            "legal_notice_sha256": item.legal_notice_sha256,
            "rows_affected": item.rows_affected,
            "executed_by": item.executed_by,
            "executed_at": item.executed_at.isoformat(),
        }
        for item in ordered
    ]
    return _sha256_text(_canonical_json(payload))


def _compute_signature(content_sha256: str, ledger_signature: str) -> str:
    return _sha256_text(f"{_SIGNATURE_PREFIX}|{content_sha256}|{ledger_signature}")


def _styles() -> dict[str, ParagraphStyle]:
    return {
        "title": ParagraphStyle(
            "PostMortemTitle",
            fontName="Helvetica-Bold",
            fontSize=16,
            leading=20,
        ),
        "heading": ParagraphStyle(
            "PostMortemHeading",
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=14,
            spaceBefore=8,
            spaceAfter=3,
        ),
        "body": ParagraphStyle(
            "PostMortemBody",
            fontName="Helvetica",
            fontSize=9,
            leading=12,
        ),
        "mono": ParagraphStyle(
            "PostMortemMono",
            fontName="Courier",
            fontSize=8,
            leading=10,
        ),
    }


def _paragraph(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(text), style)


def _mono(text: str, style: ParagraphStyle) -> XPreformatted:
    return XPreformatted(escape(text), style)


def _render_pdf(
    content: PostMortemContent,
    *,
    content_sha256: str,
    ledger_signature: str,
    signature: str,
) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Post-Mortem {content.incident_id} {content.branch_id}",
        author="Control Tower Deterministic Reporting",
        subject=f"Signed post-mortem {content.incident_id}",
        creator="control_tower.reporting.post_mortem",
        invariant=1,
    )
    styles = _styles()
    story: list[Any] = [
        _paragraph(content.title, styles["title"]),
        _paragraph(
            f"Incident {content.incident_id} | Thread {content.thread_id} | "
            f"Branch {content.branch_id} | Plan {content.selected_plan}",
            styles["body"],
        ),
        _paragraph(
            f"Deterministic={content.deterministic} | "
            f"Cost-EUR={content.cost_eur:.2f} | "
            f"Schema-Version={content.schema_version}",
            styles["body"],
        ),
        Spacer(1, 4 * mm),
        _mono(
            "\n".join(
                [
                    f"Post-Mortem-Signature: {signature}",
                    f"Content-SHA256: {content_sha256}",
                    f"Ledger-Signature: {ledger_signature}",
                ]
            ),
            styles["mono"],
        ),
        _paragraph("Ledger receipts", styles["heading"]),
    ]
    for entry in content.ledger_entries:
        story.append(
            _mono(
                "\n".join(
                    [
                        f"Idempotency-Key: {entry.idempotency_key}",
                        f"Branch: {entry.branch_id} | Plan: {entry.selected_plan}",
                        f"Diff-SHA256: {entry.diff_sha256}",
                        f"Legal-Notice-SHA256: {entry.legal_notice_sha256}",
                        f"Rows-Affected: {entry.rows_affected} | "
                        f"Executed-By: {entry.executed_by}",
                        f"Executed-At: {entry.executed_at.isoformat()}",
                    ]
                ),
                styles["mono"],
            )
        )
        story.append(Spacer(1, 2 * mm))
    if not content.ledger_entries:
        story.append(_paragraph("No ledger receipts attached.", styles["body"]))

    if content.plan_metrics:
        story.append(_paragraph("Selected plan metrics", styles["heading"]))
        story.append(
            _paragraph(
                _canonical_json(content.plan_metrics),
                styles["body"],
            )
        )
    if content.branches:
        story.append(_paragraph("Branch lineage", styles["heading"]))
        for branch in content.branches:
            story.append(
                _paragraph(
                    f"{branch.branch_id} <- {branch.parent_branch_id or 'root'} "
                    f"({branch.branch_kind}) status={branch.status} "
                    f"cost={branch.total_cost_eur} delay={branch.total_delay_hours} "
                    f"co2={branch.total_co2_t} sql={branch.sql_executions} "
                    f"rag={branch.rag_executions}",
                    styles["body"],
                )
            )
    if content.citations:
        story.append(_paragraph("Contract citations", styles["heading"]))
        for citation in content.citations:
            story.append(
                _paragraph(
                    f"{citation.pdf_id} clause {citation.clause_id} "
                    f"p{citation.page_number}: {citation.verbatim_quote}",
                    styles["body"],
                )
            )
    if content.telemetry_proofs:
        story.append(_paragraph("Telemetry provenance", styles["heading"]))
        for proof in content.telemetry_proofs:
            story.append(
                _mono(
                    f"{proof.feed}: {proof.sha256}",
                    styles["mono"],
                )
            )
    if content.decision:
        story.append(_paragraph("HITL decision", styles["heading"]))
        story.append(_paragraph(_canonical_json(content.decision), styles["body"]))
    doc.build(story)
    return buffer.getvalue()


def build_post_mortem_pdf(content: PostMortemContent) -> PostMortemPdfBundle:
    """Build a deterministic signed PDF from canonical post-mortem content."""
    content_sha256 = _sha256_text(_canonical_json(content.model_dump(mode="json")))
    ledger_signature = compute_ledger_signature(content.ledger_entries)
    signature = _compute_signature(content_sha256, ledger_signature)
    pdf_bytes = _render_pdf(
        content,
        content_sha256=content_sha256,
        ledger_signature=ledger_signature,
        signature=signature,
    )
    return PostMortemPdfBundle(
        pdf_bytes=pdf_bytes,
        pdf_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        content_sha256=content_sha256,
        ledger_signature=ledger_signature,
        signature=signature,
        cost_eur=0.0,
    )


def _extract_field(text: str, key: str) -> str | None:
    pattern = _FIELD_PATTERNS[key]
    match = pattern.search(text)
    if match is None:
        return None
    hex_match = _HEX_RE.search(match.group(1))
    if hex_match is None:
        return None
    return re.sub(r"\s+", "", hex_match.group(1))


def verify_post_mortem_pdf(
    pdf_bytes: bytes,
    *,
    expected_signature: str | None = None,
    expected_content_sha256: str | None = None,
    expected_ledger_signature: str | None = None,
    expected_pdf_sha256: str | None = None,
) -> PostMortemVerification:
    """Re-open a PDF and verify embedded hashes/signature against expectations."""
    issues: list[str] = []
    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    if expected_pdf_sha256 is not None and pdf_sha256 != expected_pdf_sha256:
        issues.append("pdf_sha256 mismatch")
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:  # type: ignore[no-untyped-call]
            text = "\n".join(page.get_text("text") for page in document)
    except Exception as exc:  # pragma: no cover - malformed PDF guard
        return PostMortemVerification(
            valid=False,
            issues=(f"unreadable PDF: {exc}",),
            pdf_sha256=pdf_sha256,
        )
    normalized = " ".join(text.split())
    signature = _extract_field(normalized, "signature")
    content_sha256 = _extract_field(normalized, "content_sha256")
    ledger_signature = _extract_field(normalized, "ledger_signature")
    if signature is None:
        issues.append("missing Post-Mortem-Signature field")
    if content_sha256 is None:
        issues.append("missing Content-SHA256 field")
    if ledger_signature is None:
        issues.append("missing Ledger-Signature field")
    if (
        signature is not None
        and content_sha256 is not None
        and ledger_signature is not None
    ):
        expected = _compute_signature(content_sha256, ledger_signature)
        if signature != expected:
            issues.append("signature does not match content/ledger hashes")
    if expected_signature is not None and signature != expected_signature:
        issues.append("signature differs from expected signature")
    if (
        expected_content_sha256 is not None
        and content_sha256 != expected_content_sha256
    ):
        issues.append("content_sha256 differs from expected content hash")
    if (
        expected_ledger_signature is not None
        and ledger_signature != expected_ledger_signature
    ):
        issues.append("ledger_signature differs from expected ledger hash")
    return PostMortemVerification(
        valid=not issues,
        issues=tuple(issues),
        pdf_sha256=pdf_sha256,
        content_sha256=content_sha256,
        ledger_signature=ledger_signature,
        signature=signature,
    )


__all__ = [
    "PostMortemBranch",
    "PostMortemCitation",
    "PostMortemContent",
    "PostMortemLedgerEntry",
    "PostMortemPdfBundle",
    "PostMortemTelemetryProof",
    "PostMortemVerification",
    "build_post_mortem_pdf",
    "compute_ledger_signature",
    "verify_post_mortem_pdf",
]
