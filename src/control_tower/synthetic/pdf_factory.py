"""Deterministic synthetic multi-document contract PDF factory (D8, D11, D18).

Contracts are rendered with ReportLab and are byte-for-byte deterministic:
invariant PDF metadata, fixed creation date, fixed story layout and no clock or
random input. Every clause is rendered as a single tracked flowable so the
factory can capture its exact page rectangle. PyMuPDF then re-opens each PDF to
verify that the rendered text inside the normalized bounding box matches the
manifest clause verbatim.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

import pymupdf
from pydantic import BaseModel, ConfigDict, Field, model_validator
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)

DocType = Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
BBox = tuple[float, float, float, float]

SYNTHETIC_NOTICE = "SYNTHETIC CONTRACT SPECIMEN - NO REAL COMMERCIAL DATA"
MANIFEST_FILENAME: Final[Literal["contracts_manifest.json"]] = "contracts_manifest.json"

_PAGE_WIDTH, _PAGE_HEIGHT = A4
_LEFT_MARGIN = 18 * mm
_RIGHT_MARGIN = 18 * mm
_TOP_MARGIN = 24 * mm
_BOTTOM_MARGIN = 22 * mm
_TOP_CHROME_Y = 16 * mm
_BOTTOM_CHROME_Y = 15 * mm

logger = logging.getLogger(__name__)


class ClauseSpec(BaseModel):
    """One numbered contract clause rendered as a tracked paragraph."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clause_id: str = Field(pattern=r"^\d+(?:\.\d+)+$")
    section_title: str = Field(min_length=1)
    text: str = Field(min_length=1)

    @property
    def paragraph_text(self) -> str:
        """Return the exact clause paragraph text drawn into the PDF."""
        return f"{self.clause_id} {self.section_title}. {self.text}"


