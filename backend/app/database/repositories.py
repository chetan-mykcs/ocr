"""Parameterized SQLite repositories for all core entities and FTS5 search."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from backend.app.database.db import DatabaseManager, get_db
from backend.app.schemas.document import DocumentModel, DocumentStatus, EvidenceRef, QueryPlan, QueryStatus


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


_TOKEN_OR_QUOTE_RE = re.compile(r'"([^"]+)"|([A-Za-z0-9\u0900-\u097F][A-Za-z0-9\u0900-\u097F_./-]*)')
_FTS_RESERVED = frozenset({"AND", "OR", "NOT", "NEAR"})


def safe_fts_query(raw_query: str, operator: str = "OR") -> str:
    """Convert arbitrary user text into a safe FTS5 MATCH query string.

    Prevents FTS5 syntax errors and SQL injection while preserving exact phrases,
    GSTINs, invoice numbers (e.g. INV-1025), and vehicle numbers (e.g. MH12AB1234).
    """
    if not raw_query:
        return ""
    joiner = " AND " if operator.upper() == "AND" else " OR "
    clauses: list[str] = []
    seen: set[str] = set()

    for match in _TOKEN_OR_QUOTE_RE.finditer(raw_query):
        quoted_phrase, token = match.group(1), match.group(2)
        if quoted_phrase:
            clean = re.sub(r'["\x00-\x1f]', " ", quoted_phrase).strip()
            if clean:
                clause = f'"{clean}"'
                if clause not in seen:
                    seen.add(clause)
                    clauses.append(clause)
        elif token:
            if token.upper() in _FTS_RESERVED:
                continue
            # Quote tokens with punctuation (like INV-1025, 2024/01/15) so FTS5 treats them as phrase.
            if any(ch in token for ch in "-./_"):
                clause = f'"{token}"'
            else:
                clause = f'"{token}"'
            if clause not in seen:
                seen.add(clause)
                clauses.append(clause)

    return joiner.join(clauses[:24])


def _row_to_document_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "workspace_id": row["workspace_id"],
        "original_filename": row["original_filename"],
        "stored_filename": row["stored_filename"],
        "format": row["format"],
        "mime_type": row["mime_type"],
        "size_bytes": row["size_bytes"],
        "sha256": row["sha256"],
        "status": row["status"],
        "status_stage": row["status_stage"],
        "error_message": row["error_message"],
        "page_count": row["page_count"],
        "content_kind": row["content_kind"],
        "recommended_parser": row["recommended_parser"],
        "encrypted": bool(row["encrypted"]),
        "warnings": _json_loads(row["warnings_json"], []),
        "metadata": _json_loads(row["metadata_json"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class WorkspaceRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def create(self, name: str, description: str | None = None, workspace_id: str | None = None) -> dict[str, Any]:
        ws_id = workspace_id or _new_id("ws")
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO workspaces(id, name, description, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ws_id, name.strip(), description, now, now),
            )
        return {
            "id": ws_id,
            "name": name.strip(),
            "description": description,
            "document_count": 0,
            "created_at": now,
            "updated_at": now,
        }

    def get(self, workspace_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT w.*, COUNT(d.id) AS document_count
                FROM workspaces w
                LEFT JOIN documents d ON d.workspace_id = w.id
                WHERE w.id = ?
                GROUP BY w.id
                """,
                (workspace_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "document_count": int(row["document_count"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_all(self) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT w.*, COUNT(d.id) AS document_count
                FROM workspaces w
                LEFT JOIN documents d ON d.workspace_id = w.id
                GROUP BY w.id
                ORDER BY w.created_at DESC
                """
            ).fetchall()
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "description": row["description"],
                "document_count": int(row["document_count"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def delete(self, workspace_id: str) -> bool:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM content_blocks_fts WHERE workspace_id = ?", (workspace_id,))
            cur = conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
            return cur.rowcount > 0


class DocumentRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def create(
        self,
        *,
        doc_id: str,
        workspace_id: str,
        original_filename: str,
        stored_filename: str,
        file_format: str,
        mime_type: str,
        size_bytes: int,
        sha256: str,
        status: DocumentStatus | str = DocumentStatus.UPLOADED,
        status_stage: str | None = "upload",
        page_count: int | None = None,
        content_kind: str | None = None,
        recommended_parser: str | None = None,
        encrypted: bool = False,
        warnings: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        status_val = status.value if isinstance(status, DocumentStatus) else status
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO documents(
                    id, workspace_id, original_filename, stored_filename, format, mime_type,
                    size_bytes, sha256, status, status_stage, page_count, content_kind,
                    recommended_parser, encrypted, warnings_json, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    workspace_id,
                    original_filename,
                    stored_filename,
                    file_format,
                    mime_type,
                    size_bytes,
                    sha256,
                    status_val,
                    status_stage,
                    page_count,
                    content_kind,
                    recommended_parser,
                    1 if encrypted else 0,
                    _json_dumps(warnings or []),
                    _json_dumps(metadata or {}),
                    now,
                    now,
                ),
            )
            conn.execute("UPDATE workspaces SET updated_at = ? WHERE id = ?", (now, workspace_id))
        doc = self.get(doc_id)
        assert doc is not None
        return doc

    def get(self, doc_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return _row_to_document_dict(row) if row else None

    def find_by_sha256(self, workspace_id: str, sha256: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM documents
                WHERE workspace_id = ? AND sha256 = ?
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (workspace_id, sha256),
            ).fetchone()
        return _row_to_document_dict(row) if row else None

    def list_by_workspace(
        self,
        workspace_id: str,
        status: DocumentStatus | str | None = None,
    ) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            if status is not None:
                status_val = status.value if isinstance(status, DocumentStatus) else status
                rows = conn.execute(
                    """
                    SELECT * FROM documents
                    WHERE workspace_id = ? AND status = ?
                    ORDER BY created_at DESC
                    """,
                    (workspace_id, status_val),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM documents
                    WHERE workspace_id = ?
                    ORDER BY created_at DESC
                    """,
                    (workspace_id,),
                ).fetchall()
        return [_row_to_document_dict(r) for r in rows]

    def update_status(
        self,
        doc_id: str,
        status: DocumentStatus | str,
        *,
        status_stage: str | None = None,
        error_message: str | None = None,
        warnings: list[dict[str, Any]] | None = None,
    ) -> bool:
        now = utc_now_iso()
        status_val = status.value if isinstance(status, DocumentStatus) else status
        fields = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status_val, now]
        if status_stage is not None:
            fields.append("status_stage = ?")
            params.append(status_stage)
        if error_message is not None or status_val != DocumentStatus.FAILED.value:
            fields.append("error_message = ?")
            params.append(error_message)
        if warnings is not None:
            fields.append("warnings_json = ?")
            params.append(_json_dumps(warnings))
        params.append(doc_id)
        with self.db.connection() as conn:
            cur = conn.execute(
                f"UPDATE documents SET {', '.join(fields)} WHERE id = ?",
                tuple(params),
            )
            return cur.rowcount > 0

    def update_metadata(
        self,
        doc_id: str,
        *,
        file_format: str | None = None,
        mime_type: str | None = None,
        page_count: int | None = None,
        content_kind: str | None = None,
        recommended_parser: str | None = None,
        encrypted: bool | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        now = utc_now_iso()
        fields = ["updated_at = ?"]
        params: list[Any] = [now]
        if file_format is not None:
            fields.append("format = ?")
            params.append(file_format)
        if mime_type is not None:
            fields.append("mime_type = ?")
            params.append(mime_type)
        if page_count is not None:
            fields.append("page_count = ?")
            params.append(page_count)
        if content_kind is not None:
            fields.append("content_kind = ?")
            params.append(content_kind)
        if recommended_parser is not None:
            fields.append("recommended_parser = ?")
            params.append(recommended_parser)
        if encrypted is not None:
            fields.append("encrypted = ?")
            params.append(1 if encrypted else 0)
        if metadata is not None:
            fields.append("metadata_json = ?")
            params.append(_json_dumps(metadata))
        params.append(doc_id)
        with self.db.connection() as conn:
            cur = conn.execute(
                f"UPDATE documents SET {', '.join(fields)} WHERE id = ?",
                tuple(params),
            )
            return cur.rowcount > 0

    def delete(self, doc_id: str) -> bool:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM content_blocks_fts WHERE document_id = ?", (doc_id,))
            cur = conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            return cur.rowcount > 0


class DocumentContentRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def clear_document_content(self, doc_id: str) -> None:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM content_blocks_fts WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM content_blocks WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM document_tables WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM document_pages WHERE document_id = ?", (doc_id,))

    def save_document_model(self, doc_id: str, workspace_id: str, model: DocumentModel) -> dict[str, int]:
        """Persist a Unified DocumentModel (pages, blocks, tables, cells) atomically."""
        pages_saved = 0
        blocks_saved = 0
        tables_saved = 0
        cells_saved = 0

        with self.db.connection() as conn:
            # Clear prior extraction cleanly for idempotent reprocessing.
            conn.execute("DELETE FROM content_blocks_fts WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM content_blocks WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM document_tables WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM document_pages WHERE document_id = ?", (doc_id,))

            for unit in model.units:
                unit_id = unit.unit_id or _new_id("unit")
                conn.execute(
                    """
                    INSERT INTO document_pages(
                        id, document_id, unit_type, page_number, label, width, height,
                        content_kind, warnings_json, metadata_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        unit_id,
                        doc_id,
                        unit.unit_type,
                        unit.page_number,
                        unit.label,
                        unit.width,
                        unit.height,
                        unit.content_kind,
                        _json_dumps([w.model_dump() for w in unit.warnings]),
                        _json_dumps(unit.metadata),
                    ),
                )
                pages_saved += 1

                for order, block in enumerate(unit.blocks):
                    block_id = block.block_id or _new_id("blk")
                    conn.execute(
                        """
                        INSERT INTO content_blocks(
                            id, document_id, workspace_id, unit_id, page_number, block_order,
                            block_type, text, bbox_json, source_method, confidence, language,
                            engine, model_version, metadata_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            block_id,
                            doc_id,
                            workspace_id,
                            unit_id,
                            unit.page_number,
                            order,
                            block.block_type,
                            block.text,
                            _json_dumps(block.bbox) if block.bbox is not None else None,
                            block.source_method,
                            block.confidence,
                            block.language,
                            block.engine,
                            block.model_version,
                            _json_dumps(block.metadata),
                        ),
                    )
                    blocks_saved += 1

                for table in unit.tables:
                    table_id = table.table_id or _new_id("tbl")
                    conn.execute(
                        """
                        INSERT INTO document_tables(
                            id, document_id, unit_id, page_number, sheet_name, row_count,
                            col_count, bbox_json, source_method, caption, metadata_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            table_id,
                            doc_id,
                            unit_id,
                            unit.page_number,
                            table.sheet_name,
                            table.row_count,
                            table.col_count,
                            _json_dumps(table.bbox) if table.bbox is not None else None,
                            table.source_method,
                            table.caption,
                            _json_dumps(table.metadata),
                        ),
                    )
                    tables_saved += 1

                    for cell in table.cells:
                        cell_id = cell.cell_id or _new_id("cell")
                        conn.execute(
                            """
                            INSERT INTO table_cells(
                                id, table_id, row_index, col_index, row_span, col_span,
                                value, formula, sheet_name, cell_coordinate, bbox_json, confidence
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                cell_id,
                                table_id,
                                cell.row_index,
                                cell.col_index,
                                cell.row_span,
                                cell.col_span,
                                cell.value,
                                cell.formula,
                                cell.sheet_name,
                                cell.cell_coordinate,
                                _json_dumps(cell.bbox) if cell.bbox is not None else None,
                                cell.confidence,
                            ),
                        )
                        cells_saved += 1

        return {
            "pages": pages_saved,
            "blocks": blocks_saved,
            "tables": tables_saved,
            "cells": cells_saved,
        }

    def get_pages(self, doc_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM document_pages
                WHERE document_id = ?
                ORDER BY COALESCE(page_number, 0) ASC, rowid ASC
                """,
                (doc_id,),
            ).fetchall()
        return [
            {
                "unit_id": r["id"],
                "document_id": r["document_id"],
                "unit_type": r["unit_type"],
                "page_number": r["page_number"],
                "label": r["label"],
                "width": r["width"],
                "height": r["height"],
                "content_kind": r["content_kind"],
                "warnings": _json_loads(r["warnings_json"], []),
                "metadata": _json_loads(r["metadata_json"], {}),
            }
            for r in rows
        ]

    def get_blocks(self, doc_id: str, page_number: int | None = None) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            if page_number is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM content_blocks
                    WHERE document_id = ? AND page_number = ?
                    ORDER BY block_order ASC
                    """,
                    (doc_id, page_number),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM content_blocks
                    WHERE document_id = ?
                    ORDER BY COALESCE(page_number, 0) ASC, block_order ASC
                    """,
                    (doc_id,),
                ).fetchall()
        return [
            {
                "block_id": r["id"],
                "document_id": r["document_id"],
                "workspace_id": r["workspace_id"],
                "unit_id": r["unit_id"],
                "page_number": r["page_number"],
                "block_order": r["block_order"],
                "block_type": r["block_type"],
                "text": r["text"],
                "bbox": _json_loads(r["bbox_json"], None),
                "source_method": r["source_method"],
                "confidence": r["confidence"],
                "language": r["language"],
                "engine": r["engine"],
                "model_version": r["model_version"],
                "metadata": _json_loads(r["metadata_json"], {}),
            }
            for r in rows
        ]

    def get_tables(self, doc_id: str, page_number: int | None = None) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            if page_number is not None:
                table_rows = conn.execute(
                    """
                    SELECT * FROM document_tables
                    WHERE document_id = ? AND page_number = ?
                    ORDER BY rowid ASC
                    """,
                    (doc_id, page_number),
                ).fetchall()
            else:
                table_rows = conn.execute(
                    """
                    SELECT * FROM document_tables
                    WHERE document_id = ?
                    ORDER BY COALESCE(page_number, 0) ASC, rowid ASC
                    """,
                    (doc_id,),
                ).fetchall()

            tables: list[dict[str, Any]] = []
            for tr in table_rows:
                cell_rows = conn.execute(
                    """
                    SELECT * FROM table_cells
                    WHERE table_id = ?
                    ORDER BY row_index ASC, col_index ASC
                    """,
                    (tr["id"],),
                ).fetchall()
                tables.append(
                    {
                        "table_id": tr["id"],
                        "document_id": tr["document_id"],
                        "unit_id": tr["unit_id"],
                        "page_number": tr["page_number"],
                        "sheet_name": tr["sheet_name"],
                        "row_count": tr["row_count"],
                        "col_count": tr["col_count"],
                        "bbox": _json_loads(tr["bbox_json"], None),
                        "source_method": tr["source_method"],
                        "caption": tr["caption"],
                        "metadata": _json_loads(tr["metadata_json"], {}),
                        "cells": [
                            {
                                "cell_id": cr["id"],
                                "row_index": cr["row_index"],
                                "col_index": cr["col_index"],
                                "row_span": cr["row_span"],
                                "col_span": cr["col_span"],
                                "value": cr["value"],
                                "formula": cr["formula"],
                                "sheet_name": cr["sheet_name"],
                                "cell_coordinate": cr["cell_coordinate"],
                                "bbox": _json_loads(cr["bbox_json"], None),
                                "confidence": cr["confidence"],
                            }
                            for cr in cell_rows
                        ],
                    }
                )
        return tables

    def search_fts(
        self,
        workspace_id: str,
        query_text: str,
        *,
        document_ids: list[str] | None = None,
        limit: int = 20,
        operator: str = "OR",
    ) -> list[dict[str, Any]]:
        """Scoped parameterized FTS5 keyword/phrase search returning blocks with BM25 scores."""
        fts_query = safe_fts_query(query_text, operator=operator)
        if not fts_query:
            return []

        params: list[Any] = [fts_query, workspace_id]
        doc_filter_sql = ""
        if document_ids is not None:
            if len(document_ids) == 0:
                return []
            placeholders = ", ".join("?" for _ in document_ids)
            doc_filter_sql = f" AND f.document_id IN ({placeholders})"
            params.extend(document_ids)

        params.append(max(1, min(int(limit), 200)))

        sql = f"""
            SELECT
                b.id AS block_id,
                b.document_id,
                b.workspace_id,
                b.unit_id,
                b.page_number,
                b.block_type,
                b.text,
                b.bbox_json,
                b.source_method,
                b.confidence,
                d.original_filename AS source_file,
                snippet(content_blocks_fts, 0, '', '', ' ... ', 24) AS snippet,
                bm25(content_blocks_fts) AS rank
            FROM content_blocks_fts f
            JOIN content_blocks b ON b.id = f.block_id
            JOIN documents d ON d.id = b.document_id
            WHERE content_blocks_fts MATCH ?
              AND f.workspace_id = ?
              {doc_filter_sql}
            ORDER BY rank ASC
            LIMIT ?
        """

        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            # SQLite bm25() returns negative scores where lower is better.
            raw_rank = float(r["rank"]) if r["rank"] is not None else 0.0
            results.append(
                {
                    "block_id": r["block_id"],
                    "document_id": r["document_id"],
                    "workspace_id": r["workspace_id"],
                    "unit_id": r["unit_id"],
                    "page_number": r["page_number"],
                    "block_type": r["block_type"],
                    "source_file": r["source_file"],
                    "text": r["text"],
                    "snippet": r["snippet"] or r["text"][:240],
                    "bbox": _json_loads(r["bbox_json"], None),
                    "source_method": r["source_method"],
                    "confidence": r["confidence"],
                    "score": round(-raw_rank, 6),
                }
            )
        return results


class JobRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def create(
        self,
        *,
        document_id: str,
        workspace_id: str,
        job_type: str = "ingest",
        metadata: dict[str, Any] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        jid = job_id or _new_id("job")
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO processing_jobs(
                    id, document_id, workspace_id, job_type, status, stage, progress,
                    attempts, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'queued', 'queued', 0.0, 0, ?, ?, ?)
                """,
                (jid, document_id, workspace_id, job_type, _json_dumps(metadata or {}), now, now),
            )
        job = self.get(jid)
        assert job is not None
        return job

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM processing_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "document_id": row["document_id"],
            "workspace_id": row["workspace_id"],
            "job_type": row["job_type"],
            "status": row["status"],
            "stage": row["stage"],
            "progress": float(row["progress"]),
            "error_message": row["error_message"],
            "attempts": int(row["attempts"]),
            "metadata": _json_loads(row["metadata_json"], {}),
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "completed_at": row["completed_at"],
            "updated_at": row["updated_at"],
        }

    def list_by_document(self, document_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM processing_jobs WHERE document_id = ? ORDER BY created_at DESC",
                (document_id,),
            ).fetchall()
        jobs = [self.get(r["id"]) for r in rows]
        return [j for j in jobs if j is not None]

    def update_status(
        self,
        job_id: str,
        status: str,
        *,
        stage: str | None = None,
        progress: float | None = None,
        error_message: str | None = None,
        increment_attempts: bool = False,
    ) -> bool:
        now = utc_now_iso()
        fields = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status, now]
        if stage is not None:
            fields.append("stage = ?")
            params.append(stage)
        if progress is not None:
            fields.append("progress = ?")
            params.append(max(0.0, min(1.0, float(progress))))
        if error_message is not None:
            fields.append("error_message = ?")
            params.append(error_message)
        if increment_attempts:
            fields.append("attempts = attempts + 1")
            fields.append("started_at = COALESCE(started_at, ?)")
            params.append(now)
        if status in ("completed", "completed_with_warnings", "failed"):
            fields.append("completed_at = ?")
            params.append(now)
        params.append(job_id)
        with self.db.connection() as conn:
            cur = conn.execute(
                f"UPDATE processing_jobs SET {', '.join(fields)} WHERE id = ?",
                tuple(params),
            )
            return cur.rowcount > 0


class QueryRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def create(
        self,
        *,
        workspace_id: str,
        prompt: str,
        document_ids: list[str] | None = None,
        output_format: str = "answer",
        plan: QueryPlan | dict[str, Any] | None = None,
        query_id: str | None = None,
    ) -> dict[str, Any]:
        qid = query_id or _new_id("qry")
        now = utc_now_iso()
        plan_obj = plan.model_dump() if isinstance(plan, QueryPlan) else plan
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO queries(
                    id, workspace_id, prompt, document_ids_json, output_format, status,
                    plan_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)
                """,
                (
                    qid,
                    workspace_id,
                    prompt,
                    _json_dumps(document_ids) if document_ids is not None else None,
                    output_format,
                    _json_dumps(plan_obj) if plan_obj is not None else None,
                    now,
                    now,
                ),
            )
        q = self.get(qid)
        assert q is not None
        return q

    def get(self, query_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM queries WHERE id = ?", (query_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "workspace_id": row["workspace_id"],
            "prompt": row["prompt"],
            "document_ids": _json_loads(row["document_ids_json"], None),
            "output_format": row["output_format"],
            "status": row["status"],
            "plan": _json_loads(row["plan_json"], None),
            "error_message": row["error_message"],
            "created_at": row["created_at"],
            "completed_at": row["completed_at"],
            "updated_at": row["updated_at"],
        }

    def list_by_workspace(self, workspace_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM queries WHERE workspace_id = ? ORDER BY created_at DESC LIMIT ?",
                (workspace_id, max(1, min(int(limit), 200))),
            ).fetchall()
        items = [self.get(r["id"]) for r in rows]
        return [i for i in items if i is not None]

    def update_status(
        self,
        query_id: str,
        status: QueryStatus | str,
        *,
        plan: QueryPlan | dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> bool:
        now = utc_now_iso()
        status_val = status.value if isinstance(status, QueryStatus) else status
        fields = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status_val, now]
        if plan is not None:
            plan_obj = plan.model_dump() if isinstance(plan, QueryPlan) else plan
            fields.append("plan_json = ?")
            params.append(_json_dumps(plan_obj))
        if error_message is not None:
            fields.append("error_message = ?")
            params.append(error_message)
        if status_val in ("completed", "completed_with_warnings", "failed"):
            fields.append("completed_at = ?")
            params.append(now)
        params.append(query_id)
        with self.db.connection() as conn:
            cur = conn.execute(
                f"UPDATE queries SET {', '.join(fields)} WHERE id = ?",
                tuple(params),
            )
            return cur.rowcount > 0

    def save_result(
        self,
        query_id: str,
        *,
        answer: str,
        structured_data: Any = None,
        documents_searched: list[str] | None = None,
        documents_pending: list[str] | None = None,
        mode: str = "keyword_offline",
        warnings: list[str] | None = None,
    ) -> dict[str, Any]:
        rid = _new_id("res")
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute("DELETE FROM query_results WHERE query_id = ?", (query_id,))
            conn.execute(
                """
                INSERT INTO query_results(
                    id, query_id, answer, structured_data_json, documents_searched_json,
                    documents_pending_json, mode, warnings_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    query_id,
                    answer,
                    _json_dumps(structured_data) if structured_data is not None else None,
                    _json_dumps(documents_searched or []),
                    _json_dumps(documents_pending or []),
                    mode,
                    _json_dumps(warnings or []),
                    now,
                ),
            )
        res = self.get_result(query_id)
        assert res is not None
        return res

    def get_result(self, query_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM query_results WHERE query_id = ?", (query_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "query_id": row["query_id"],
            "answer": row["answer"],
            "structured_data": _json_loads(row["structured_data_json"], None),
            "documents_searched": _json_loads(row["documents_searched_json"], []),
            "documents_pending": _json_loads(row["documents_pending_json"], []),
            "mode": row["mode"],
            "warnings": _json_loads(row["warnings_json"], []),
            "created_at": row["created_at"],
        }

    def save_evidence(self, query_id: str, items: list[EvidenceRef | dict[str, Any]]) -> list[dict[str, Any]]:
        saved: list[dict[str, Any]] = []
        with self.db.connection() as conn:
            conn.execute("DELETE FROM evidence WHERE query_id = ?", (query_id,))
            for item in items:
                data = item.model_dump() if isinstance(item, EvidenceRef) else dict(item)
                ev_id = data.get("evidence_id") or _new_id("ev")
                conn.execute(
                    """
                    INSERT INTO evidence(
                        id, query_id, document_id, source_file, unit_id, page_number, block_id,
                        table_id, cell_coordinate, sheet_name, bbox_json, text, source_method,
                        confidence, score, validation_status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev_id,
                        query_id,
                        data["document_id"],
                        data["source_file"],
                        data.get("unit_id"),
                        data.get("page_number"),
                        data.get("block_id"),
                        data.get("table_id"),
                        data.get("cell_coordinate"),
                        data.get("sheet_name"),
                        _json_dumps(data["bbox"]) if data.get("bbox") is not None else None,
                        data["text"],
                        data.get("source_method"),
                        data.get("confidence"),
                        data.get("score"),
                        data.get("validation_status", "source_matched"),
                    ),
                )
                data["evidence_id"] = ev_id
                saved.append(data)
        return saved

    def get_evidence(self, query_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM evidence WHERE query_id = ? ORDER BY COALESCE(score, 0) DESC, rowid ASC",
                (query_id,),
            ).fetchall()
        return [
            {
                "evidence_id": r["id"],
                "query_id": r["query_id"],
                "document_id": r["document_id"],
                "source_file": r["source_file"],
                "unit_id": r["unit_id"],
                "page_number": r["page_number"],
                "block_id": r["block_id"],
                "table_id": r["table_id"],
                "cell_coordinate": r["cell_coordinate"],
                "sheet_name": r["sheet_name"],
                "bbox": _json_loads(r["bbox_json"], None),
                "text": r["text"],
                "source_method": r["source_method"],
                "confidence": r["confidence"],
                "score": r["score"],
                "validation_status": r["validation_status"],
            }
            for r in rows
        ]


class ExportRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def create(
        self,
        *,
        workspace_id: str,
        export_format: str,
        filename: str,
        query_id: str | None = None,
        status: str = "completed",
        size_bytes: int | None = None,
        export_id: str | None = None,
    ) -> dict[str, Any]:
        eid = export_id or _new_id("exp")
        now = utc_now_iso()
        completed_at = now if status in ("completed", "failed") else None
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO exports(
                    id, workspace_id, query_id, format, filename, status, size_bytes, created_at, completed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eid, workspace_id, query_id, export_format, filename, status, size_bytes, now, completed_at),
            )
        exp = self.get(eid)
        assert exp is not None
        return exp

    def get(self, export_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "workspace_id": row["workspace_id"],
            "query_id": row["query_id"],
            "format": row["format"],
            "filename": row["filename"],
            "status": row["status"],
            "size_bytes": row["size_bytes"],
            "error_message": row["error_message"],
            "created_at": row["created_at"],
            "completed_at": row["completed_at"],
        }

    def update_status(
        self,
        export_id: str,
        status: str,
        *,
        size_bytes: int | None = None,
        error_message: str | None = None,
    ) -> bool:
        now = utc_now_iso()
        fields = ["status = ?"]
        params: list[Any] = [status]
        if size_bytes is not None:
            fields.append("size_bytes = ?")
            params.append(size_bytes)
        if error_message is not None:
            fields.append("error_message = ?")
            params.append(error_message)
        if status in ("completed", "failed"):
            fields.append("completed_at = ?")
            params.append(now)
        params.append(export_id)
        with self.db.connection() as conn:
            cur = conn.execute(
                f"UPDATE exports SET {', '.join(fields)} WHERE id = ?",
                tuple(params),
            )
            return cur.rowcount > 0

    def list_by_workspace(self, workspace_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM exports WHERE workspace_id = ? ORDER BY created_at DESC",
                (workspace_id,),
            ).fetchall()
        items = [self.get(r["id"]) for r in rows]
        return [i for i in items if i is not None]


class ModelRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def upsert_model(
        self,
        *,
        model_id: str,
        name: str,
        model_type: str,
        version: str | None = None,
        engine: str | None = None,
        local_path: str | None = None,
        sha256: str | None = None,
        status: str = "unavailable",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO model_registry(
                    id, name, model_type, version, engine, local_path, sha256, status, metadata_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    model_type = excluded.model_type,
                    version = excluded.version,
                    engine = excluded.engine,
                    local_path = excluded.local_path,
                    sha256 = excluded.sha256,
                    status = excluded.status,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    model_id,
                    name,
                    model_type,
                    version,
                    engine,
                    local_path,
                    sha256,
                    status,
                    _json_dumps(metadata or {}),
                    now,
                ),
            )

    def list_models(self) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM model_registry ORDER BY model_type, name").fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "model_type": r["model_type"],
                "version": r["version"],
                "engine": r["engine"],
                "local_path": r["local_path"],
                "sha256": r["sha256"],
                "status": r["status"],
                "metadata": _json_loads(r["metadata_json"], {}),
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def record_run(
        self,
        *,
        task_type: str,
        model_id: str | None = None,
        document_id: str | None = None,
        query_id: str | None = None,
        latency_ms: float | None = None,
        status: str = "completed",
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        run_id = _new_id("run")
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO model_runs(
                    id, model_id, task_type, document_id, query_id, latency_ms,
                    status, error_message, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    model_id,
                    task_type,
                    document_id,
                    query_id,
                    latency_ms,
                    status,
                    error_message,
                    _json_dumps(metadata or {}),
                    now,
                ),
            )
        return run_id


class CorrectionRepository:
    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()

    def create(
        self,
        *,
        document_id: str,
        corrected_value: str,
        query_id: str | None = None,
        field_name: str | None = None,
        block_id: str | None = None,
        original_value: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        cid = _new_id("cor")
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO corrections(
                    id, document_id, query_id, field_name, block_id,
                    original_value, corrected_value, note, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, document_id, query_id, field_name, block_id, original_value, corrected_value, note, now),
            )
        return {
            "id": cid,
            "document_id": document_id,
            "query_id": query_id,
            "field_name": field_name,
            "block_id": block_id,
            "original_value": original_value,
            "corrected_value": corrected_value,
            "note": note,
            "created_at": now,
        }

    def list_by_document(self, document_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM corrections WHERE document_id = ? ORDER BY created_at DESC",
                (document_id,),
            ).fetchall()
        return [dict(r) for r in rows]
