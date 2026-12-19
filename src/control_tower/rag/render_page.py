"""Cached 150 DPI PNG page renderer for the forensic PDF inspector (D18).

Contract pages are rendered once with PyMuPDF and cached on disk under a
content-addressed name (PDF SHA-256 + page + DPI), so repeated UI requests for
the same highlighted clause page never re-encode the PDF.
"""

from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from pathlib import Path
from typing import Final

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

DEFAULT_DPI: Final[int] = 150
DEFAULT_CACHE_DIR: Final[Path] = Path("data/cache/pdf_pages")
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")


class PageRenderError(RuntimeError):
    """Raised when a requested PDF page cannot be rendered or cached."""


class RenderedPage(BaseModel):
    """Metadata for a cached rasterization of one contract PDF page."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    dpi: int = Field(gt=0)
    width_pt: float = Field(gt=0.0)
    height_pt: float = Field(gt=0.0)
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    pdf_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    png_path: Path


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cache_target(
    pdf_path: Path,
    page_number: int,
    dpi: int,
    pdf_sha256: str,
    cache_dir: Path,
) -> Path:
    stem = _SAFE_STEM_RE.sub("_", pdf_path.stem)
    return cache_dir / f"{stem}-p{page_number}-{dpi}dpi-{pdf_sha256[:12]}.png"


def _validate_request(page_number: int, dpi: int) -> None:
    if page_number < 1:
        raise PageRenderError(f"page_number must be >= 1, got {page_number}")
    if dpi <= 0:
        raise PageRenderError(f"dpi must be positive, got {dpi}")


def _render_png_atomic(
    pdf_path: Path,
    page_number: int,
    dpi: int,
    target: Path,
) -> None:
    """Rasterize one page at ``dpi`` and atomically move it into the cache."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
            if page_number > doc.page_count:
                raise PageRenderError(
                    f"Page {page_number} out of range for {pdf_path.name} "
                    f"({doc.page_count} pages)"
                )
            page = doc[page_number - 1]
            zoom = dpi / 72.0
            matrix = pymupdf.Matrix(zoom, zoom)  # type: ignore[no-untyped-call]
            pixmap = page.get_pixmap(
                matrix=matrix,
                dpi=dpi,
                alpha=False,
                colorspace=pymupdf.csRGB,
            )
            with tempfile.NamedTemporaryFile(
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".png",
                delete=False,
            ) as handle:
                tmp_name = handle.name
            pixmap.save(tmp_name)
        Path(tmp_name).replace(target)
        tmp_name = None
        logger.debug(
            "Rendered %s page %s at %s DPI -> %s",
            pdf_path.name,
            page_number,
            dpi,
            target,
        )
    except PageRenderError:
        raise
    except Exception as exc:
        raise PageRenderError(
            f"Failed to render {pdf_path.name} page {page_number}: {exc}"
        ) from exc
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)


def _try_png_dimensions(path: Path) -> tuple[int, int] | None:
    """Return PNG pixel dimensions or ``None`` when the cache file is corrupt."""
    try:
        pixmap = pymupdf.Pixmap(str(path))  # type: ignore[no-untyped-call]
        width, height = int(pixmap.width), int(pixmap.height)
    except Exception:
        logger.warning("Corrupt cached PNG will be re-rendered: %s", path)
        return None
    if width <= 0 or height <= 0:
        logger.warning("Invalid cached PNG dimensions will be re-rendered: %s", path)
        return None
    return width, height


