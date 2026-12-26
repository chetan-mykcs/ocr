"""Bounded single-worker background job queue for document ingestion.

Follows PROJECT.md resource policy:
- 1 OCR/ingestion worker thread (sequential processing)
- Bounded queue for backpressure
- Explicit status transitions with stage-specific error reporting
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

# Ensure backend/ is importable so services using `app.services.*` resolve cleanly.
_BACKEND_DIR = Path(__file__).resolve().parents[3]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from backend.app.core.config import Settings, get_settings
from backend.app.database import (
    DatabaseManager,
    DocumentContentRepository,
    DocumentRepository,
    JobRepository,
    get_db,
)
from backend.app.schemas.document import (
    ContentBlock,
    DocumentModel,
    DocumentStatus,
    DocumentTable,
    DocumentUnit,
    ExtractionWarning,
    TableCell,
)
from backend.app.services.document_detection import inspect_file
from backend.app.services.file_manager import FileManager
from backend.app.services.extraction_router import ExtractionRouter, UnsupportedFormatError
from backend.app.services.normalization import DocumentNormalizer
from backend.app.services.ocr import OCRManager

logger = logging.getLogger(__name__)


def _convert_parse_result_to_model(
    parse_result: Any,
    *,
    doc_id: str,
    workspace_id: str,
    mime_type: str | None = None,
    sha256: str | None = None,
) -> DocumentModel:
    """Convert parsers-ocr ParseResult dataclass into core-backend Pydantic DocumentModel."""
    units: list[DocumentUnit] = []
    for pu in parse_result.units:
        blocks: list[ContentBlock] = []
        for idx, pb in enumerate(pu.blocks):
            blocks.append(
                ContentBlock(
                    block_id=pb.block_id or f"{doc_id}_{pu.unit_index}_b{idx}",
                    block_type=pb.block_type or "paragraph",
                    text=pb.text or "",
                    bbox=list(pb.bbox) if pb.bbox is not None else None,
                    source_method=pb.source_method or pu.source_method or "native",
                    confidence=pb.confidence,
                    language=pb.language,
                    engine=pb.engine_name or pu.engine_name,
                    model_version=pb.model_version or pu.model_version,
                    metadata=dict(pb.metadata or {}),
                )
            )

        tables: list[DocumentTable] = []
        for t_idx, pt in enumerate(pu.tables):
            t_id = pt.table_id or f"{doc_id}_{pu.unit_index}_t{t_idx}"
            cells: list[TableCell] = []
            for c_idx, pc in enumerate(pt.cells):
                cells.append(
                    TableCell(
                        cell_id=f"{t_id}_c{c_idx}",
                        row_index=pc.row_index,
                        col_index=pc.col_index,
                        row_span=pc.row_span or 1,
                        col_span=pc.col_span or 1,
                        value=str(pc.value if pc.value is not None else (pc.text or "")),
                        formula=pc.formula,
                        sheet_name=pc.sheet_name or pt.sheet_name,
                        cell_coordinate=pc.cell_coordinate,
                        bbox=None,
                        confidence=None,
                    )
                )
            tables.append(
                DocumentTable(
                    table_id=t_id,
                    sheet_name=pt.sheet_name or pu.sheet_name,
                    row_count=pt.row_count,
                    col_count=pt.col_count,
                    cells=cells,
                    bbox=list(pt.bbox) if pt.bbox is not None else None,
                    source_method=pt.source_method or pu.source_method or "native",
                    caption=pt.title,
                    metadata=dict(pt.metadata or {}),
                )
            )

        unit_warnings = [
            ExtractionWarning(
                code=getattr(w, "code", "extraction_warning"),
                message=getattr(w, "message", str(w)),
                stage=getattr(w, "stage", "extraction"),
                page_number=getattr(w, "page_number", pu.page_number),
                severity=getattr(w, "severity", "warning")
                if getattr(w, "severity", "warning") in ("info", "warning", "error")
                else "warning",
            )
            for w in (pu.warnings or [])
        ]

        unit_type = pu.unit_type if pu.unit_type in ("page", "slide", "sheet", "document") else "page"
        units.append(
            DocumentUnit(
                unit_id=pu.unit_id or f"{doc_id}_u{pu.unit_index}",
                unit_type=unit_type,
                page_number=pu.page_number,
                label=pu.sheet_name or (f"Page {pu.page_number}" if pu.page_number else None),
                width=float(pu.width) if pu.width is not None else None,
                height=float(pu.height) if pu.height is not None else None,
                content_kind=pu.source_method,
                blocks=blocks,
                tables=tables,
                warnings=unit_warnings,
                metadata=dict(pu.metadata or {}),
            )
        )

    doc_warnings = [
        ExtractionWarning(
            code=getattr(w, "code", "extraction_warning"),
            message=getattr(w, "message", str(w)),
            stage=getattr(w, "stage", "extraction"),
            page_number=getattr(w, "page_number", None),
            severity=getattr(w, "severity", "warning")
            if getattr(w, "severity", "warning") in ("info", "warning", "error")
            else "warning",
        )
        for w in (parse_result.warnings or [])
    ]

    return DocumentModel(
        document_id=doc_id,
        workspace_id=workspace_id,
        source_file=parse_result.source_file,
        format=parse_result.format,
        mime_type=mime_type,
        sha256=sha256,
        units=units,
        warnings=doc_warnings,
        metadata=dict(parse_result.metadata or {}),
    )


class IngestionJobQueue:
    """Single-worker bounded background queue executing document ingestion sequentially."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        settings: Settings | None = None,
        max_queue_size: int = 64,
        ocr_manager: OCRManager | None = None,
    ) -> None:
        self.db = db or get_db()
        self.settings = settings or get_settings()
        self.max_queue_size = max_queue_size
        self._queue: queue.Queue[dict[str, str] | None] = queue.Queue(maxsize=max_queue_size)
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

        self.ocr_manager = ocr_manager or OCRManager()
        self.router = ExtractionRouter(ocr_manager=self.ocr_manager)
        self.normalizer = DocumentNormalizer()

        self.doc_repo = DocumentRepository(self.db)
        self.content_repo = DocumentContentRepository(self.db)
        self.job_repo = JobRepository(self.db)
        self.file_manager = FileManager(db=self.db, settings=self.settings)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._worker_loop,
                name="doc-ingestion-worker",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def pending_count(self) -> int:
        return self._queue.qsize()

    def submit_document(self, doc_id: str, workspace_id: str, job_type: str = "ingest") -> dict[str, Any]:
        """Enqueue a document for background ingestion; creates a processing_jobs row."""
        job = self.job_repo.create(
            document_id=doc_id,
            workspace_id=workspace_id,
            job_type=job_type,
        )
        self.doc_repo.update_status(doc_id, DocumentStatus.QUEUED, status_stage="queued")
        try:
            self._queue.put_nowait(
                {"job_id": job["id"], "doc_id": doc_id, "workspace_id": workspace_id}
            )
        except queue.Full:
            msg = f"Ingestion queue is full (max {self.max_queue_size}). Retry after current jobs finish."
            self.job_repo.update_status(job["id"], "failed", stage="queued", error_message=msg)
            self.doc_repo.update_status(doc_id, DocumentStatus.FAILED, status_stage="queued", error_message=msg)
            raise RuntimeError(msg)
        return job

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                self._queue.task_done()
                break
            try:
                self._process_item(item["job_id"], item["doc_id"], item["workspace_id"])
            except Exception as exc:  # pragma: no cover - defensive guard
                logger.exception("Unhandled worker error for doc %s: %s", item.get("doc_id"), exc)
            finally:
                self._queue.task_done()

    def _process_item(self, job_id: str, doc_id: str, workspace_id: str) -> None:
        stage = "validating"
        started_perf = time.perf_counter()
        try:
            doc = self.doc_repo.get(doc_id)
            if doc is None:
                self.job_repo.update_status(
                    job_id, "failed", stage="validating", error_message="Document record not found."
                )
                return

            # Stage 1: Validating & inspecting file type
            self.job_repo.update_status(
                job_id, "validating", stage="validating", progress=0.1, increment_attempts=True
            )
            self.doc_repo.update_status(doc_id, DocumentStatus.VALIDATING, status_stage="validating")

            original_path = self.file_manager.get_original_path(doc_id)
            detected = inspect_file(original_path, filename=doc["original_filename"])

            self.doc_repo.update_metadata(
                doc_id,
                file_format=detected.format,
                mime_type=detected.mime_type,
                page_count=detected.page_count or detected.sheet_count or detected.slide_count,
                content_kind=detected.content_kind.value
                if hasattr(detected.content_kind, "value")
                else str(detected.content_kind),
                recommended_parser=detected.recommended_parser,
                encrypted=bool(detected.encrypted),
            )

            if not detected.valid:
                raise ValueError(detected.error or f"Unsupported or invalid file format: {detected.format}")
            if detected.encrypted:
                raise ValueError("Document is password-protected/encrypted and cannot be extracted offline.")

            # Stage 2: Extracting (and OCR if router invokes it)
            stage = "extracting"
            self.job_repo.update_status(job_id, "extracting", stage="extracting", progress=0.25)
            self.doc_repo.update_status(doc_id, DocumentStatus.EXTRACTING, status_stage="extracting")

            def _on_stage(new_stage: str) -> None:
                nonlocal stage
                if "ocr" in new_stage.lower():
                    stage = "ocr_processing"
                    self.doc_repo.update_status(
                        doc_id, DocumentStatus.OCR_PROCESSING, status_stage="ocr_processing"
                    )
                    self.job_repo.update_status(
                        job_id, "ocr_processing", stage="ocr_processing", progress=0.5
                    )

            parse_result = self.router.extract(
                original_path,
                document_id=doc_id,
                file_format=detected.format,
                source_file=doc["original_filename"],
                on_stage=_on_stage,
            )

            # Stage 3: Normalizing
            stage = "normalizing"
            self.job_repo.update_status(job_id, "normalizing", stage="normalizing", progress=0.75)
            self.doc_repo.update_status(doc_id, DocumentStatus.NORMALIZING, status_stage="normalizing")
            normalized = self.normalizer.normalize(parse_result)

            # Stage 4: Indexing into SQLite + FTS5
            stage = "indexing"
            self.job_repo.update_status(job_id, "indexing", stage="indexing", progress=0.9)
            self.doc_repo.update_status(doc_id, DocumentStatus.INDEXING, status_stage="indexing")

            model = _convert_parse_result_to_model(
                normalized,
                doc_id=doc_id,
                workspace_id=workspace_id,
                mime_type=detected.mime_type,
                sha256=doc.get("sha256"),
            )
            self.content_repo.save_document_model(doc_id, workspace_id, model)

            all_warnings = [w.model_dump() for w in model.warnings]
            for u in model.units:
                all_warnings.extend(w.model_dump() for w in u.warnings)

            final_status = (
                DocumentStatus.COMPLETED_WITH_WARNINGS
                if all_warnings or getattr(normalized, "has_errors", False)
                else DocumentStatus.COMPLETED
            )
            elapsed_ms = round((time.perf_counter() - started_perf) * 1000.0, 1)
            meta = dict(doc.get("metadata") or {})
            meta["processing_time_ms"] = elapsed_ms
            self.doc_repo.update_metadata(doc_id, metadata=meta)

            self.doc_repo.update_status(
                doc_id,
                final_status,
                status_stage="completed",
                error_message=None,
                warnings=all_warnings,
            )
            self.job_repo.update_status(
                job_id,
                final_status.value,
                stage="completed",
                progress=1.0,
            )
        except UnsupportedFormatError as exc:
            err = f"[{stage}] {exc}"
            elapsed_ms = round((time.perf_counter() - started_perf) * 1000.0, 1)
            existing = self.doc_repo.get(doc_id) or {}
            meta = dict(existing.get("metadata") or {})
            meta["processing_time_ms"] = elapsed_ms
            self.doc_repo.update_metadata(doc_id, metadata=meta)
            self.doc_repo.update_status(doc_id, DocumentStatus.FAILED, status_stage=stage, error_message=err)
            self.job_repo.update_status(job_id, "failed", stage=stage, error_message=err)
        except Exception as exc:
            err = f"[{stage}] {exc}"
            logger.warning("Ingestion failed for %s: %s", doc_id, err)
            elapsed_ms = round((time.perf_counter() - started_perf) * 1000.0, 1)
            existing = self.doc_repo.get(doc_id) or {}
            meta = dict(existing.get("metadata") or {})
            meta["processing_time_ms"] = elapsed_ms
            self.doc_repo.update_metadata(doc_id, metadata=meta)
            self.doc_repo.update_status(doc_id, DocumentStatus.FAILED, status_stage=stage, error_message=err)
            self.job_repo.update_status(job_id, "failed", stage=stage, error_message=err)
