"""Shared dataclasses for native document parsers.

Kept intentionally free of imports from ``app.schemas`` or ``app.database``
so parsers stay decoupled and avoid circular dependencies while aligning
cleanly with the Unified Document Model described in PROJECT.md §6.8.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ParsedWarning:
    """Structured warning produced during parsing or OCR."""

    stage: str
    message: str
    code: str = "warning"
    unit_id: str | None = None
    page_number: int | None = None
    severity: str = "warning"  # "warning" | "error"
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "message": self.message,
            "code": self.code,
            "unit_id": self.unit_id,
            "page_number": self.page_number,
            "severity": self.severity,
            "details": dict(self.details),
        }


@dataclass(slots=True)
class ParsedCell:
    """Single cell inside a parsed table or spreadsheet."""

    row_index: int
    col_index: int
    text: str
    cell_coordinate: str | None = None
    formula: str | None = None
    value: Any = None
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False
    is_merged: bool = False
    sheet_name: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_index": self.row_index,
            "col_index": self.col_index,
            "text": self.text,
            "cell_coordinate": self.cell_coordinate,
            "formula": self.formula,
            "value": self.value,
            "row_span": self.row_span,
            "col_span": self.col_span,
            "is_header": self.is_header,
            "is_merged": self.is_merged,
            "sheet_name": self.sheet_name,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class ParsedTable:
    """Structured table preserving row/column indices and cell references."""

    table_id: str
    cells: list[ParsedCell] = field(default_factory=list)
    row_count: int = 0
    col_count: int = 0
    title: str | None = None
    sheet_name: str | None = None
    bbox: list[float] | None = None
    source_method: str = "native"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_rows(self) -> list[list[str]]:
        """Render the table as a dense 2D list of cell texts."""
        if not self.cells:
            return []
        max_r = max(self.row_count, max(c.row_index for c in self.cells) + 1)
        max_c = max(self.col_count, max(c.col_index for c in self.cells) + 1)
        grid = [["" for _ in range(max_c)] for _ in range(max_r)]
        for cell in self.cells:
            if 0 <= cell.row_index < max_r and 0 <= cell.col_index < max_c:
                grid[cell.row_index][cell.col_index] = cell.text
        return grid

    def to_plain_text(self) -> str:
        """Render table rows as tab-separated lines for indexing/search."""
        return "\n".join("\t".join(row) for row in self.to_rows() if any(row))

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "row_count": self.row_count,
            "col_count": self.col_count,
            "title": self.title,
            "sheet_name": self.sheet_name,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "source_method": self.source_method,
            "metadata": dict(self.metadata),
            "cells": [c.to_dict() for c in self.cells],
        }


@dataclass(slots=True)
class ParsedBlock:
    """Atomic extracted text or table block with full provenance."""

    block_id: str
    block_type: str  # "heading" | "paragraph" | "list_item" | "table" | "note" | "ocr_line" | "cell_range"
    text: str
    bbox: list[float] | None = None
    source_method: str = "native"
    confidence: float | None = None
    engine_name: str | None = None
    model_version: str | None = None
    language: str | None = None
    reading_order: int = 0
    table_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "block_id": self.block_id,
            "block_type": self.block_type,
            "text": self.text,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "source_method": self.source_method,
            "confidence": self.confidence,
            "engine_name": self.engine_name,
            "model_version": self.model_version,
            "language": self.language,
            "reading_order": self.reading_order,
            "table_id": self.table_id,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class ParsedUnit:
    """Page, slide, sheet, or logical document section."""

    unit_id: str
    unit_type: str  # "page" | "slide" | "sheet" | "section" | "image"
    unit_index: int = 0
    page_number: int | None = None
    sheet_name: str | None = None
    width: float | None = None
    height: float | None = None
    source_method: str = "native"
    engine_name: str | None = None
    model_version: str | None = None
    blocks: list[ParsedBlock] = field(default_factory=list)
    tables: list[ParsedTable] = field(default_factory=list)
    warnings: list[ParsedWarning] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def full_text(self) -> str:
        """Join non-empty block texts in reading order."""
        ordered = sorted(self.blocks, key=lambda b: b.reading_order)
        return "\n".join(b.text for b in ordered if b.text and b.text.strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "unit_type": self.unit_type,
            "unit_index": self.unit_index,
            "page_number": self.page_number,
            "sheet_name": self.sheet_name,
            "width": self.width,
            "height": self.height,
            "source_method": self.source_method,
            "engine_name": self.engine_name,
            "model_version": self.model_version,
            "blocks": [b.to_dict() for b in self.blocks],
            "tables": [t.to_dict() for t in self.tables],
            "warnings": [w.to_dict() for w in self.warnings],
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class ParseResult:
    """Unified output emitted by every parser and by ExtractionRouter."""

    document_id: str
    source_file: str
    format: str
    units: list[ParsedUnit] = field(default_factory=list)
    warnings: list[ParsedWarning] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    source_method: str = "native"
    has_errors: bool = False

    def all_warnings(self) -> list[ParsedWarning]:
        items = list(self.warnings)
        for unit in self.units:
            items.extend(unit.warnings)
        return items

    def total_blocks(self) -> int:
        return sum(len(u.blocks) for u in self.units)

    def total_tables(self) -> int:
        return sum(len(u.tables) for u in self.units)

    def full_text(self) -> str:
        return "\n\n".join(u.full_text() for u in self.units if u.full_text().strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "source_file": self.source_file,
            "format": self.format,
            "source_method": self.source_method,
            "has_errors": self.has_errors,
            "metadata": dict(self.metadata),
            "units": [u.to_dict() for u in self.units],
            "warnings": [w.to_dict() for w in self.warnings],
        }