def render_page(
    pdf_path: Path,
    page_number: int,
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    dpi: int = DEFAULT_DPI,
) -> RenderedPage:
    """Render or reuse the cached PNG for one 1-based PDF page.

    Args:
        pdf_path: Path to the source PDF document.
        page_number: 1-based page number to rasterize.
        cache_dir: Directory holding cached PNG renderings.
        dpi: Rasterization resolution; defaults to 150 DPI for UI inspection.

    Returns:
        Metadata for the cached PNG, including pixel dimensions and source hash.

    Raises:
        PageRenderError: If the PDF is missing, unreadable or page is out of range.
    """
    _validate_request(page_number, dpi)
    if not pdf_path.is_file():
        raise PageRenderError(f"PDF not found: {pdf_path}")

    pdf_sha256 = _sha256_file(pdf_path)
    target = _cache_target(pdf_path, page_number, dpi, pdf_sha256, cache_dir)
    width_px: int | None = None
    height_px: int | None = None
    if target.is_file() and target.stat().st_size > 0:
        cached_dimensions = _try_png_dimensions(target)
        if cached_dimensions is not None:
            width_px, height_px = cached_dimensions
        else:
            target.unlink(missing_ok=True)
    if width_px is None or height_px is None:
        _render_png_atomic(pdf_path, page_number, dpi, target)
        rendered_dimensions = _try_png_dimensions(target)
        if rendered_dimensions is None:
            target.unlink(missing_ok=True)
            raise PageRenderError(f"Rendered page image is invalid: {target}")
        width_px, height_px = rendered_dimensions
    with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
        if page_number > doc.page_count:
            raise PageRenderError(
                f"Page {page_number} out of range for {pdf_path.name} "
                f"({doc.page_count} pages)"
            )
        rect = doc[page_number - 1].rect
        width_pt = float(rect.width)
        height_pt = float(rect.height)

    return RenderedPage(
        page_number=page_number,
        dpi=dpi,
        width_pt=width_pt,
        height_pt=height_pt,
        width_px=width_px,
        height_px=height_px,
        pdf_sha256=pdf_sha256,
        png_path=target,
    )


def render_page_png(
    pdf_path: Path,
    page_number: int,
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    dpi: int = DEFAULT_DPI,
) -> Path:
    """Return the path to the cached PNG for a PDF page.

    Args:
        pdf_path: Path to the source PDF document.
        page_number: 1-based page number to rasterize.
        cache_dir: Directory holding cached PNG renderings.
        dpi: Rasterization resolution; defaults to 150 DPI.

    Returns:
        Path to the cached PNG file.
    """
    return render_page(
        pdf_path,
        page_number,
        cache_dir=cache_dir,
        dpi=dpi,
    ).png_path


def render_page_bytes(
    pdf_path: Path,
    page_number: int,
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    dpi: int = DEFAULT_DPI,
) -> bytes:
    """Return the cached PNG bytes for a PDF page.

    Args:
        pdf_path: Path to the source PDF document.
        page_number: 1-based page number to rasterize.
        cache_dir: Directory holding cached PNG renderings.
        dpi: Rasterization resolution; defaults to 150 DPI.

    Returns:
        PNG-encoded bytes read from the cache.
    """
    return render_page_png(
        pdf_path,
        page_number,
        cache_dir=cache_dir,
        dpi=dpi,
    ).read_bytes()


def normalized_bbox_to_pixels(
    bbox_json: tuple[float, float, float, float],
    width_px: int,
    height_px: int,
) -> tuple[int, int, int, int]:
    """Map a normalized PDF bbox to integer PNG pixel coordinates.

    Args:
        bbox_json: Normalized ``[x0, y0, x1, y1]`` page coordinates in ``[0, 1]``.
        width_px: Rendered image width in pixels.
        height_px: Rendered image height in pixels.

    Returns:
        Pixel rectangle ``(x0, y0, x1, y1)`` clamped to the image bounds.

    Raises:
        ValueError: If the normalized bbox is malformed or outside ``[0, 1]``.
    """
    x0, y0, x1, y1 = bbox_json
    if not all(0.0 <= value <= 1.0 for value in bbox_json):
        raise ValueError(f"bbox outside [0, 1]: {bbox_json}")
    if x0 >= x1 or y0 >= y1:
        raise ValueError(f"bbox has non-positive area: {bbox_json}")
    if width_px <= 0 or height_px <= 0:
        raise ValueError(f"invalid image size: {width_px}x{height_px}")
    return (
        max(0, min(width_px, round(x0 * width_px))),
        max(0, min(height_px, round(y0 * height_px))),
        max(0, min(width_px, round(x1 * width_px))),
        max(0, min(height_px, round(y1 * height_px))),
    )
