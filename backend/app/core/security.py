"""Security helpers: path safety, upload validation, magic MIME detection, hashing, prompt sanitization."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path

from backend.app.core.config import get_settings

class SecurityError(ValueError):
    """Raised when an input violates a security constraint."""


_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]+')
_WHITESPACE_RE = re.compile(r"\s+")

_INJECTION_PATTERNS = [
    (re.compile(r"<\|(?:im_start|im_end|system|assistant|user|endoftext)\|>", re.IGNORECASE), "[FILTERED_TOKEN]"),
    (re.compile(r"\[/?(?:INST|SYS)\]", re.IGNORECASE), "[FILTERED_TAG]"),
    (re.compile(r"(?im)^\s*(?:###\s*)?(?:system|developer)\s*:\s*"), "[DOC_TEXT_LABEL] "),
]

SUPPORTED_MIME_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".md": "text/markdown",
}

BINARY_MIMES_BY_EXT: dict[str, set[str]] = {
    ".pdf": {"application/pdf"},
    ".png": {"image/png"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".tif": {"image/tiff"},
    ".tiff": {"image/tiff"},
    ".bmp": {"image/bmp"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    ".xlsm": {"application/vnd.ms-excel.sheet.macroEnabled.12"},
    ".pptx": {"application/vnd.openxmlformats-officedocument.presentationml.presentation"},
    ".csv": {"text/csv", "text/plain"},
    ".txt": {"text/plain"},
    ".md": {"text/markdown", "text/plain"},
}


def safe_join(base_dir: Path | str, *parts: str) -> Path:
    """Join paths safely and raise SecurityError on traversal outside base_dir."""
    base = Path(base_dir).resolve()
    cleaned_parts: list[str] = []
    for part in parts:
        if "\x00" in part:
            raise SecurityError("Null byte detected in path component.")
        normalized = part.replace("\\", "/")
        if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
            raise SecurityError(f"Absolute path component not allowed: {part!r}")
        for seg in normalized.split("/"):
            if seg == "..":
                raise SecurityError(f"Path traversal detected: {part!r}")
            if seg and seg != ".":
                cleaned_parts.append(seg)

    target = base.joinpath(*cleaned_parts).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise SecurityError(f"Resolved path escapes base directory: {target!r}") from exc
    return target


def sanitize_filename(filename: str, max_length: int = 180) -> str:
    """Strip directory components and dangerous characters from an uploaded filename."""
    if not filename or "\x00" in filename:
        raise SecurityError("Invalid filename.")
    # Handle both POSIX and Windows separators regardless of host OS.
    name = filename.replace("\\", "/").split("/")[-1].strip()
    name = _INVALID_FILENAME_CHARS_RE.sub("_", name)
    name = _WHITESPACE_RE.sub(" ", name).strip(" .")
    if not name:
        return "document"

    path_obj = Path(name)
    stem = path_obj.stem.strip(" .") or "document"
    suffix = path_obj.suffix.lower()
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"file_{stem}"

    max_stem = max(1, max_length - len(suffix))
    stem = stem[:max_stem]
    return f"{stem}{suffix}"


def validate_extension(filename: str, allowed_extensions: set[str] | None = None) -> str:
    """Return lowercase normalized file extension if allowed, else raise SecurityError."""
    ext = Path(sanitize_filename(filename)).suffix.lower()
    allowed = allowed_extensions
    if allowed is None:
        allowed = {e.lower() for e in get_settings().security.allowed_extensions}
    if not ext or ext not in allowed:
        raise SecurityError(f"Unsupported file extension: {ext or '(none)'}")
    return ext


def validate_upload_size(size_bytes: int, max_size_bytes: int | None = None) -> None:
    """Ensure uploaded file size is non-empty and within configured limits."""
    limit = max_size_bytes if max_size_bytes is not None else get_settings().max_upload_size_bytes
    if size_bytes <= 0:
        raise SecurityError("Uploaded file is empty.")
    if size_bytes > limit:
        raise SecurityError(
            f"Uploaded file size ({size_bytes} bytes) exceeds maximum allowed ({limit} bytes)."
        )


def compute_sha256(source: Path | bytes, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest from a file path or raw bytes."""
    hasher = hashlib.sha256()
    if isinstance(source, (bytes, bytearray, memoryview)):
        hasher.update(source)
        return hasher.hexdigest()

    path = Path(source)
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _detect_ooxml_mime(source: Path | bytes) -> str | None:
    """Inspect a ZIP container safely to distinguish DOCX, XLSX, XLSM, PPTX."""
    settings = get_settings()
    max_entries = settings.security.max_zip_entries
    max_uncompressed = settings.security.max_zip_uncompressed_mb * 1024 * 1024

    try:
        zf_input: Path | io.BytesIO = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
        with zipfile.ZipFile(zf_input, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise SecurityError("Archive contains too many entries (possible zip bomb).")
            total_uncompressed = sum(info.file_size for info in infos)
            if total_uncompressed > max_uncompressed:
                raise SecurityError("Archive uncompressed size exceeds safety limit (possible zip bomb).")
            names = {info.filename.lower() for info in infos}
    except zipfile.BadZipFile:
        return None

    if "word/document.xml" in names:
        return SUPPORTED_MIME_BY_EXT[".docx"]
    if "xl/workbook.xml" in names:
        if any(name.endswith("vbaproject.bin") for name in names):
            return SUPPORTED_MIME_BY_EXT[".xlsm"]
        return SUPPORTED_MIME_BY_EXT[".xlsx"]
    if "ppt/presentation.xml" in names:
        return SUPPORTED_MIME_BY_EXT[".pptx"]
    return "application/zip"


def _looks_like_text(sample: bytes) -> bool:
    if not sample:
        return True
    if b"\x00" in sample:
        return False
    # Reject samples with excessive non-printable control bytes.
    control_count = sum(1 for b in sample if b < 32 and b not in (9, 10, 13))
    if control_count / len(sample) > 0.05:
        return False
    return True


def detect_magic_mime(source: Path | str | bytes, filename: str | None = None) -> str:
    """Detect MIME type from file signature/content rather than extension alone."""
    raw_bytes: bytes | None = None
    path: Path | None = None

    if isinstance(source, (bytes, bytearray)):
        raw_bytes = bytes(source)
        head = raw_bytes[:4096]
    else:
        path = Path(source)
        if filename is None:
            filename = path.name
        with path.open("rb") as handle:
            head = handle.read(4096)

    if not head:
        return "application/x-empty"

    # Binary signatures
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return "image/tiff"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "application/x-ole-storage"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        ooxml_mime = _detect_ooxml_mime(raw_bytes if raw_bytes is not None else path)  # type: ignore[arg-type]
        return ooxml_mime or "application/zip"
    if head.startswith(b"MZ"):
        return "application/x-msdownload"
    if head.startswith(b"\x7fELF"):
        return "application/x-elf"

    # Text formats (CSV / MD / TXT)
    if _looks_like_text(head):
        ext = Path(filename).suffix.lower() if filename else ""
        if ext == ".csv":
            return "text/csv"
        if ext in (".md", ".markdown"):
            return "text/markdown"
        return "text/plain"

    return "application/octet-stream"


def validate_mime_matches_extension(mime_type: str, filename: str) -> None:
    """Reject files whose detected magic MIME disagrees with the claimed extension."""
    ext = Path(sanitize_filename(filename)).suffix.lower()
    expected = BINARY_MIMES_BY_EXT.get(ext)
    if expected is None:
        raise SecurityError(f"Unsupported file extension: {ext or '(none)'}")
    if mime_type not in expected:
        raise SecurityError(
            f"File content type ({mime_type}) does not match extension ({ext})."
        )


def sanitize_for_prompt(text: str, max_chars: int | None = None) -> str:
    """Neutralize prompt-injection control tokens and strip unsafe control bytes."""
    if not text:
        return ""
    limit = max_chars if max_chars is not None else get_settings().security.evidence_max_chars_per_block
    cleaned = text.replace("\x00", "")
    cleaned = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]", "", cleaned)
    for pattern, replacement in _INJECTION_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    # Prevent closing our untrusted evidence fence from inside document text.
    cleaned = re.sub(r"</\s*document_evidence\s*>", "[/document_evidence]", cleaned, flags=re.IGNORECASE)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit] + "\n...[truncated]"
    return cleaned


def wrap_untrusted_document_text(
    text: str,
    document_id: str,
    page_number: int | None = None,
) -> str:
    """Wrap document text with explicit untrusted-data boundaries for LLM prompts."""
    safe_doc_id = re.sub(r"[^A-Za-z0-9_.-]", "", document_id)
    page_attr = f' page="{page_number}"' if page_number is not None else ""
    sanitized = sanitize_for_prompt(text)
    return (
        f'<document_evidence document_id="{safe_doc_id}"{page_attr}>\n'
        f"{sanitized}\n"
        "</document_evidence>"
    )
