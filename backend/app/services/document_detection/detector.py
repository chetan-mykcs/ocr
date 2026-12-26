"""Content- and signature-based document format detector."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backend.app.core.config import get_settings
from backend.app.core.security import SecurityError, detect_magic_mime
from backend.app.schemas.document import ContentKind


class DetectedFileInfo(BaseModel):
    format: str
    mime_type: str
    valid: bool
    page_count: int | None = None
    sheet_count: int | None = None
    slide_count: int | None = None
    encrypted: bool = False
    content_kind: ContentKind = ContentKind.UNKNOWN
    recommended_parser: str = "unsupported"
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


_MIME_TO_FORMAT: dict[str, str] = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/tiff": "tiff",
    "image/bmp": "bmp",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel.sheet.macroEnabled.12": "xlsm",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "text/csv": "csv",
    "text/markdown": "md",
    "text/plain": "txt",
}


def _inspect_pdf(path: Path, mime_type: str) -> DetectedFileInfo:
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return DetectedFileInfo(
            format="pdf",
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="pdf",
            error="PyMuPDF (fitz) is not installed.",
        )

    min_chars = get_settings().processing.pdf_digital_text_min_chars
    try:
        doc = fitz.open(str(path))
    except Exception as exc:
        return DetectedFileInfo(
            format="pdf",
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="pdf",
            error=f"Invalid or corrupted PDF: {exc}",
        )

    try:
        if doc.is_encrypted:
            return DetectedFileInfo(
                format="pdf",
                mime_type=mime_type,
                valid=False,
                page_count=None,
                encrypted=True,
                content_kind=ContentKind.UNKNOWN,
                recommended_parser="pdf",
                error="PDF is encrypted or password-protected.",
            )

        page_count = len(doc)
        sample_limit = min(page_count, 20)
        digital_pages = 0
        scanned_pages = 0
        for i in range(sample_limit):
            page = doc[i]
            text = (page.get_text("text") or "").strip()
            if len(text) >= min_chars:
                digital_pages += 1
            else:
                scanned_pages += 1

        if page_count == 0:
            content_kind = ContentKind.UNKNOWN
        elif digital_pages > 0 and scanned_pages == 0:
            content_kind = ContentKind.DIGITAL
        elif scanned_pages > 0 and digital_pages == 0:
            content_kind = ContentKind.SCANNED
        else:
            content_kind = ContentKind.MIXED

        return DetectedFileInfo(
            format="pdf",
            mime_type=mime_type,
            valid=True,
            page_count=page_count,
            encrypted=False,
            content_kind=content_kind,
            recommended_parser="pdf",
            metadata={
                "sampled_pages": sample_limit,
                "digital_pages_in_sample": digital_pages,
                "scanned_pages_in_sample": scanned_pages,
            },
        )
    finally:
        doc.close()


def _inspect_image(path: Path, fmt: str, mime_type: str) -> DetectedFileInfo:
    try:
        from PIL import Image
    except ImportError:
        return DetectedFileInfo(
            format=fmt,
            mime_type=mime_type,
            valid=True,
            page_count=1,
            content_kind=ContentKind.IMAGE,
            recommended_parser="image_ocr",
        )

    try:
        with Image.open(path) as img:
            width, height = img.size
            mode = img.mode
            frames = getattr(img, "n_frames", 1)
            img.verify()
        return DetectedFileInfo(
            format=fmt,
            mime_type=mime_type,
            valid=True,
            page_count=int(frames),
            content_kind=ContentKind.IMAGE,
            recommended_parser="image_ocr",
            metadata={"width": width, "height": height, "mode": mode},
        )
    except Exception as exc:
        return DetectedFileInfo(
            format=fmt,
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.IMAGE,
            recommended_parser="image_ocr",
            error=f"Invalid or corrupted image: {exc}",
        )


def _inspect_docx(path: Path, mime_type: str) -> DetectedFileInfo:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("Missing word/document.xml")
        return DetectedFileInfo(
            format="docx",
            mime_type=mime_type,
            valid=True,
            content_kind=ContentKind.DIGITAL,
            recommended_parser="docx",
        )
    except Exception as exc:
        return DetectedFileInfo(
            format="docx",
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="docx",
            error=f"Invalid DOCX file: {exc}",
        )


def _inspect_xlsx(path: Path, fmt: str, mime_type: str) -> DetectedFileInfo:
    try:
        import openpyxl

        wb = openpyxl.load_workbook(filename=str(path), read_only=True, data_only=True)
        try:
            sheet_names = list(wb.sheetnames)
        finally:
            wb.close()
        return DetectedFileInfo(
            format=fmt,
            mime_type=mime_type,
            valid=True,
            sheet_count=len(sheet_names),
            content_kind=ContentKind.STRUCTURED,
            recommended_parser="xlsx",
            metadata={"sheet_names": sheet_names},
        )
    except Exception as exc:
        return DetectedFileInfo(
            format=fmt,
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.STRUCTURED,
            recommended_parser="xlsx",
            error=f"Invalid {fmt.upper()} workbook: {exc}",
        )


def _inspect_pptx(path: Path, mime_type: str) -> DetectedFileInfo:
    try:
        from pptx import Presentation

        prs = Presentation(str(path))
        slide_count = len(prs.slides)
        return DetectedFileInfo(
            format="pptx",
            mime_type=mime_type,
            valid=True,
            slide_count=slide_count,
            page_count=slide_count,
            content_kind=ContentKind.DIGITAL,
            recommended_parser="pptx",
        )
    except Exception as exc:
        return DetectedFileInfo(
            format="pptx",
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.DIGITAL,
            recommended_parser="pptx",
            error=f"Invalid PPTX presentation: {exc}",
        )


def _inspect_text(path: Path, fmt: str, mime_type: str) -> DetectedFileInfo:
    try:
        sample = path.read_bytes()[:65536]
        if b"\x00" in sample:
            return DetectedFileInfo(
                format=fmt,
                mime_type="application/octet-stream",
                valid=False,
                content_kind=ContentKind.UNKNOWN,
                recommended_parser="unsupported",
                error="File contains binary null bytes and is not valid plain text.",
            )
        return DetectedFileInfo(
            format=fmt,
            mime_type=mime_type,
            valid=True,
            page_count=1,
            content_kind=ContentKind.STRUCTURED if fmt == "csv" else ContentKind.DIGITAL,
            recommended_parser="csv" if fmt == "csv" else "text",
        )
    except Exception as exc:
        return DetectedFileInfo(
            format=fmt,
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="unsupported",
            error=f"Failed to read text file: {exc}",
        )


def inspect_file(path: Path | str, filename: str | None = None) -> DetectedFileInfo:
    """Inspect a file using magic signatures and lightweight structure probing."""
    file_path = Path(path)
    if not file_path.is_file():
        return DetectedFileInfo(
            format="unknown",
            mime_type="application/octet-stream",
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="unsupported",
            error="File does not exist.",
        )

    try:
        mime_type = detect_magic_mime(file_path, filename=filename or file_path.name)
    except SecurityError as exc:
        return DetectedFileInfo(
            format="unknown",
            mime_type="application/octet-stream",
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="unsupported",
            error=str(exc),
        )

    if mime_type == "application/x-ole-storage":
        return DetectedFileInfo(
            format="legacy_office",
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="unsupported",
            error="Legacy binary Office formats (.doc/.xls/.ppt) require local conversion to OOXML.",
        )

    fmt = _MIME_TO_FORMAT.get(mime_type)
    if fmt is None:
        return DetectedFileInfo(
            format="unknown",
            mime_type=mime_type,
            valid=False,
            content_kind=ContentKind.UNKNOWN,
            recommended_parser="unsupported",
            error=f"Unsupported detected MIME type: {mime_type}",
        )

    if fmt == "pdf":
        return _inspect_pdf(file_path, mime_type)
    if fmt in ("png", "jpg", "tiff", "bmp"):
        return _inspect_image(file_path, fmt, mime_type)
    if fmt == "docx":
        return _inspect_docx(file_path, mime_type)
    if fmt in ("xlsx", "xlsm"):
        return _inspect_xlsx(file_path, fmt, mime_type)
    if fmt == "pptx":
        return _inspect_pptx(file_path, mime_type)
    return _inspect_text(file_path, fmt, mime_type)
