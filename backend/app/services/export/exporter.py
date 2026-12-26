"""Export service generating JSON, CSV, XLSX, Markdown, and plain text files."""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font


SUPPORTED_EXPORT_FORMATS = {"json", "csv", "xlsx", "markdown", "md", "txt"}

_FORMAT_EXT = {
    "json": ".json",
    "csv": ".csv",
    "xlsx": ".xlsx",
    "markdown": ".md",
    "md": ".md",
    "txt": ".txt",
}

_FORMAT_MIME = {
    "json": "application/json",
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "markdown": "text/markdown; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}


def _safe_slug(value: str, fallback: str = "export") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "").strip("._-")
    return cleaned[:64] if cleaned else fallback


def _resolve_output_path(export_dir: Path, base_name: str, fmt: str) -> Path:
    export_dir.mkdir(parents=True, exist_ok=True)
    ext = _FORMAT_EXT[fmt]
    safe_base = _safe_slug(base_name)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    filename = f"{safe_base}_{timestamp}{ext}"
    resolved = (export_dir / filename).resolve()
    root_resolved = export_dir.resolve()
    if root_resolved not in resolved.parents:
        raise ValueError("Unsafe export path detected.")
    return resolved


class ExportService:
    """Writes query results and evidence citations to local export files."""

    def __init__(self, export_dir: Path) -> None:
        self.export_dir = Path(export_dir)
        self.export_dir.mkdir(parents=True, exist_ok=True)

    def normalize_format(self, fmt: str) -> str:
        norm = (fmt or "json").strip().lower()
        if norm == "md":
            return "markdown"
        if norm not in SUPPORTED_EXPORT_FORMATS:
            raise ValueError(
                f"Unsupported export format '{fmt}'. Supported: json, csv, xlsx, markdown, txt."
            )
        return norm

    def mime_type_for(self, fmt: str) -> str:
        return _FORMAT_MIME.get(self.normalize_format(fmt), "application/octet-stream")

    def export_query_result(
        self,
        *,
        export_id: str,
        query_id: str,
        prompt: str,
        answer: str,
        fmt: str,
        evidence: list[dict[str, Any]],
        structured_output: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate an export file and return file metadata."""
        norm_fmt = self.normalize_format(fmt)
        base_name = f"query_{query_id[:16]}_{export_id[:8]}"
        out_path = _resolve_output_path(self.export_dir, base_name, norm_fmt)

        payload = {
            "export_id": export_id,
            "query_id": query_id,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "prompt": prompt,
            "answer": answer,
            "metadata": metadata or {},
            "structured_output": structured_output,
            "evidence": evidence,
        }

        if norm_fmt == "json":
            self._write_json(out_path, payload)
        elif norm_fmt == "csv":
            self._write_csv(out_path, evidence, answer)
        elif norm_fmt == "xlsx":
            self._write_xlsx(out_path, payload)
        elif norm_fmt == "markdown":
            self._write_markdown(out_path, payload)
        elif norm_fmt == "txt":
            self._write_txt(out_path, payload)

        return {
            "export_id": export_id,
            "format": norm_fmt,
            "filename": out_path.name,
            "file_path": str(out_path),
            "mime_type": self.mime_type_for(norm_fmt),
            "file_size": out_path.stat().st_size,
        }

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def _write_csv(self, path: Path, evidence: list[dict[str, Any]], answer: str) -> None:
        fieldnames = [
            "citation_index",
            "document_id",
            "document_name",
            "page_number",
            "sheet_name",
            "block_id",
            "source_method",
            "confidence",
            "score",
            "text",
        ]
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            if not evidence:
                writer.writerow({
                    "citation_index": 0,
                    "text": answer or "No matching evidence found.",
                })
                return
            for idx, ev in enumerate(evidence, start=1):
                writer.writerow({
                    "citation_index": idx,
                    "document_id": ev.get("document_id", ""),
                    "document_name": ev.get("document_name", ""),
                    "page_number": ev.get("page_number", ""),
                    "sheet_name": ev.get("sheet_name", ""),
                    "block_id": ev.get("block_id", ""),
                    "source_method": ev.get("source_method", ""),
                    "confidence": ev.get("confidence", ""),
                    "score": ev.get("score", ""),
                    "text": ev.get("text", ev.get("snippet", "")),
                })

    def _write_xlsx(self, path: Path, payload: dict[str, Any]) -> None:
        wb = Workbook()
        # Summary sheet
        ws_sum = wb.active
        ws_sum.title = "Summary"
        ws_sum.append(["Field", "Value"])
        ws_sum["A1"].font = Font(bold=True)
        ws_sum["B1"].font = Font(bold=True)
        ws_sum.append(["Export ID", payload["export_id"]])
        ws_sum.append(["Query ID", payload["query_id"]])
        ws_sum.append(["Generated At (UTC)", payload["generated_at"]])
        ws_sum.append(["Prompt", payload["prompt"]])
        ws_sum.append(["Answer", payload["answer"]])
        meta = payload.get("metadata") or {}
        if meta.get("retrieval_mode"):
            ws_sum.append(["Retrieval Mode", meta["retrieval_mode"]])
        ws_sum.column_dimensions["A"].width = 24
        ws_sum.column_dimensions["B"].width = 90

        # Evidence sheet
        ws_ev = wb.create_sheet("Evidence")
        headers = [
            "#",
            "Document ID",
            "Document Name",
            "Page",
            "Sheet",
            "Block ID",
            "Source Method",
            "Confidence",
            "Score",
            "Supporting Text",
        ]
        ws_ev.append(headers)
        for col_idx in range(1, len(headers) + 1):
            ws_ev.cell(row=1, column=col_idx).font = Font(bold=True)

        for idx, ev in enumerate(payload.get("evidence") or [], start=1):
            ws_ev.append([
                idx,
                ev.get("document_id", ""),
                ev.get("document_name", ""),
                ev.get("page_number", ""),
                ev.get("sheet_name", ""),
                ev.get("block_id", ""),
                ev.get("source_method", ""),
                ev.get("confidence", ""),
                ev.get("score", ""),
                ev.get("text", ev.get("snippet", "")),
            ])

        wb.save(path)

    def _write_markdown(self, path: Path, payload: dict[str, Any]) -> None:
        lines = [
            "# Document Intelligence Export",
            "",
            f"- **Export ID:** `{payload['export_id']}`",
            f"- **Query ID:** `{payload['query_id']}`",
            f"- **Generated At:** {payload['generated_at']}",
            "",
            "## Prompt",
            "",
            payload["prompt"] or "_None_",
            "",
            "## Answer",
            "",
            payload["answer"] or "_No matching content found._",
            "",
            "## Evidence Citations",
            "",
        ]
        evidence = payload.get("evidence") or []
        if not evidence:
            lines.append("_No supporting evidence citations._")
        else:
            for idx, ev in enumerate(evidence, start=1):
                doc_name = ev.get("document_name") or ev.get("document_id") or "Unknown"
                loc = f"Page {ev['page_number']}" if ev.get("page_number") is not None else (
                    f"Sheet {ev['sheet_name']}" if ev.get("sheet_name") else "Document"
                )
                method = ev.get("source_method") or "unknown"
                conf = ev.get("confidence")
                conf_str = f" | Confidence: {conf}" if conf is not None else ""
                lines.append(f"### [{idx}] {doc_name} ({loc})")
                lines.append(f"- Source method: `{method}`{conf_str} | Block: `{ev.get('block_id', '')}`")
                snippet = str(ev.get("text", ev.get("snippet", ""))).strip()
                lines.append("")
                lines.append(f"> {snippet.replace(chr(10), chr(10) + '> ')}")
                lines.append("")

        path.write_text("\n".join(lines), encoding="utf-8")

    def _write_txt(self, path: Path, payload: dict[str, Any]) -> None:
        lines = [
            "DOCUMENT INTELLIGENCE EXPORT",
            "=" * 40,
            f"Export ID:    {payload['export_id']}",
            f"Query ID:     {payload['query_id']}",
            f"Generated At: {payload['generated_at']}",
            "",
            "PROMPT:",
            payload["prompt"] or "(none)",
            "",
            "ANSWER:",
            payload["answer"] or "(no matching content found)",
            "",
            "EVIDENCE CITATIONS:",
            "-" * 40,
        ]
        evidence = payload.get("evidence") or []
        if not evidence:
            lines.append("(no supporting evidence citations)")
        else:
            for idx, ev in enumerate(evidence, start=1):
                doc_name = ev.get("document_name") or ev.get("document_id") or "Unknown"
                loc = f"Page {ev['page_number']}" if ev.get("page_number") is not None else (
                    f"Sheet {ev['sheet_name']}" if ev.get("sheet_name") else "Document"
                )
                lines.append(
                    f"[{idx}] {doc_name} | {loc} | block={ev.get('block_id', '')} | method={ev.get('source_method', '')}"
                )
                lines.append(f"    {str(ev.get('text', ev.get('snippet', ''))).strip()}")
                lines.append("")

        path.write_text("\n".join(lines), encoding="utf-8")
