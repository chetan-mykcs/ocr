"""Native CSV parser with automatic encoding and delimiter detection."""

from __future__ import annotations

import csv
from pathlib import Path

try:
    import chardet
except ImportError:  # pragma: no cover
    chardet = None  # type: ignore[assignment]

from .base import (
    ParsedBlock,
    ParsedCell,
    ParsedTable,
    ParsedUnit,
    ParsedWarning,
    ParseResult,
)


def _detect_encoding(raw: bytes) -> tuple[str, float | None]:
    """Detect file encoding via chardet with safe UTF-8 / Latin-1 fallbacks."""
    if not raw:
        return "utf-8", 1.0
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", 1.0
    if chardet is not None:
        detected = chardet.detect(raw[:131072])
        enc = detected.get("encoding")
        conf = detected.get("confidence")
        if enc:
            try:
                raw.decode(enc)
                return enc, float(conf) if conf is not None else None
            except (LookupError, UnicodeDecodeError):
                pass
    for fallback in ("utf-8", "cp1252", "latin-1"):
        try:
            raw.decode(fallback)
            return fallback, None
        except UnicodeDecodeError:
            continue
    return "latin-1", None


def _detect_delimiter(sample: str) -> str:
    """Detect CSV delimiter using csv.Sniffer with comma fallback."""
    if not sample.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample[:65536], delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        # Simple frequency fallback on first non-empty line
        first_line = next((ln for ln in sample.splitlines() if ln.strip()), "")
        counts = {d: first_line.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)  # type: ignore[arg-type]
        return best if counts[best] > 0 else ","


def parse_csv(
    path: str | Path,
    document_id: str,
    source_file: str | None = None,
    max_rows: int = 10000,
) -> ParseResult:
    """Parse a CSV file preserving row and column indices."""
    file_path = Path(path)
    raw = file_path.read_bytes()
    encoding, enc_conf = _detect_encoding(raw)
    text = raw.decode(encoding, errors="replace")
    delimiter = _detect_delimiter(text)

    unit_id = f"{document_id}_sheet_1"
    table_id = f"{unit_id}_table_001"
    unit = ParsedUnit(
        unit_id=unit_id,
        unit_type="sheet",
        unit_index=0,
        page_number=1,
        sheet_name=file_path.stem,
        source_method="native_csv",
        engine_name="stdlib_csv",
    )

    reader = csv.reader(text.splitlines(), delimiter=delimiter)
    cells: list[ParsedCell] = []
    header: list[str] = []
    row_count = 0
    col_count = 0
    block_order = 0
    warnings: list[ParsedWarning] = []

    for r_idx, row in enumerate(reader):
        if r_idx >= max_rows:
            warnings.append(
                ParsedWarning(
                    stage="csv_parser",
                    code="csv_truncated",
                    message=f"CSV exceeded max_rows={max_rows}; remaining rows were not indexed.",
                    unit_id=unit_id,
                    page_number=1,
                    severity="warning",
                )
            )
            break

        if r_idx == 0:
            header = [c.strip() for c in row]

        row_count += 1
        col_count = max(col_count, len(row))
        row_parts: list[str] = []

        for c_idx, val in enumerate(row):
            clean = val.strip()
            cells.append(
                ParsedCell(
                    row_index=r_idx,
                    col_index=c_idx,
                    text=clean,
                    value=clean,
                    is_header=(r_idx == 0),
                    sheet_name=file_path.stem,
                )
            )
            if clean:
                if r_idx > 0 and c_idx < len(header) and header[c_idx]:
                    row_parts.append(f"{header[c_idx]}: {clean}")
                else:
                    row_parts.append(clean)

        if row_parts:
            block_order += 1
            unit.blocks.append(
                ParsedBlock(
                    block_id=f"{unit_id}_row_{r_idx + 1:04d}",
                    block_type="cell_range",
                    text=" | ".join(row_parts),
                    bbox=None,
                    source_method="native_csv",
                    confidence=None,
                    engine_name="stdlib_csv",
                    reading_order=block_order,
                    table_id=table_id,
                    metadata={"row_index": r_idx},
                )
            )

    if cells:
        unit.tables.append(
            ParsedTable(
                table_id=table_id,
                cells=cells,
                row_count=row_count,
                col_count=col_count,
                title=file_path.name,
                sheet_name=file_path.stem,
                source_method="native_csv",
            )
        )

    unit.warnings.extend(warnings)
    unit.metadata = {
        "encoding": encoding,
        "encoding_confidence": enc_conf,
        "delimiter": delimiter,
        "row_count": row_count,
        "col_count": col_count,
    }

    return ParseResult(
        document_id=document_id,
        source_file=source_file or file_path.name,
        format="csv",
        source_method="native_csv",
        units=[unit],
        metadata=dict(unit.metadata),
    )
