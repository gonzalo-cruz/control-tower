"""Folder watcher plugin that detects new contract PDFs and addendums."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from .protocol import (
    BasePlugin,
    PluginConfig,
    PluginExecutionError,
    PluginRequest,
    PluginResult,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class PdfFolderWatcherConfig(PluginConfig):
    """Watch policy: extensions, recursion and optional persisted digest state."""

    extensions: tuple[str, ...] = (".pdf",)
    recursive: bool = False
    state_file: Path | None = None


class PdfFolderWatchRequest(PluginRequest):
    """Folder to scan for PDFs; ``state_file`` overrides config state path."""

    folder: Path
    state_file: Path | None = None


class DetectedPdf(BaseModel):
    """Fingerprint and classification of one PDF found by the watcher."""

    model_config = _FROZEN

    relative_path: str
    filename: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    modified_at: datetime
    doc_type: Literal["CONTRACT", "ADDENDUM"]
    is_addendum: bool
    status: Literal["new", "modified", "unchanged"]


class PdfFolderWatchResult(PluginResult):
    """Deterministic scan report with new/modified/addendum counters."""

    plugin: Literal["pdf_folder_watcher"] = "pdf_folder_watcher"
    folder: str
    detected: tuple[DetectedPdf, ...] = ()
    new_count: int = Field(ge=0)
    modified_count: int = Field(ge=0)
    addendum_count: int = Field(ge=0)
    errors: tuple[str, ...] = ()


def _load_state(path: Path | None) -> tuple[dict[str, str], list[str]]:
    if path is None or not path.exists():
        return {}, []
    try:
        payload: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, [f"state file {path}: ignoring unreadable state: {exc}"]
    if not isinstance(payload, dict):
        return {}, [f"state file {path}: must be an object; ignoring"]
    state: dict[str, str] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return {}, [
                f"state file {path}: must map filenames to sha256 strings; ignoring"
            ]
        state[key] = value
    return state, []


def _save_state(path: Path, state: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, sort_keys=True, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _extract_pdf_text(path: Path) -> str:
    with pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        pages = min(2, document.page_count)
        return "\n".join(document[index].get_text() for index in range(pages))


def _classify_pdf(filename: str, text: str) -> Literal["CONTRACT", "ADDENDUM"]:
    haystack = f"{filename}\n{text[:4000]}".lower()
    if "addendum" in haystack or "addenda" in haystack:
        return "ADDENDUM"
    return "CONTRACT"


class PdfFolderWatcherPlugin(BasePlugin):
    """Detect newly added or modified contract PDFs and flag addendums."""

    name: Literal["pdf_folder_watcher"] = "pdf_folder_watcher"
    version = "1.0.0"
    description = "Detect new or modified contract PDFs and addendum drafts."
    config_model = PdfFolderWatcherConfig
    request_model = PdfFolderWatchRequest
    result_model = PdfFolderWatchResult

    def validate_config(
        self, raw: Mapping[str, Any] | None = None
    ) -> PdfFolderWatcherConfig:
        """Validate watcher config into :class:`PdfFolderWatcherConfig`."""
        return cast(PdfFolderWatcherConfig, super().validate_config(raw))

    def execute(
        self,
        request: PluginRequest,
        config: PluginConfig | None = None,
    ) -> PdfFolderWatchResult:
        """Scan a folder, classify PDFs and update optional digest state."""
        if not isinstance(request, PdfFolderWatchRequest):
            raise PluginExecutionError(
                "pdf_folder_watcher expects PdfFolderWatchRequest"
            )
        resolved = self.resolve_config(config, PdfFolderWatcherConfig)
        folder = request.folder.expanduser()
        if not folder.is_dir():
            raise PluginExecutionError(
                f"folder does not exist or is not a dir: {folder}"
            )
        state_path = request.state_file or resolved.state_file
        previous, errors = _load_state(state_path)
        extensions = tuple(ext.lower() for ext in resolved.extensions)
        iterator = folder.rglob("*") if resolved.recursive else folder.glob("*")
        candidates = sorted(
            (
                path
                for path in iterator
                if path.is_file() and path.suffix.lower() in extensions
            ),
            key=lambda path: path.relative_to(folder).as_posix(),
        )
        detected: list[DetectedPdf] = []
        next_state: dict[str, str] = {}
        for path in candidates:
            relative = path.relative_to(folder).as_posix()
            try:
                raw_bytes = path.read_bytes()
                sha256 = hashlib.sha256(raw_bytes).hexdigest()
                text = _extract_pdf_text(path)
            except Exception as exc:
                errors.append(f"{relative}: {exc}")
                continue
            stat = path.stat()
            modified_at = datetime.fromtimestamp(stat.st_mtime, tz=UTC)
            previous_sha = previous.get(relative)
            if previous_sha is None:
                status: Literal["new", "modified", "unchanged"] = "new"
            elif previous_sha == sha256:
                status = "unchanged"
            else:
                status = "modified"
            doc_type = _classify_pdf(path.name, text)
            detected.append(
                DetectedPdf(
                    relative_path=relative,
                    filename=path.name,
                    sha256=sha256,
                    size_bytes=len(raw_bytes),
                    modified_at=modified_at,
                    doc_type=doc_type,
                    is_addendum=doc_type == "ADDENDUM",
                    status=status,
                )
            )
            next_state[relative] = sha256
        if state_path is not None:
            _save_state(state_path, next_state)
        return PdfFolderWatchResult(
            plugin=self.name,
            folder=str(folder),
            detected=tuple(detected),
            new_count=sum(1 for item in detected if item.status == "new"),
            modified_count=sum(1 for item in detected if item.status == "modified"),
            addendum_count=sum(1 for item in detected if item.is_addendum),
            errors=tuple(errors),
            dry_run=True,
        )
