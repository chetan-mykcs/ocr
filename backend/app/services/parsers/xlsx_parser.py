"""Native XLSX / XLSM parser using openpyxl.

Preserves sheet names, cell coordinates (e.g. A1), raw formulas,
cached/evaluated values, and merged cell ranges.
"""

from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter

from .base import (
    ParsedBlock,
    ParsedCell,
    ParsedTable,
    ParsedUnit,
    ParsedWarning,
    ParseResult,
)


def _format_cell_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _json_safe_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def parse_xlsx(
    path: str | Path,
    document_id: str,
    source_file: str | None = None,
    max_rows_per_sheet: int = 5000,
    max_cols_per_sheet: int = 200,
) -> ParseResult:
    """Parse an XLSX or XLSM workbook preserving formulas, values, and coordinates."""
    file_path = Path(path)
    ext = file_path.suffix.lower().lstrip(".") or "xlsx"

    # Load formulas (data_only=False) and cached values (data_only=True) separately.
    wb_formulas = openpyxl.load_workbook(str(file_path), data_only=False, read_only=False)
    wb_values = openpyxl.load_workbook(str(file_path), data_only=True, read_only=False)

    result = ParseResult(
        document_id=document_id,
        source_file=source_file or file_path.name,
        format=ext,
        source_method="native_xlsx",
        metadata={
            "sheet_names": list(wb_formulas.sheetnames),
            "sheet_count": len(wb_formulas.sheetnames),
            "openpyxl_version": getattr(openpyxl, "__version__", None),
        },
    )

    try:
        for s_idx, sheet_name in enumerate(wb_formulas.sheetnames):
            ws_f = wb_formulas[sheet_name]
            ws_v = wb_values[sheet_name] if sheet_name in wb_values.sheetnames else ws_f

            unit_id = f"{document_id}_sheet_{s_idx + 1}"
            unit = ParsedUnit(
                unit_id=unit_id,
                unit_type="sheet",
                unit_index=s_idx,
                page_number=s_idx + 1,
                sheet_name=sheet_name,
                source_method="native_xlsx",
                engine_name="openpyxl",
                model_version=getattr(openpyxl, "__version__", None),
            )

            merged_ranges = [str(r) for r in ws_f.merged_cells.ranges]
            merged_lookup: dict[tuple[int, int], tuple[int, int, str]] = {}
            merged_children: set[tuple[int, int]] = set()
            for mrange in ws_f.merged_cells.ranges:
                row_span = mrange.max_row - mrange.min_row + 1
                col_span = mrange.max_col - mrange.min_col + 1
                merged_lookup[(mrange.min_row, mrange.min_col)] = (row_span, col_span, str(mrange))
                for r in range(mrange.min_row, mrange.max_row + 1):
                    for c in range(mrange.min_col, mrange.max_col + 1):
                        if (r, c) != (mrange.min_row, mrange.min_col):
                            merged_children.add((r, c))

            max_row = min(ws_f.max_row or 0, max_rows_per_sheet)
            max_col = min(ws_f.max_column or 0, max_cols_per_sheet)

            if (ws_f.max_row or 0) > max_rows_per_sheet or (ws_f.max_column or 0) > max_cols_per_sheet:
                unit.warnings.append(
                    ParsedWarning(
                        stage="xlsx_parser",
                        code="sheet_truncated",
                        message=(
                            f"Sheet '{sheet_name}' exceeded safety limits "
                            f"({ws_f.max_row}x{ws_f.max_column}); truncated to {max_row}x{max_col}."
                        ),
                        unit_id=unit_id,
                        page_number=s_idx + 1,
                        severity="warning",
                    )
                )

            cells: list[ParsedCell] = []
            block_order = 0

            for r in range(1, max_row + 1):
                row_parts: list[str] = []
                for c in range(1, max_col + 1):
                    raw_f = ws_f.cell(row=r, column=c).value
                    raw_v = ws_v.cell(row=r, column=c).value
                    is_formula = isinstance(raw_f, str) and raw_f.startswith("=")
                    formula = raw_f if is_formula else None
                    effective_val = raw_v if is_formula and raw_v is not None else raw_f
                    coord = f"{get_column_letter(c)}{r}"

                    is_merged_origin = (r, c) in merged_lookup
                    is_merged_child = (r, c) in merged_children
                    row_span, col_span, merge_ref = merged_lookup.get((r, c), (1, 1, ""))

                    if effective_val is None and not formula and not is_merged_origin:
                        continue

                    text = _format_cell_value(effective_val)
                    cell_meta: dict[str, Any] = {}
                    if merge_ref:
                        cell_meta["merged_range"] = merge_ref
                    if is_merged_child:
                        cell_meta["merged_child"] = True

                    cells.append(
                        ParsedCell(
                            row_index=r - 1,
                            col_index=c - 1,
                            text=text,
                            cell_coordinate=coord,
                            formula=formula,
                            value=_json_safe_value(effective_val),
                            row_span=row_span,
                            col_span=col_span,
                            is_header=(r == 1),
                            is_merged=(is_merged_origin or is_merged_child),
                            sheet_name=sheet_name,
                            metadata=cell_meta,
                        )
                    )
                    if text:
                        row_parts.append(f"{coord}: {text}")

                if row_parts:
                    block_order += 1
                    unit.blocks.append(
                        ParsedBlock(
                            block_id=f"{unit_id}_row_{r:04d}",
                            block_type="cell_range",
                            text=" | ".join(row_parts),
                            bbox=None,
                            source_method="native_xlsx",
                            confidence=None,
                            engine_name="openpyxl",
                            model_version=getattr(openpyxl, "__version__", None),
                            reading_order=block_order,
                            metadata={"sheet_name": sheet_name, "row_number": r},
                        )
                    )

            table_id = f"{unit_id}_table_001"
            if cells:
                table = ParsedTable(
                    table_id=table_id,
                    cells=cells,
                    row_count=max_row,
                    col_count=max_col,
                    title=sheet_name,
                    sheet_name=sheet_name,
                    source_method="native_xlsx",
                    metadata={"merged_ranges": merged_ranges},
                )
                unit.tables.append(table)

            unit.metadata = {
                "sheet_name": sheet_name,
                "row_count": max_row,
                "col_count": max_col,
                "merged_ranges": merged_ranges,
                "non_empty_cell_count": len(cells),
            }
            result.units.append(unit)
    finally:
        wb_formulas.close()
        wb_values.close()

    return result