class ContractPage(BaseModel):
    """Explicit page block so page anchors (e.g. clause 7.2 on page 4) hold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    heading: str = Field(min_length=1)
    preamble: str = ""
    clauses: tuple[ClauseSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_clause_ids_on_page(self) -> ContractPage:
        clause_ids = [clause.clause_id for clause in self.clauses]
        if len(clause_ids) != len(set(clause_ids)):
            raise ValueError(f"Duplicate clause IDs on page '{self.heading}'")
        return self


class ContractSpec(BaseModel):
    """Full synthetic contract definition rendered to a deterministic PDF."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pdf_id: str = Field(pattern=r"^CTR-[A-Z0-9-]+$")
    filename: str = Field(pattern=r"^.+\.pdf$")
    doc_type: DocType
    entity_id: str = Field(min_length=1)
    entity_name: str = Field(min_length=1)
    title: str = Field(min_length=1)
    effective_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    pages: tuple[ContractPage, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_clause_ids(self) -> ContractSpec:
        clause_ids = [
            clause.clause_id for page in self.pages for clause in page.clauses
        ]
        if len(clause_ids) != len(set(clause_ids)):
            raise ValueError(f"Duplicate clause IDs in contract {self.pdf_id}")
        return self


class ClauseManifestEntry(BaseModel):
    """Verified clause anchor extracted from the rendered PDF via PyMuPDF."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clause_id: str
    section_title: str
    page_number: int = Field(ge=1)
    content: str = Field(min_length=1)
    verbatim_quote: str = Field(min_length=1)
    bbox_json: BBox = Field(
        description="Normalized PyMuPDF bbox [x0, y0, x1, y1] in page space [0, 1]"
    )
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)

    @model_validator(mode="after")
    def _validate_bbox_and_quote(self) -> ClauseManifestEntry:
        x0, y0, x1, y1 = self.bbox_json
        if not all(0.0 <= value <= 1.0 for value in self.bbox_json):
            raise ValueError(f"Clause {self.clause_id} bbox outside [0, 1]")
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"Clause {self.clause_id} bbox has non-positive area")
        if self.verbatim_quote != self.content:
            raise ValueError(f"Clause {self.clause_id} quote differs from content")
        if self.char_end <= self.char_start:
            raise ValueError(f"Clause {self.clause_id} has empty character span")
        return self

    @property
    def bbox_normalized(self) -> BBox:
        """Alias for ``bbox_json`` emphasizing normalized page coordinates."""
        return self.bbox_json


class ContractManifestEntry(BaseModel):
    """One rendered contract PDF and all verified clause anchors."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pdf_id: str
    filename: str
    doc_type: DocType
    entity_id: str
    entity_name: str
    title: str
    effective_date: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(ge=1)
    clauses: tuple[ClauseManifestEntry, ...] = Field(min_length=1)

    def clause(self, clause_id: str) -> ClauseManifestEntry:
        """Return a clause entry by ID or raise ``KeyError``."""
        for entry in self.clauses:
            if entry.clause_id == clause_id:
                return entry
        raise KeyError(f"Clause {clause_id} not found in {self.pdf_id}")


class ContractManifest(BaseModel):
    """Versioned manifest emitted alongside the synthetic contract PDFs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    generator: Literal["control_tower.synthetic.pdf_factory"] = (
        "control_tower.synthetic.pdf_factory"
    )
    pdfs: tuple[ContractManifestEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_documents(self) -> ContractManifest:
        pdf_ids = [pdf.pdf_id for pdf in self.pdfs]
        if len(pdf_ids) != len(set(pdf_ids)):
            raise ValueError("Duplicate pdf_id entries in contract manifest")
        filenames = [pdf.filename for pdf in self.pdfs]
        if len(filenames) != len(set(filenames)):
            raise ValueError("Duplicate filenames in contract manifest")
        return self

    def by_pdf_id(self) -> dict[str, ContractManifestEntry]:
        """Return a lookup map keyed by ``pdf_id``."""
        return {pdf.pdf_id: pdf for pdf in self.pdfs}

    def pdf(self, pdf_id: str) -> ContractManifestEntry:
        """Return a contract manifest entry by ``pdf_id`` or raise ``KeyError``."""
        for entry in self.pdfs:
            if entry.pdf_id == pdf_id:
                return entry
        raise KeyError(f"Unknown pdf_id: {pdf_id}")

    def clause(self, pdf_id: str, clause_id: str) -> ClauseManifestEntry:
        """Return a clause entry by document ID and clause ID."""
        return self.pdf(pdf_id).clause(clause_id)


class ClauseCitation(BaseModel):
    """Bbox-grounded verbatim citation usable by RAG and eval ground truth."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pdf_id: str
    doc_type: DocType
    entity_id: str
    clause_id: str
    page_number: int = Field(ge=1)
    bbox_json: BBox
    verbatim_quote: str


class ManifestVerificationIssue(BaseModel):
    """A single PyMuPDF verification failure for a manifest clause or PDF."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pdf_id: str
    clause_id: str | None = None
    message: str


class ManifestVerificationReport(BaseModel):
    """Aggregate result of verifying a manifest against PDFs with PyMuPDF."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_count: int = Field(ge=0)
    clause_count: int = Field(ge=0)
    issues: tuple[ManifestVerificationIssue, ...] = ()

    @property
    def valid(self) -> bool:
        """Whether every PDF and clause matched its manifest anchor."""
        return not self.issues


class ManifestVerificationError(RuntimeError):
    """Raised when a generated manifest fails PyMuPDF verification."""


class ContractPdfLayoutError(RuntimeError):
    """Raised when rendered clauses do not match the declared page layout."""


@dataclass(frozen=True, slots=True)
class _RenderedRect:
    clause_id: str
    page_number: int
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(slots=True)
class _BBoxRecorder:
    page_width: float
    page_height: float
    by_clause: dict[str, _RenderedRect] = field(default_factory=dict)

    def record(
        self,
        clause_id: str,
        page_number: int,
        x: float,
        y: float,
        width: float,
        height: float,
    ) -> None:
        """Capture a Paragraph's ReportLab rectangle in PyMuPDF coordinates."""
        if clause_id in self.by_clause:
            raise ContractPdfLayoutError(
                f"Clause {clause_id} split across pages or drawn twice"
            )
        top = self.page_height - (y + height)
        bottom = self.page_height - y
        self.by_clause[clause_id] = _RenderedRect(
            clause_id=clause_id,
            page_number=page_number,
            x0=max(0.0, x),
            y0=max(0.0, top),
            x1=min(self.page_width, x + width),
            y1=min(self.page_height, bottom),
        )


class _TrackedClauseParagraph(Paragraph):  # type: ignore[misc]
    """Paragraph that reports its drawn page rectangle to the recorder."""

    def __init__(
        self,
        text: str,
        style: ParagraphStyle,
        *,
        clause_id: str,
        recorder: _BBoxRecorder,
    ) -> None:
        super().__init__(text, style)
        self._clause_id = clause_id
        self._recorder = recorder

    def split(self, avail_width: float, avail_height: float) -> list[Any]:
        """Fail fast instead of splitting a clause across PDF pages."""
        raise ContractPdfLayoutError(
            f"Clause {self._clause_id} overflows its declared page "
            f"(available {avail_width:.1f} x {avail_height:.1f} pt)"
        )

    def drawOn(  # noqa: N802
        self,
        canvas: Any,
        x: float,
        y: float,
        _sW: int = 0,  # noqa: N803
    ) -> None:
        """Draw the paragraph and record its bounding rectangle."""
        super().drawOn(canvas, x, y, _sW)
        recorder = self._recorder
        page_number = int(canvas.getPageNumber())
        recorder.record(
            self._clause_id,
            page_number,
            float(x),
            float(y),
            float(self.width),
            float(self.height),
        )


def normalize_ws(text: str) -> str:
    """Collapse whitespace so wrapped PDF lines compare to source strings."""
    return " ".join(text.split())


def _styles() -> dict[str, ParagraphStyle]:
    return {
        "heading": ParagraphStyle(
            name="ContractPageHeading",
            fontName="Helvetica-Bold",
            fontSize=15,
            leading=20,
            spaceAfter=10,
            alignment=TA_LEFT,
        ),
        "preamble": ParagraphStyle(
            name="ContractPreamble",
            fontName="Helvetica",
            fontSize=9,
            leading=13,
            spaceAfter=10,
            alignment=TA_LEFT,
        ),
        "clause": ParagraphStyle(
            name="ContractClause",
            fontName="Helvetica",
            fontSize=10,
            leading=14.5,
            spaceAfter=12,
            alignment=TA_LEFT,
            allowWidows=0,
            allowOrphans=0,
        ),
    }


def _draw_page_chrome(
    canvas: Any,
    doc: SimpleDocTemplate,
    spec: ContractSpec,
) -> None:
    """Draw deterministic header and footer chrome on each PDF page."""
    width, height = doc.pagesize
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.drawString(
        _LEFT_MARGIN,
        height - _TOP_CHROME_Y,
        f"{spec.pdf_id} | {spec.doc_type} | {spec.entity_name}",
    )
    canvas.drawRightString(
        width - _RIGHT_MARGIN,
        height - _TOP_CHROME_Y,
        SYNTHETIC_NOTICE,
    )
    canvas.setLineWidth(0.5)
    canvas.line(
        _LEFT_MARGIN,
        height - _TOP_CHROME_Y - 4,
        width - _RIGHT_MARGIN,
        height - _TOP_CHROME_Y - 4,
    )
    canvas.line(
        _LEFT_MARGIN, _BOTTOM_CHROME_Y + 4, width - _RIGHT_MARGIN, _BOTTOM_CHROME_Y + 4
    )
    canvas.drawString(
        _LEFT_MARGIN,
        _BOTTOM_CHROME_Y - 4,
        f"Effective {spec.effective_date} | {spec.title}",
    )
    canvas.drawRightString(
        width - _RIGHT_MARGIN,
        _BOTTOM_CHROME_Y - 4,
        f"Page {doc.page}",
    )
    canvas.restoreState()


def _build_story(
    spec: ContractSpec,
    recorder: _BBoxRecorder,
) -> list[object]:
    styles = _styles()
    story: list[object] = []
    for page_index, page in enumerate(spec.pages):
        if page_index > 0:
            story.append(PageBreak())
        story.append(Paragraph(page.heading, styles["heading"]))
        if page.preamble:
            story.append(Paragraph(page.preamble, styles["preamble"]))
        story.append(Spacer(1, 4))
        for clause in page.clauses:
            story.append(
                _TrackedClauseParagraph(
                    clause.paragraph_text,
                    styles["clause"],
                    clause_id=clause.clause_id,
                    recorder=recorder,
                )
            )
    return story


def _round_bbox(
    rect: _RenderedRect,
    page_width: float,
    page_height: float,
) -> BBox:
    return (
        round(rect.x0 / page_width, 6),
        round(rect.y0 / page_height, 6),
        round(rect.x1 / page_width, 6),
        round(rect.y1 / page_height, 6),
    )


def _bbox_to_fitz_rect(
    bbox: BBox,
    page_width: float,
    page_height: float,
    *,
    padding: float = 0.0,
) -> pymupdf.Rect:
    x0, y0, x1, y1 = bbox
    return pymupdf.Rect(  # type: ignore[no-untyped-call]
        max(0.0, x0 * page_width - padding),
        max(0.0, y0 * page_height - padding),
        min(page_width, x1 * page_width + padding),
        min(page_height, y1 * page_height + padding),
    )


def _verify_pdf_entry(
    entry: ContractManifestEntry,
    pdf_path: Path,
) -> list[ManifestVerificationIssue]:
    issues: list[ManifestVerificationIssue] = []

    def add(clause_id: str | None, message: str) -> None:
        issues.append(
            ManifestVerificationIssue(
                pdf_id=entry.pdf_id,
                clause_id=clause_id,
                message=message,
            )
        )

    if not pdf_path.is_file():
        add(None, f"Missing PDF file: {pdf_path}")
        return issues

    digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    if digest != entry.sha256:
        add(None, f"SHA-256 mismatch: expected {entry.sha256}, got {digest}")

    with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
        if doc.page_count != entry.page_count:
            add(
                None,
                f"Page count mismatch: expected {entry.page_count}, "
                f"got {doc.page_count}",
            )
        for clause in entry.clauses:
            if clause.page_number > doc.page_count:
                add(clause.clause_id, f"Missing page {clause.page_number}")
                continue
            page = doc[clause.page_number - 1]
            page_width = page.rect.width
            page_height = page.rect.height
            page_text_norm = normalize_ws(page.get_text("text"))
            expected = normalize_ws(clause.verbatim_quote)
            if expected not in page_text_norm:
                add(
                    clause.clause_id,
                    f"Verbatim quote not found on page {clause.page_number}",
                )
            clip = _bbox_to_fitz_rect(
                clause.bbox_json,
                page_width,
                page_height,
                padding=0.75,
            )
            extracted_norm = normalize_ws(page.get_text("text", clip=clip, sort=True))
            if extracted_norm != expected:
                add(
                    clause.clause_id,
                    "Text clipped by bbox does not match verbatim quote: "
                    f"expected {expected!r}, got {extracted_norm!r}",
                )
    return issues


def _render_contract_pdf(spec: ContractSpec, output_dir: Path) -> ContractManifestEntry:
    output_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = output_dir / spec.filename
    recorder = _BBoxRecorder(page_width=_PAGE_WIDTH, page_height=_PAGE_HEIGHT)
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=_LEFT_MARGIN,
        rightMargin=_RIGHT_MARGIN,
        topMargin=_TOP_MARGIN,
        bottomMargin=_BOTTOM_MARGIN,
        title=spec.title,
        author="Control Tower Synthetic Contract Factory",
        subject=f"{spec.doc_type} {spec.pdf_id}",
        creator="control_tower.synthetic.pdf_factory",
        invariant=1,
    )
    story = _build_story(spec, recorder)

    def on_page(canvas: Any, template: SimpleDocTemplate) -> None:
        _draw_page_chrome(canvas, template, spec)

    try:
        doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    except Exception:
        pdf_path.unlink(missing_ok=True)
        raise

    entries: list[ClauseManifestEntry] = []
    with pymupdf.open(pdf_path) as pdf:  # type: ignore[no-untyped-call]
        if pdf.page_count != len(spec.pages):
            raise ContractPdfLayoutError(
                f"{spec.pdf_id}: expected {len(spec.pages)} pages, "
                f"rendered {pdf.page_count}"
            )
        for page_index, page_spec in enumerate(spec.pages):
            expected_page = page_index + 1
            page = pdf[page_index]
            page_width = page.rect.width
            page_height = page.rect.height
            page_text_norm = normalize_ws(page.get_text("text"))
            for clause in page_spec.clauses:
                rendered = recorder.by_clause.get(clause.clause_id)
                if rendered is None:
                    raise ContractPdfLayoutError(
                        f"{spec.pdf_id}: clause {clause.clause_id} was not rendered"
                    )
                if rendered.page_number != expected_page:
                    raise ContractPdfLayoutError(
                        f"{spec.pdf_id}: clause {clause.clause_id} rendered on "
                        f"page {rendered.page_number}, expected {expected_page}"
                    )
                quote_norm = normalize_ws(clause.paragraph_text)
                char_start = page_text_norm.find(quote_norm)
                if char_start < 0:
                    raise ContractPdfLayoutError(
                        f"{spec.pdf_id}: clause {clause.clause_id} text not "
                        "extractable from rendered page"
                    )
                bbox = _round_bbox(rendered, page_width, page_height)
                entries.append(
                    ClauseManifestEntry(
                        clause_id=clause.clause_id,
                        section_title=clause.section_title,
                        page_number=expected_page,
                        content=clause.paragraph_text,
                        verbatim_quote=clause.paragraph_text,
                        bbox_json=bbox,
                        char_start=char_start,
                        char_end=char_start + len(quote_norm),
                    )
                )

    entry = ContractManifestEntry(
        pdf_id=spec.pdf_id,
        filename=spec.filename,
        doc_type=spec.doc_type,
        entity_id=spec.entity_id,
        entity_name=spec.entity_name,
        title=spec.title,
        effective_date=spec.effective_date,
        sha256=hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
        page_count=len(spec.pages),
        clauses=tuple(entries),
    )
    issues = _verify_pdf_entry(entry, pdf_path)
    if issues:
        raise ManifestVerificationError(
            "\n".join(
                f"{issue.pdf_id}/{issue.clause_id}: {issue.message}" for issue in issues
            )
        )
    return entry


