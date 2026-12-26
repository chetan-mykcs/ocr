"""Native DOCX parser using python-docx.

Preserves paragraphs, heading hierarchy, document metadata, and tables
with exact row/column indices in document body order.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import docx
from docx.document import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from .base import (
    ParsedBlock,
    ParsedCell,
    ParsedTable,
    ParsedUnit,
    ParseResult,
)


def _iter_block_items(document: DocxDocument) -> Iterator[Paragraph | Table]:
    """Yield paragraphs and tables in the exact order they appear in the DOCX body."""
    body = document.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


def parse_docx(
    path: str | Path,
    document_id: str,
    source_file: str | None = None,
) -> ParseResult:
    """Parse a DOCX file preserving paragraphs, headings, and tables."""
    file_path = Path(path)
    doc = docx.Document(str(file_path))

    core = doc.core_properties
    doc_meta = {
        "title": core.title or None,
        "author": core.author or None,
        "subject": core.subject or None,
        "keywords": core.keywords or None,
        "created": core.created.isoformat() if core.created else None,
        "modified": core.modified.isoformat() if core.modified else None,
        "python_docx_version": getattr(docx, "__version__", None),
    }

    unit_id = f"{document_id}_section_1"
    unit = ParsedUnit(
        unit_id=unit_id,
        unit_type="section",
        unit_index=0,
        page_number=1,
        source_method="native_docx",
        engine_name="python-docx",
        model_version=getattr(docx, "__version__", None),
        metadata={"note": "DOCX flow documents do not carry fixed page boundaries natively."},
    )

    order = 0
    table_counter = 0

    for item in _iter_block_items(doc):
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            style_name = (item.style.name if item.style else "") or ""
            style_lower = style_name.lower()
            if style_lower.startswith("heading") or style_lower == "title":
                block_type = "heading"
            elif "list" in style_lower:
                block_type = "list_item"
            else:
                block_type = "paragraph"

            order += 1
            unit.blocks.append(
                ParsedBlock(
                    block_id=f"{unit_id}_block_{order:04d}",
                    block_type=block_type,
                    text=text,
                    bbox=None,
                    source_method="native_docx",
                    confidence=None,
                    engine_name="python-docx",
                    model_version=getattr(docx, "__version__", None),
                    reading_order=order,
                    metadata={"style": style_name} if style_name else {},
                )
            )
        elif isinstance(item, Table):
            table_counter += 1
            table_id = f"{unit_id}_table_{table_counter:03d}"
            cells: list[ParsedCell] = []
            max_cols = 0

            for r_idx, row in enumerate(item.rows):
                row_cells = row.cells
                max_cols = max(max_cols, len(row_cells))
                for c_idx, cell in enumerate(row_cells):
                    cell_text = cell.text.strip()
                    cells.append(
                        ParsedCell(
                            row_index=r_idx,
                            col_index=c_idx,
                            text=cell_text,
                            value=cell_text,
                            is_header=(r_idx == 0),
                        )
                    )

            parsed_table = ParsedTable(
                table_id=table_id,
                cells=cells,
                row_count=len(item.rows),
                col_count=max_cols,
                source_method="native_docx",
            )
            unit.tables.append(parsed_table)

            table_text = parsed_table.to_plain_text()
            if table_text.strip():
                order += 1
                unit.blocks.append(
                    ParsedBlock(
                        block_id=f"{unit_id}_block_{order:04d}",
                        block_type="table",
                        text=table_text,
                        bbox=None,
                        source_method="native_docx",
                        confidence=None,
                        engine_name="python-docx",
                        model_version=getattr(docx, "__version__", None),
                        reading_order=order,
                        table_id=table_id,
                        metadata={
                            "row_count": parsed_table.row_count,
                            "col_count": parsed_table.col_count,
                        },
                    )
                )

    return ParseResult(
        document_id=document_id,
        source_file=source_file or file_path.name,
        format="docx",
        source_method="native_docx",
        units=[unit],
        metadata=doc_meta,
    )
