"""Native PPTX parser using python-pptx.

Extracts slide text shapes, tables with row/column indices, and speaker notes.
"""

from __future__ import annotations

from pathlib import Path

import pptx
from pptx import Presentation

from .base import (
    ParsedBlock,
    ParsedCell,
    ParsedTable,
    ParsedUnit,
    ParseResult,
)


def parse_pptx(
    path: str | Path,
    document_id: str,
    source_file: str | None = None,
) -> ParseResult:
    """Parse a PPTX presentation slide by slide."""
    file_path = Path(path)
    prs = Presentation(str(file_path))

    result = ParseResult(
        document_id=document_id,
        source_file=source_file or file_path.name,
        format="pptx",
        source_method="native_pptx",
        metadata={
            "slide_count": len(prs.slides),
            "python_pptx_version": getattr(pptx, "__version__", None),
        },
    )

    title_shape_id_set: set[int] = set()

    for s_idx, slide in enumerate(prs.slides):
        slide_number = s_idx + 1
        unit_id = f"{document_id}_slide_{slide_number}"
        unit = ParsedUnit(
            unit_id=unit_id,
            unit_type="slide",
            unit_index=s_idx,
            page_number=slide_number,
            width=float(prs.slide_width) if prs.slide_width else None,
            height=float(prs.slide_height) if prs.slide_height else None,
            source_method="native_pptx",
            engine_name="python-pptx",
            model_version=getattr(pptx, "__version__", None),
        )

        title_shape_id_set.clear()
        if slide.shapes.title is not None:
            title_shape_id_set.add(slide.shapes.title.shape_id)

        order = 0
        table_counter = 0

        for shape in slide.shapes:
            if shape.has_text_frame:
                text = shape.text_frame.text.strip()
                if text:
                    order += 1
                    is_title = shape.shape_id in title_shape_id_set
                    unit.blocks.append(
                        ParsedBlock(
                            block_id=f"{unit_id}_block_{order:04d}",
                            block_type="heading" if is_title else "paragraph",
                            text=text,
                            bbox=None,
                            source_method="native_pptx",
                            confidence=None,
                            engine_name="python-pptx",
                            model_version=getattr(pptx, "__version__", None),
                            reading_order=order,
                            metadata={"shape_name": shape.name},
                        )
                    )

            if shape.has_table:
                table_counter += 1
                table_id = f"{unit_id}_table_{table_counter:03d}"
                tbl = shape.table
                cells: list[ParsedCell] = []
                for r_idx, row in enumerate(tbl.rows):
                    for c_idx, cell in enumerate(row.cells):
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
                    row_count=len(tbl.rows),
                    col_count=len(tbl.columns),
                    source_method="native_pptx",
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
                            source_method="native_pptx",
                            confidence=None,
                            engine_name="python-pptx",
                            model_version=getattr(pptx, "__version__", None),
                            reading_order=order,
                            table_id=table_id,
                        )
                    )

        # Speaker notes
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes_text = slide.notes_slide.notes_text_frame.text.strip()
            if notes_text:
                order += 1
                unit.blocks.append(
                    ParsedBlock(
                        block_id=f"{unit_id}_note_{order:04d}",
                        block_type="note",
                        text=notes_text,
                        bbox=None,
                        source_method="native_pptx",
                        confidence=None,
                        engine_name="python-pptx",
                        model_version=getattr(pptx, "__version__", None),
                        reading_order=order,
                        metadata={"kind": "speaker_notes"},
                    )
                )

        result.units.append(unit)

    return result