def manifest_json_text(manifest: ContractManifest) -> str:
    """Return the canonical on-disk JSON serialization of a manifest."""
    return (
        json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=False)
        + "\n"
    )


def manifest_sha256(manifest: ContractManifest) -> str:
    """Return the SHA-256 of the canonical manifest JSON bytes."""
    return hashlib.sha256(manifest_json_text(manifest).encode("utf-8")).hexdigest()


def verify_manifest(
    manifest: ContractManifest,
    output_dir: Path,
) -> ManifestVerificationReport:
    """Re-open every PDF with PyMuPDF and validate hashes, text and bboxes."""
    issues: list[ManifestVerificationIssue] = []
    clause_count = 0
    for entry in manifest.pdfs:
        clause_count += len(entry.clauses)
        issues.extend(_verify_pdf_entry(entry, output_dir / entry.filename))
    return ManifestVerificationReport(
        document_count=len(manifest.pdfs),
        clause_count=clause_count,
        issues=tuple(issues),
    )


def build_contract_pdf(spec: ContractSpec, output_dir: Path) -> ContractManifestEntry:
    """Render a single contract PDF and return its verified manifest entry."""
    return _render_contract_pdf(spec, output_dir)


def build_contract_corpus(
    output_dir: Path,
    specs: tuple[ContractSpec, ...] | None = None,
) -> ContractManifest:
    """Render the default (or supplied) contract corpus and write manifest JSON."""
    resolved_specs = specs if specs is not None else default_contract_specs()
    entries = tuple(_render_contract_pdf(spec, output_dir) for spec in resolved_specs)
    manifest = ContractManifest(pdfs=entries)
    report = verify_manifest(manifest, output_dir)
    if not report.valid:
        raise ManifestVerificationError(
            "\n".join(
                f"{issue.pdf_id}/{issue.clause_id}: {issue.message}"
                for issue in report.issues
            )
        )
    manifest_path = output_dir / MANIFEST_FILENAME
    manifest_path.write_text(manifest_json_text(manifest), encoding="utf-8")
    return manifest


