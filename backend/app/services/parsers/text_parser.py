"""Native TXT and Markdown parser preserving headings and line structure."""

from __future__ import annotations

import re
from pathlib import Path

try:
    import chardet
except ImportError:  # pragma: no cover
    chardet = None  # type: ignore[assignment]

from .base import ParsedBlock, ParsedUnit, ParseResult

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_MD_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")


def _read_text_with_encoding(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace"), "utf-8-sig"
    if chardet is not None and raw:
        detected = chardet.detect(raw[:131072])
        enc = detected.get("encoding")
        if enc:
            try:
                return raw.decode(enc), enc
            except (LookupError, UnicodeDecodeError):
                pass
    for fallback in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(fallback), fallback
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1"


def parse_text(
    path: str | Path,
    document_id: str,
    source_file: str | None = None,
    format_hint: str | None = None,
) -> ParseResult:
    """Parse plain text or Markdown preserving paragraph and heading structure."""
    file_path = Path(path)
    text, encoding = _read_text_with_encoding(file_path)
    ext = (format_hint or file_path.suffix.lstrip(".")).lower()
    is_markdown = ext in ("md", "markdown")
    fmt = "md" if is_markdown else "txt"
    source_method = "native_markdown" if is_markdown else "native_text"

    unit_id = f"{document_id}_section_1"
    unit = ParsedUnit(
        unit_id=unit_id,
        unit_type="section",
        unit_index=0,
        page_number=1,
        source_method=source_method,
        engine_name="native_text_reader",
        metadata={"encoding": encoding},
    )

    lines = text.splitlines()
    buffer: list[str] = []
    buffer_start_line = 1
    order = 0

    def flush_buffer(end_line: int) -> None:
        nonlocal order
        if not buffer:
            return
        content = "\n".join(buffer).strip()
        buffer.clear()
        if not content:
            return
        first_line = content.splitlines()[0]
        block_type = "list_item" if _MD_LIST_RE.match(first_line) else "paragraph"
        order += 1
        unit.blocks.append(
            ParsedBlock(
                block_id=f"{unit_id}_block_{order:04d}",
                block_type=block_type,
                text=content,
                bbox=None,
                source_method=source_method,
                confidence=None,
                engine_name="native_text_reader",
                reading_order=order,
                metadata={"line_start": buffer_start_line, "line_end": end_line},
            )
        )

    for line_no, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            flush_buffer(line_no - 1)
            continue

        if is_markdown:
            match = _MD_HEADING_RE.match(stripped)
            if match:
                flush_buffer(line_no - 1)
                level = len(match.group(1))
                heading_text = match.group(2).strip()
                order += 1
                unit.blocks.append(
                    ParsedBlock(
                        block_id=f"{unit_id}_block_{order:04d}",
                        block_type="heading",
                        text=heading_text,
                        bbox=None,
                        source_method=source_method,
                        confidence=None,
                        engine_name="native_text_reader",
                        reading_order=order,
                        metadata={"heading_level": level, "line_start": line_no, "line_end": line_no},
                    )
                )
                continue

        if not buffer:
            buffer_start_line = line_no
        buffer.append(raw_line)

    flush_buffer(len(lines))

    return ParseResult(
        document_id=document_id,
        source_file=source_file or file_path.name,
        format=fmt,
        source_method=source_method,
        units=[unit],
        metadata={"encoding": encoding, "line_count": len(lines)},
    )
