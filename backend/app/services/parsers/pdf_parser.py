"""Native PDF parser powered by PyMuPDF (fitz).

Extracts embedded text per page while preserving block bounding boxes,
detects whether each page is digital or scanned, and exposes sequential
one-page-at-a-time rendering to keep RAM bounded on 16 GB CPU laptops.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import fitz  # PyMuPDF
import numpy as np

from .base import ParsedBlock, ParsedUnit, ParsedWarning, ParseResult

DEFAULT_MIN_TEXT_CHARS = 30
DEFAULT_RENDER_DPI = 200
MAX_RENDER_DPI = 400


def is_scanned_page(
    page: fitz.Page,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
) -> tuple[bool, dict[str, Any]]:
    """Heuristic check deciding whether a PDF page needs OCR.

    Returns ``(needs_ocr, diagnostics)``.
    A page is treated as scanned when usable non-whitespace embedded text is
    below ``min_text_chars`` and the page contains raster images (or has
    virtually no text at all).
    """
    raw_text = page.get_text("text") or ""
    stripped_len = len("".join(raw_text.split()))
    images = page.get_images(full=False)
    image_count = len(images)

    # Also check if extracted text is mostly garbage replacement characters.
    replacement_chars = raw_text.count("\ufffd")
    replacement_ratio = (replacement_chars / max(len(raw_text), 1)) if raw_text else 0.0

    needs_ocr = (
        (stripped_len < min_text_chars and image_count > 0)
        or (stripped_len == 0)
        or (replacement_ratio > 0.25 and image_count > 0)
    )
    diagnostics = {
        "text_char_count": stripped_len,
        "image_count": image_count,
        "replacement_ratio": round(replacement_ratio, 4),
        "needs_ocr": needs_ocr,
    }
    return needs_ocr, diagnostics


def get_pdf_page_count(path: str | Path) -> int:
    """Return the number of pages in a PDF file."""
    with fitz.open(str(path)) as doc:
        return int(doc.page_count)


def inspect_pdf_pages(
    path: str | Path,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
) -> list[dict[str, Any]]:
    """Inspect every page sequentially and return digital vs scanned diagnostics."""
    results: list[dict[str, Any]] = []
    with fitz.open(str(path)) as doc:
        for idx in range(doc.page_count):
            page = doc.load_page(idx)
            needs_ocr, diag = is_scanned_page(page, min_text_chars=min_text_chars)
            rect = page.rect
            results.append(
                {
                    "page_index": idx,
                    "page_number": idx + 1,
                    "width": float(rect.width),
                    "height": float(rect.height),
                    "needs_ocr": needs_ocr,
                    **diag,
                }
            )
    return results


def render_page_to_image(
    path: str | Path,
    page_index: int,
    dpi: int = DEFAULT_RENDER_DPI,
    output: Literal["numpy", "png"] = "numpy",
) -> np.ndarray | bytes:
    """Render a single PDF page to a BGR numpy array or PNG bytes.

    Opens the page on demand and releases the pixmap immediately so callers
    can iterate sequentially without holding all pages in RAM.
    """
    safe_dpi = max(72, min(int(dpi), MAX_RENDER_DPI))
    zoom = safe_dpi / 72.0
    matrix = fitz.Matrix(zoom, zoom)

    with fitz.open(str(path)) as doc:
        if page_index < 0 or page_index >= doc.page_count:
            raise IndexError(
                f"page_index {page_index} out of range for PDF with {doc.page_count} pages"
            )
        page = doc.load_page(page_index)
        pix = page.get_pixmap(matrix=matrix, alpha=False, colorspace=fitz.csRGB)

        if output == "png":
            return pix.tobytes("png")

        # Convert RGB pixmap buffer to BGR uint8 ndarray expected by OpenCV.
        rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
            pix.height, pix.width, pix.n
        )
        return rgb[:, :, ::-1].copy()


def extract_pdf_page_native(
    page: fitz.Page,
    document_id: str,
    page_index: int,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
) -> ParsedUnit:
    """Extract native embedded text blocks and bounding boxes from a single PDF page."""
    page_number = page_index + 1
    unit_id = f"{document_id}_page_{page_number}"
    rect = page.rect
    needs_ocr, diag = is_scanned_page(page, min_text_chars=min_text_chars)

    blocks: list[ParsedBlock] = []
    # PyMuPDF get_text("blocks") -> (x0, y0, x1, y1, text, block_no, block_type)
    raw_blocks = page.get_text("blocks", sort=True)
    order = 0
    for item in raw_blocks:
        x0, y0, x1, y1, text, block_no, block_type = item[:7]
        if block_type != 0:  # 0 = text, 1 = image
            continue
        if not text or not text.strip():
            continue
        order += 1
        blocks.append(
            ParsedBlock(
                block_id=f"{unit_id}_block_{order:04d}",
                block_type="paragraph",
                text=text.strip(),
                bbox=[round(float(x0), 2), round(float(y0), 2), round(float(x1), 2), round(float(y1), 2)],
                source_method="native_pdf",
                confidence=None,
                engine_name="pymupdf",
                model_version=getattr(fitz, "__version__", None),
                reading_order=order,
                metadata={"pymupdf_block_no": int(block_no)},
            )
        )

    warnings: list[ParsedWarning] = []
    if needs_ocr and not blocks:
        warnings.append(
            ParsedWarning(
                stage="pdf_parser",
                code="page_requires_ocr",
                message=f"Page {page_number} has little or no usable embedded text and appears scanned.",
                unit_id=unit_id,
                page_number=page_number,
                severity="warning",
                details=diag,
            )
        )

    return ParsedUnit(
        unit_id=unit_id,
        unit_type="page",
        unit_index=page_index,
        page_number=page_number,
        width=float(rect.width),
        height=float(rect.height),
        source_method="native_pdf",
        engine_name="pymupdf",
        model_version=getattr(fitz, "__version__", None),
        blocks=blocks,
        warnings=warnings,
        metadata={
            "coordinate_system": "pdf_points",
            **diag,
        },
    )


def parse_pdf(
    path: str | Path,
    document_id: str,
    source_file: str | None = None,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
) -> ParseResult:
    """Parse an entire PDF natively, recording per-page digital/scanned status."""
    file_path = Path(path)
    result = ParseResult(
        document_id=document_id,
        source_file=source_file or file_path.name,
        format="pdf",
        source_method="native_pdf",
    )

    with fitz.open(str(file_path)) as doc:
        if doc.is_encrypted:
            result.has_errors = True
            result.warnings.append(
                ParsedWarning(
                    stage="pdf_parser",
                    code="encrypted_pdf",
                    message="PDF is encrypted or password-protected.",
                    severity="error",
                )
            )
            return result

        result.metadata = {
            "page_count": int(doc.page_count),
            "pdf_metadata": {
                k: v for k, v in (doc.metadata or {}).items() if v
            },
            "pymupdf_version": getattr(fitz, "__version__", None),
        }

        scanned_pages: list[int] = []
        digital_pages: list[int] = []

        for idx in range(doc.page_count):
            page = doc.load_page(idx)
            unit = extract_pdf_page_native(
                page,
                document_id=document_id,
                page_index=idx,
                min_text_chars=min_text_chars,
            )
            if unit.metadata.get("needs_ocr"):
                scanned_pages.append(idx + 1)
            else:
                digital_pages.append(idx + 1)
            result.units.append(unit)

        result.metadata["digital_pages"] = digital_pages
        result.metadata["scanned_pages"] = scanned_pages

    return result
