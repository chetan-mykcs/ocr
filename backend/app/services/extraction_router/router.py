"""Extraction router deciding native parsing vs OCR per file and per PDF page.

Follows PROJECT.md §6.3 & §15:
- Digital PDF page  -> native PyMuPDF text extraction
- Scanned PDF page  -> sequential render + OpenCV preprocess + offline OCR
- Mixed PDF         -> independent per-page decision
- DOCX/XLSX/XLSM/CSV/PPTX/TXT/MD -> dedicated native parser
- Images            -> OpenCV preprocess + offline OCR
- Failed OCR page   -> loud warning/error on the unit (never silently dropped)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import fitz

from ..ocr.manager import OCRManager, OCRUnavailableError
from ..parsers.base import (
    ParsedBlock,
    ParsedUnit,
    ParsedWarning,
    ParseResult,
)
from ..parsers.csv_parser import parse_csv
from ..parsers.docx_parser import parse_docx
from ..parsers.pdf_parser import (
    DEFAULT_MIN_TEXT_CHARS,
    DEFAULT_RENDER_DPI,
    extract_pdf_page_native,
    is_scanned_page,
    render_page_to_image,
)
from ..parsers.pptx_parser import parse_pptx
from ..parsers.text_parser import parse_text
from ..parsers.xlsx_parser import parse_xlsx
from ..preprocessing.image_ops import PreprocessConfig, load_image, preprocess_image

IMAGE_FORMATS = frozenset({"png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp"})
TEXT_FORMATS = frozenset({"txt", "text", "md", "markdown"})
XLSX_FORMATS = frozenset({"xlsx", "xlsm"})


class UnsupportedFormatError(ValueError):
    """Raised when ExtractionRouter encounters an unsupported or ambiguous format."""


class ExtractionRouter:
    """Routes each document (and each PDF page) to the right offline extractor."""

    def __init__(
        self,
        ocr_manager: OCRManager | None = None,
        preprocess_config: PreprocessConfig | None = None,
        render_dpi: int = DEFAULT_RENDER_DPI,
        min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
        ocr_language: str = "en",
    ) -> None:
        self.ocr_manager = ocr_manager or OCRManager()
        self.preprocess_config = preprocess_config or PreprocessConfig()
        self.render_dpi = int(render_dpi)
        self.min_text_chars = int(min_text_chars)
        self.ocr_language = ocr_language

    def extract(
        self,
        path: str | Path,
        document_id: str,
        file_format: str | None = None,
        source_file: str | None = None,
        language: str | None = None,
        max_pages: int | None = None,
        on_stage: Callable[[str], None] | None = None,
    ) -> ParseResult:
        """Extract a document into a unified ``ParseResult`` with full provenance."""
        file_path = Path(path)
        fmt = (file_format or file_path.suffix.lstrip(".")).strip().lower()
        display_name = source_file or file_path.name
        lang = language or self.ocr_language

        if fmt == "pdf":
            return self._extract_pdf(
                file_path=file_path,
                document_id=document_id,
                source_file=display_name,
                language=lang,
                max_pages=max_pages,
                on_stage=on_stage,
            )
        if fmt == "docx":
            if on_stage:
                on_stage("extracting")
            return parse_docx(file_path, document_id=document_id, source_file=display_name)
        if fmt in XLSX_FORMATS:
            if on_stage:
                on_stage("extracting")
            return parse_xlsx(file_path, document_id=document_id, source_file=display_name)
        if fmt == "csv":
            if on_stage:
                on_stage("extracting")
            return parse_csv(file_path, document_id=document_id, source_file=display_name)
        if fmt == "pptx":
            if on_stage:
                on_stage("extracting")
            return parse_pptx(file_path, document_id=document_id, source_file=display_name)
        if fmt in TEXT_FORMATS:
            if on_stage:
                on_stage("extracting")
            return parse_text(
                file_path,
                document_id=document_id,
                source_file=display_name,
                format_hint=fmt,
            )
        if fmt in IMAGE_FORMATS:
            return self._extract_image(
                file_path=file_path,
                document_id=document_id,
                fmt=fmt,
                source_file=display_name,
                language=lang,
                on_stage=on_stage,
            )

        raise UnsupportedFormatError(f"Unsupported or ambiguous document format: '{fmt or 'unknown'}'.")

    def _extract_pdf(
        self,
        file_path: Path,
        document_id: str,
        source_file: str,
        language: str,
        max_pages: int | None,
        on_stage: Callable[[str], None] | None,
    ) -> ParseResult:
        result = ParseResult(
            document_id=document_id,
            source_file=source_file,
            format="pdf",
            source_method="native_pdf",
        )

        with fitz.open(str(file_path)) as doc:
            if doc.is_encrypted:
                result.has_errors = True
                result.warnings.append(
                    ParsedWarning(
                        stage="extraction_router",
                        code="encrypted_pdf",
                        message="PDF is encrypted or password-protected and cannot be extracted.",
                        severity="error",
                    )
                )
                return result

            total_pages = int(doc.page_count)
            pages_to_process = total_pages if max_pages is None else min(total_pages, int(max_pages))
            if max_pages is not None and total_pages > max_pages:
                result.warnings.append(
                    ParsedWarning(
                        stage="extraction_router",
                        code="page_limit_exceeded",
                        message=f"PDF has {total_pages} pages; processing first {pages_to_process} per limit.",
                        severity="warning",
                    )
                )

            native_pages: list[int] = []
            ocr_pages: list[int] = []
            failed_ocr_pages: list[int] = []
            engines_used: set[str] = set()

            if on_stage:
                on_stage("extracting")

            for idx in range(pages_to_process):
                page = doc.load_page(idx)
                page_number = idx + 1
                unit_id = f"{document_id}_page_{page_number}"
                needs_ocr, diag = is_scanned_page(page, min_text_chars=self.min_text_chars)

                if not needs_ocr:
                    unit = extract_pdf_page_native(
                        page,
                        document_id=document_id,
                        page_index=idx,
                        min_text_chars=self.min_text_chars,
                    )
                    native_pages.append(page_number)
                    engines_used.add("pymupdf")
                    result.units.append(unit)
                    continue

                # Scanned page -> render sequentially (one page at a time), preprocess, OCR
                if on_stage:
                    on_stage("ocr_processing")

                rect = page.rect
                unit = ParsedUnit(
                    unit_id=unit_id,
                    unit_type="page",
                    unit_index=idx,
                    page_number=page_number,
                    width=float(rect.width),
                    height=float(rect.height),
                    source_method="ocr_pdf_page",
                    metadata={
                        "coordinate_system": "image_pixels",
                        "render_dpi": self.render_dpi,
                        **diag,
                    },
                )

                try:
                    rendered = render_page_to_image(
                        file_path,
                        page_index=idx,
                        dpi=self.render_dpi,
                        output="numpy",
                    )
                    pre = preprocess_image(rendered, config=self.preprocess_config)
                    ocr_res = self.ocr_manager.recognize(pre.image, language=language)
                    unit.engine_name = ocr_res.engine_name
                    unit.model_version = ocr_res.model_version
                    unit.metadata["applied_ops"] = pre.applied_ops
                    unit.metadata["image_size"] = list(ocr_res.image_size)
                    unit.metadata["average_confidence"] = ocr_res.average_confidence
                    engines_used.add(ocr_res.engine_name)

                    for order, line in enumerate(ocr_res.lines, start=1):
                        unit.blocks.append(
                            ParsedBlock(
                                block_id=f"{unit_id}_ocr_{order:04d}",
                                block_type="ocr_line",
                                text=line.text,
                                bbox=line.bbox,
                                source_method="ocr_pdf_page",
                                confidence=line.confidence,
                                engine_name=ocr_res.engine_name,
                                model_version=ocr_res.model_version,
                                language=line.language or ocr_res.language,
                                reading_order=order,
                                metadata={"coordinate_system": ocr_res.coordinate_system},
                            )
                        )

                    if not unit.blocks:
                        unit.warnings.append(
                            ParsedWarning(
                                stage="ocr_processing",
                                code="ocr_empty_page",
                                message=f"OCR completed on page {page_number} but returned no text.",
                                unit_id=unit_id,
                                page_number=page_number,
                                severity="warning",
                            )
                        )
                    ocr_pages.append(page_number)

                except OCRUnavailableError as exc:
                    failed_ocr_pages.append(page_number)
                    result.has_errors = True
                    unit.warnings.append(
                        ParsedWarning(
                            stage="ocr_processing",
                            code="ocr_engine_unavailable",
                            message=f"Page {page_number} requires OCR but no offline OCR engine is available: {exc}",
                            unit_id=unit_id,
                            page_number=page_number,
                            severity="error",
                            details={"engine_statuses": exc.statuses},
                        )
                    )
                except Exception as exc:  # fail loudly per page, keep other pages intact
                    failed_ocr_pages.append(page_number)
                    result.has_errors = True
                    unit.warnings.append(
                        ParsedWarning(
                            stage="ocr_processing",
                            code="ocr_page_failed",
                            message=f"OCR failed on page {page_number}: {exc}",
                            unit_id=unit_id,
                            page_number=page_number,
                            severity="error",
                        )
                    )

                result.units.append(unit)

            if native_pages and ocr_pages:
                result.source_method = "mixed_pdf"
            elif ocr_pages or failed_ocr_pages:
                result.source_method = "ocr_pdf"
            else:
                result.source_method = "native_pdf"

            result.metadata = {
                "page_count": total_pages,
                "pages_processed": pages_to_process,
                "digital_pages": native_pages,
                "ocr_pages": ocr_pages,
                "failed_ocr_pages": failed_ocr_pages,
                "engines_used": sorted(engines_used),
                "pdf_metadata": {k: v for k, v in (doc.metadata or {}).items() if v},
            }

        return result

    def _extract_image(
        self,
        file_path: Path,
        document_id: str,
        fmt: str,
        source_file: str,
        language: str,
        on_stage: Callable[[str], None] | None,
    ) -> ParseResult:
        if on_stage:
            on_stage("ocr_processing")

        unit_id = f"{document_id}_page_1"
        unit = ParsedUnit(
            unit_id=unit_id,
            unit_type="image",
            unit_index=0,
            page_number=1,
            source_method="ocr_image",
            metadata={"coordinate_system": "image_pixels"},
        )
        result = ParseResult(
            document_id=document_id,
            source_file=source_file,
            format=fmt,
            source_method="ocr_image",
            units=[unit],
        )

        try:
            raw_img = load_image(file_path)
            h, w = raw_img.shape[:2]
            unit.width = float(w)
            unit.height = float(h)

            pre = preprocess_image(raw_img, config=self.preprocess_config)
            ocr_res = self.ocr_manager.recognize(pre.image, language=language)

            unit.engine_name = ocr_res.engine_name
            unit.model_version = ocr_res.model_version
            unit.metadata["applied_ops"] = pre.applied_ops
            unit.metadata["image_size"] = list(ocr_res.image_size)
            unit.metadata["average_confidence"] = ocr_res.average_confidence

            for order, line in enumerate(ocr_res.lines, start=1):
                unit.blocks.append(
                    ParsedBlock(
                        block_id=f"{unit_id}_ocr_{order:04d}",
                        block_type="ocr_line",
                        text=line.text,
                        bbox=line.bbox,
                        source_method="ocr_image",
                        confidence=line.confidence,
                        engine_name=ocr_res.engine_name,
                        model_version=ocr_res.model_version,
                        language=line.language or ocr_res.language,
                        reading_order=order,
                        metadata={"coordinate_system": ocr_res.coordinate_system},
                    )
                )

            if not unit.blocks:
                unit.warnings.append(
                    ParsedWarning(
                        stage="ocr_processing",
                        code="ocr_empty_image",
                        message="OCR completed on image but returned no text.",
                        unit_id=unit_id,
                        page_number=1,
                        severity="warning",
                    )
                )

            result.metadata = {
                "engines_used": [ocr_res.engine_name],
                "image_size": list(ocr_res.image_size),
                "average_confidence": ocr_res.average_confidence,
            }

        except OCRUnavailableError as exc:
            result.has_errors = True
            unit.warnings.append(
                ParsedWarning(
                    stage="ocr_processing",
                    code="ocr_engine_unavailable",
                    message=f"Image requires OCR but no offline OCR engine is available: {exc}",
                    unit_id=unit_id,
                    page_number=1,
                    severity="error",
                    details={"engine_statuses": exc.statuses},
                )
            )
        except Exception as exc:
            result.has_errors = True
            unit.warnings.append(
                ParsedWarning(
                    stage="ocr_processing",
                    code="ocr_image_failed",
                    message=f"OCR failed on image '{source_file}': {exc}",
                    unit_id=unit_id,
                    page_number=1,
                    severity="error",
                )
            )

        return result