def citation_for(
    manifest: ContractManifest,
    pdf_id: str,
    clause_id: str,
) -> ClauseCitation:
    """Resolve a manifest clause into a bbox-grounded citation model."""
    pdf_entry = manifest.pdf(pdf_id)
    clause = pdf_entry.clause(clause_id)
    return ClauseCitation(
        pdf_id=pdf_entry.pdf_id,
        doc_type=pdf_entry.doc_type,
        entity_id=pdf_entry.entity_id,
        clause_id=clause.clause_id,
        page_number=clause.page_number,
        bbox_json=clause.bbox_json,
        verbatim_quote=clause.verbatim_quote,
    )


def default_contract_specs() -> tuple[ContractSpec, ...]:
    """Return the canonical four-document synthetic contract corpus (S1/S2)."""
    return (
        _iberplast_msa(),
        _iberplast_addendum(),
        _transiberia_tariff(),
        _adr_esg_charter(),
    )


def _iberplast_msa() -> ContractSpec:
    return ContractSpec(
        pdf_id="CTR-IBERPLAST-2026-MSA",
        filename="CTR-IBERPLAST-2026-MSA.pdf",
        doc_type="MSA",
        entity_id="CUST-IBERPLAST",
        entity_name="IberPlast Compounding S.L.",
        title="Master Supply Agreement",
        effective_date="2026-01-01",
        pages=(
            ContractPage(
                heading="Master Supply Agreement - Parties and Scope",
                preamble=(
                    "This synthetic Master Supply Agreement is executed between "
                    "Iberia Polymers Distribution S.A. and IberPlast Compounding S.L. "
                    "for the supply of polymer and additive grades to the Almussafes "
                    "compounding plant in Valencia."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="1.1",
                        section_title="Parties and Effective Date",
                        text=(
                            "This Master Supply Agreement is effective from "
                            "2026-01-01 and governs all purchase orders placed by "
                            "IberPlast Compounding S.L. with Iberia Polymers "
                            "Distribution S.A. unless superseded by a signed addendum."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="2.1",
                        section_title="Product Scope",
                        text=(
                            "The agreement covers PP-HOMO-25, HDPE-BLOW-10, "
                            "ADD-LUB-40 and any other grade confirmed in a written "
                            "schedule, delivered to the Almussafes plant under the "
                            "committed lead times in Schedule 2."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Schedule 7 - Service Levels",
                preamble=(
                    "Service level remedies apply to late delivery measured from the "
                    "end of the committed delivery window in Schedule 2."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="7.1",
                        section_title="Service Level Penalty",
                        text=(
                            "Iberia Polymers Distribution S.A. pays a service level "
                            "penalty of 1,200 EUR/h for each hour of late delivery "
                            "beyond the committed delivery window at the Almussafes "
                            "plant."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="7.3",
                        section_title="Stockout Reporting",
                        text=(
                            "The parties shall exchange daily stock projections and "
                            "notify any projected stockout at least 24 h before the "
                            "projected depletion time; no furnace-restart cliff applies "
                            "under this base schedule."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Governing Law and Notices",
                preamble=(
                    "General commercial terms remain in force until amended in "
                    "writing by both parties."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="15.1",
                        section_title="Governing Law",
                        text=(
                            "This agreement is governed by Spanish law and the "
                            "competent courts of Madrid, without prejudice to any "
                            "mandatory EU transport and safety rules."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="16.2",
                        section_title="Notices",
                        text=(
                            "Formal notices must be delivered by certified electronic "
                            "mail to the registered contact addresses of the parties "
                            "and are effective on the next business day."
                        ),
                    ),
                ),
            ),
        ),
    )


def _iberplast_addendum() -> ContractSpec:
    return ContractSpec(
        pdf_id="CTR-IBERPLAST-2026-ADD",
        filename="CTR-IBERPLAST-2026-ADD.pdf",
        doc_type="ADDENDUM",
        entity_id="CUST-IBERPLAST",
        entity_name="IberPlast Compounding S.L.",
        title="Amendment No. 1 to Master Supply Agreement",
        effective_date="2026-07-01",
        pages=(
            ContractPage(
                heading="Amendment No. 1 - Reference and Precedence",
                preamble=(
                    "This Amendment No. 1 amends the Master Supply Agreement "
                    "CTR-IBERPLAST-2026-MSA between Iberia Polymers Distribution S.A. "
                    "and IberPlast Compounding S.L."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="1.1",
                        section_title="Reference and Effective Date",
                        text=(
                            "This Amendment No. 1 is effective from 2026-07-01 and "
                            "applies to all deliveries dispatched on or after that "
                            "date from any Iberian terminal or hub serving the "
                            "Almussafes plant."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="1.2",
                        section_title="Precedence",
                        text=(
                            "In the event of conflict between this Amendment No. 1 "
                            "and the Master Supply Agreement, the terms of this "
                            "Amendment No. 1 prevail in full."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Commercial Definitions and Volumes",
                preamble=(
                    "Capitalized terms have the meanings given in the Master Supply "
                    "Agreement unless redefined below."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="2.1",
                        section_title="Definitions",
                        text=(
                            "Service Level Penalty means the hourly liquidated amount "
                            "payable for late delivery, Furnace-Restart Cliff means "
                            "the one-off amount triggered by an extended stockout, "
                            "and Force Majeure Event has the meaning in Clause 11."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="3.1",
                        section_title="Volume Commitment",
                        text=(
                            "IberPlast Compounding S.L. commits to a minimum annual "
                            "of 22,000 t of polymer grades, allocated across four "
                            "quarterly nomination windows."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Pricing, Delivery Windows and Quality",
                preamble=(
                    "Operational schedules are administered by the Valencia hub "
                    "unless otherwise notified."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="4.1",
                        section_title="Pricing Indexation",
                        text=(
                            "Base polymer prices are indexed quarterly to the "
                            "published monomer reference plus a fixed conversion "
                            "margin of 145 EUR/t."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="5.1",
                        section_title="Delivery Windows",
                        text=(
                            "Committed delivery windows are six-hour buckets starting "
                            "at the confirmed order release time; any delay beyond the "
                            "window accrues per hour."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="6.1",
                        section_title="Quality and Food-Grade Handling",
                        text=(
                            "PP-HOMO-25 must remain sealed and segregated from "
                            "hazardous solvents at every terminal, hub and vehicle "
                            "used for the Almussafes deliveries."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Schedule 7 - Amended Service Level Terms",
                preamble=(
                    "The parties agree that the original Schedule 7 penalty is "
                    "replaced by the following amended commercial terms."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="7.1",
                        section_title="Amendment to Schedule 7",
                        text=(
                            "Clause 7.1 of the Master Supply Agreement is superseded "
                            "and replaced with the Service Level Penalty and stoppage "
                            "cliff set out in Clause 7.2 of this Amendment No. 1."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="7.2",
                        section_title="Service Level Penalty and Furnace-Restart Cliff",
                        text=(
                            "With effect from the Effective Date, the Service Level "
                            "Penalty is 3,400 EUR/h for each hour of delay beyond the "
                            "committed delivery window, and a furnace-restart cliff of "
                            "85,000 EUR is payable if stockout at the Almussafes plant "
                            "exceeds 36 h."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="8.1",
                        section_title="Invoicing",
                        text=(
                            "Liquidated penalties and the furnace-restart cliff are "
                            "credited against the next monthly invoice without "
                            "prejudice to termination rights."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Clause 11 - Force Majeure",
                preamble=(
                    "Force Majeure relief is strictly conditioned on verifiable "
                    "telemetry and timely written notice."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="11.1",
                        section_title="Force Majeure Notice Procedure",
                        text=(
                            "A party invoking Force Majeure must send a written notice "
                            "identifying the affected node, the clause relied upon and "
                            "the measured telemetry values to the other party's "
                            "operations desk."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="11.2",
                        section_title="Evidence Requirements",
                        text=(
                            "The notice must attach the raw telemetry snapshot and its "
                            "SHA-256 hash, together with the source endpoint and "
                            "measurement timestamp, so the counterparty can verify the "
                            "trigger deterministically."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="11.3",
                        section_title="Force Majeure Relief Trigger",
                        text=(
                            "Force Majeure relief is available when Open-Meteo Marine "
                            "significant wave height at any serving terminal or hub "
                            "exceeds 3.5 m for at least 6 consecutive hours, or wind "
                            "gusts exceed 90 km/h, provided written notice is delivered "
                            "within 12 h of the triggering measurement with the SHA-256 "
                            "hash of the raw telemetry record."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="11.4",
                        section_title="Relief Effect",
                        text=(
                            "For the duration of a verified Force Majeure event, the "
                            "Service Level Penalty under Clause 7.2 and the "
                            "furnace-restart cliff are suspended for the affected "
                            "deliveries and no delay penalty accrues."
                        ),
                    ),
                ),
            ),
        ),
    )


def _transiberia_tariff() -> ContractSpec:
    return ContractSpec(
        pdf_id="CTR-TRANSIBERIA",
        filename="CTR-TRANSIBERIA.pdf",
        doc_type="CARRIER_TARIFF",
        entity_id="CARRIER-TRANSIBERIA",
        entity_name="TransIberia Logistics S.L.",
        title="Carrier Tariff and Service Schedule",
        effective_date="2026-01-01",
        pages=(
            ContractPage(
                heading="Carrier Tariff - Scope and Base Rates",
                preamble=(
                    "This synthetic carrier tariff governs TRUCK, RAIL and SEA "
                    "movements arranged by TransIberia Logistics S.L. across the "
                    "Iberian network."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="1.1",
                        section_title="Parties and Scope",
                        text=(
                            "TransIberia Logistics S.L. provides road, rail and "
                            "coastal cabotage transport for Iberia Polymers "
                            "Distribution S.A. across the five terminals and three "
                            "logistics hubs in the network."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="2.1",
                        section_title="Tariff Basis",
                        text=(
                            "Base freight rates are quoted per tonne-kilometre and "
                            "include standard loading, documentation and routine "
                            "diesel adjustment unless an emergency surcharge is "
                            "declared under Clause 3."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="2.2",
                        section_title="Road and Rail Rates",
                        text=(
                            "Standard TRUCK movements carry a handling charge of "
                            "35 EUR/t and standard RAIL movements carry a handling "
                            "charge of 18 EUR/t before mode-specific surcharges."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Clause 3 - Emergency Surcharges and Modal Limits",
                preamble=(
                    "Emergency terms apply automatically upon a declared port "
                    "strike, corridor closure or severe weather alert."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="3.1",
                        section_title="Fuel Surcharge Mechanism",
                        text=(
                            "The diesel fuel component is recalculated weekly from "
                            "the MITECO provincial Gasoleo A reference price and "
                            "applied uniformly to all TRUCK lanes."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="3.2",
                        section_title="Network Strike Surcharge",
                        text=(
                            "When a port strike is declared at Tarragona or "
                            "Cartagena, TransIberia Logistics S.L. may apply the "
                            "emergency surcharge in Clause 3.4 to all affected "
                            "corridors."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="3.3",
                        section_title="Rail Scheduling",
                        text=(
                            "RAIL dispatches are planned in six-hour buckets and "
                            "confirmed subject to wagon availability and the minimum "
                            "lot condition in Clause 3.4."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="3.4",
                        section_title="Emergency Surcharge and Rail Minimum Lot",
                        text=(
                            "During a declared port strike or corridor disruption, "
                            "TransIberia Logistics S.L. applies a 28% surcharge to all "
                            "TRUCK and RAIL movements and enforces a 60 t minimum lot "
                            "per RAIL dispatch; shipments below 60 t are rejected "
                            "unless the waiver in Clause 4.1 applies."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Clause 4 - Waivers and Liability",
                preamble=(
                    "Waivers are granted only on written confirmation and payment "
                    "of the stated fee."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="4.1",
                        section_title="Rail Min-Lot Waiver",
                        text=(
                            "TransIberia Logistics S.L. may waive the 60 t rail "
                            "minimum lot under Clause 3.4 upon payment of a 4,200 EUR "
                            "waiver fee per lane per 72 h window, subject to available "
                            "wagon capacity and dispatch acceptance."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="5.1",
                        section_title="ADR Handling Charges",
                        text=(
                            "ADR Class 3 hazardous movements require a segregated "
                            "vehicle or wagon and incur an additional handling charge "
                            "of 55 EUR/t; co-loading with food-grade cargo is "
                            "prohibited."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="6.1",
                        section_title="Liability",
                        text=(
                            "Carrier liability for cargo damage is capped at 8.33 "
                            "SDR per kilogram unless wilful misconduct is proven."
                        ),
                    ),
                ),
            ),
        ),
    )


def _adr_esg_charter() -> ContractSpec:
    return ContractSpec(
        pdf_id="CTR-ADR-ESG-CHARTER-2026",
        filename="CTR-ADR-ESG-CHARTER-2026.pdf",
        doc_type="ADR_ESG_CHARTER",
        entity_id="CHARTER-IBERIA",
        entity_name="Iberian Industrial Safety and ESG Charter",
        title="ADR Safety and Scope 3 ESG Charter",
        effective_date="2026-01-01",
        pages=(
            ContractPage(
                heading="Charter - Purpose and Definitions",
                preamble=(
                    "This charter sets mandatory safety, stoppage-cliff and carbon "
                    "rules for all synthetic network participants."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="1.1",
                        section_title="Purpose and Applicability",
                        text=(
                            "This charter applies to every terminal, hub, carrier "
                            "and B2B customer in the Iberian network and forms part "
                            "of each master supply agreement and carrier tariff."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="1.2",
                        section_title="Definitions",
                        text=(
                            "ADR Class 3 means flammable liquid hazardous goods, "
                            "Scope 3 means indirect value-chain greenhouse gas "
                            "emissions, and VIP means a customer carrying committed "
                            "hourly SLA penalties and a furnace-restart cliff."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Section 2 - Stoppage Cliffs and Safety Stock",
                preamble=(
                    "VIP stoppage cliffs are step losses and are not proportional "
                    "to the duration of the stockout."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="2.1",
                        section_title="Stoppage Cliffs for VIP Customers",
                        text=(
                            "VIP customers carry furnace-restart cliffs between "
                            "55,000 EUR and 95,000 EUR that trigger after 24 h to "
                            "36 h of continuous stockout; the cliff is charged once "
                            "per stockout event."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="2.2",
                        section_title="Safety Stock and Buffer Depletion",
                        text=(
                            "Each hub must project hours-to-buffer-depletion in "
                            "six-hour buckets and escalate when projected depletion "
                            "falls below 18 h for any VIP-served SKU."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Section 3 - ADR Class 3 Segregation",
                preamble=(
                    "Hazardous and food-grade cargo segregation is mandatory in "
                    "every mode."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="3.1",
                        section_title="ADR Class 3 Segregation",
                        text=(
                            "SOLV-IND-90 (UN 3295, ADR Class 3, Packing Group II, "
                            "flash point 18 C) shall not co-load in the same TRUCK, "
                            "RAIL wagon or SEA consignment with food-grade PP-HOMO-25 "
                            "and requires a segregated vehicle or wagon."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="3.2",
                        section_title="ADR Documentation",
                        text=(
                            "Every ADR Class 3 dispatch must carry a transport "
                            "document stating UN 3295, Class 3, Packing Group II, "
                            "net quantity and emergency contact details."
                        ),
                    ),
                ),
            ),
            ContractPage(
                heading="Section 4 - Scope 3 Carbon and Force Majeure",
                preamble=(
                    "Carbon accounting uses live grid intensity and diesel "
                    "references; Force Majeure requires verified telemetry."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="4.1",
                        section_title="Scope 3 Carbon Accounting",
                        text=(
                            "RAIL emissions use the REData grid carbon intensity in "
                            "gCO2/kWh and TRUCK emissions use MITECO diesel factors; "
                            "emissions are reported in tCO2e per shipment."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="4.2",
                        section_title="Carbon Excess Penalty",
                        text=(
                            "If a shipment's Scope 3 intensity exceeds 45 gCO2e per "
                            "tonne-kilometre, a carbon excess penalty of 95 EUR/tCO2e "
                            "applies to every tonne-kilometre above 45 gCO2e."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="5.1",
                        section_title="Force Majeure Telemetry Thresholds",
                        text=(
                            "Network-wide Force Majeure thresholds are significant "
                            "wave height above 3.5 m for at least 6 consecutive hours "
                            "or sustained wind gusts above 90 km/h, with written "
                            "notice within 12 h and a SHA-256 telemetry hash."
                        ),
                    ),
                    ClauseSpec(
                        clause_id="6.1",
                        section_title="Audit and Record Keeping",
                        text=(
                            "Each participant must retain telemetry snapshots, "
                            "dispatch records and penalty calculations for five years "
                            "and make them available for deterministic audit."
                        ),
                    ),
                ),
            ),
        ),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint to build the default synthetic contract corpus."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data/contracts"),
        help="Directory where PDFs and contracts_manifest.json are written.",
    )
    args = parser.parse_args(argv)
    manifest = build_contract_corpus(args.output_dir)
    report = verify_manifest(manifest, args.output_dir)
    logger.info(
        "Built %s PDFs / %s verified clauses in %s",
        report.document_count,
        report.clause_count,
        args.output_dir,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
