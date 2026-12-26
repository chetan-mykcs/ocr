"""FastAPI v1 router implementing all PROJECT.md §10 endpoints."""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

_BACKEND_DIR = Path(__file__).resolve().parents[3]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from backend.app.core.config import get_settings
from backend.app.core.security import SecurityError, safe_join
from backend.app.database import (
    DocumentContentRepository,
    DocumentRepository,
    ExportRepository,
    JobRepository,
    QueryRepository,
    WorkspaceRepository,
    get_db,
)
from backend.app.schemas.document import (
    QueryRequest,
    QueryStatus,
    WorkspaceCreate,
)
from backend.app.services.export.exporter import ExportService
from backend.app.services.file_manager import FileManager
from backend.app.services.llm import build_layout_text, get_llm_engine, select_relevant_blocks, should_use_llm
from backend.app.services.retrieval.hybrid import HybridRetriever
from backend.app.services.ocr import OCRManager

router = APIRouter()


class ExportRequest(BaseModel):
    query_id: str = Field(..., min_length=1)
    format: str = Field(default="json")


def _get_job_queue(request: Request):
    return request.app.state.job_queue


def _format_workspace(ws: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": ws["id"],
        "workspace_id": ws["id"],
        "name": ws["name"],
        "description": ws.get("description"),
        "document_count": ws.get("document_count", 0),
        "created_at": ws["created_at"],
        "updated_at": ws["updated_at"],
    }


def _compute_processing_time_ms(doc: dict[str, Any], db=None) -> float | None:
    """Return exact processing duration from document metadata or latest processing_jobs row."""
    meta = doc.get("metadata") or {}
    if isinstance(meta, dict) and meta.get("processing_time_ms") is not None:
        try:
            return round(float(meta["processing_time_ms"]), 1)
        except (TypeError, ValueError):
            pass
    if db is None:
        db = get_db()
    try:
        jobs = JobRepository(db).list_by_document(doc["id"])
        if jobs:
            job = jobs[0]
            start_s = job.get("started_at") or job.get("created_at")
            end_s = job.get("completed_at")
            if start_s and end_s:
                t0 = datetime.fromisoformat(str(start_s).replace("Z", "+00:00"))
                t1 = datetime.fromisoformat(str(end_s).replace("Z", "+00:00"))
                return round(max((t1 - t0).total_seconds() * 1000.0, 0.0), 1)
    except Exception:
        pass
    return None


def _format_document(doc: dict[str, Any], db=None) -> dict[str, Any]:
    return {
        "id": doc["id"],
        "document_id": doc["id"],
        "workspace_id": doc["workspace_id"],
        "original_filename": doc["original_filename"],
        "stored_filename": doc["stored_filename"],
        "format": doc["format"],
        "detected_format": doc["format"],
        "mime_type": doc["mime_type"],
        "size_bytes": doc["size_bytes"],
        "file_size": doc["size_bytes"],
        "sha256": doc["sha256"],
        "status": doc["status"],
        "status_stage": doc.get("status_stage"),
        "error_message": doc.get("error_message"),
        "page_count": doc.get("page_count"),
        "content_kind": doc.get("content_kind"),
        "recommended_parser": doc.get("recommended_parser"),
        "encrypted": bool(doc.get("encrypted", False)),
        "processing_time_ms": _compute_processing_time_ms(doc, db=db),
        "warnings": doc.get("warnings", []),
        "created_at": doc["created_at"],
        "updated_at": doc["updated_at"],
    }


def _format_evidence(ev: dict[str, Any]) -> dict[str, Any]:
    return {
        "evidence_id": ev.get("evidence_id"),
        "document_id": ev.get("document_id"),
        "document_name": ev.get("source_file"),
        "source_file": ev.get("source_file"),
        "unit_id": ev.get("unit_id"),
        "page_number": ev.get("page_number"),
        "block_id": ev.get("block_id"),
        "table_id": ev.get("table_id"),
        "cell_coordinate": ev.get("cell_coordinate"),
        "sheet_name": ev.get("sheet_name"),
        "bbox": ev.get("bbox"),
        "text": ev.get("text", ""),
        "snippet": ev.get("text", ""),
        "source_method": ev.get("source_method"),
        "confidence": ev.get("confidence"),
        "score": ev.get("score"),
        "validation_status": ev.get("validation_status", "source_matched"),
    }


def _get_memory_info() -> dict[str, Any]:
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        if os.name == "nt":
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return {
                "total_gb": round(stat.ullTotalPhys / (1024**3), 2),
                "available_gb": round(stat.ullAvailPhys / (1024**3), 2),
                "used_percent": int(stat.dwMemoryLoad),
            }
    except Exception:
        pass
    return {"total_gb": None, "available_gb": None, "used_percent": None}


# ---------------------------------------------------------------------------
# Workspaces
# ---------------------------------------------------------------------------

@router.post("/workspaces", status_code=201)
def create_workspace(payload: WorkspaceCreate) -> dict[str, Any]:
    repo = WorkspaceRepository(get_db())
    ws = repo.create(name=payload.name, description=payload.description)
    return _format_workspace(ws)


@router.get("/workspaces")
def list_workspaces() -> dict[str, Any]:
    repo = WorkspaceRepository(get_db())
    items = [_format_workspace(w) for w in repo.list_all()]
    return {"workspaces": items, "count": len(items)}


@router.delete("/workspaces/{workspace_id}")
def delete_workspace(workspace_id: str) -> dict[str, Any]:
    db = get_db()
    ws_repo = WorkspaceRepository(db)
    ws = ws_repo.get(workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")

    doc_repo = DocumentRepository(db)
    fm = FileManager(db=db, settings=get_settings())
    for doc in doc_repo.list_by_workspace(workspace_id):
        fm.delete_document_file(doc["stored_filename"])

    ws_repo.delete(workspace_id)
    return {"deleted": True, "workspace_id": workspace_id}


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------

@router.post("/workspaces/{workspace_id}/documents", status_code=202)
async def upload_documents(
    workspace_id: str,
    request: Request,
    files: list[UploadFile] = File(...),
) -> dict[str, Any]:
    db = get_db()
    ws_repo = WorkspaceRepository(db)
    if ws_repo.get(workspace_id) is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")

    fm = FileManager(db=db, settings=get_settings())
    jq = _get_job_queue(request)

    accepted: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for upload in files:
        filename = upload.filename or "unnamed"
        try:
            content = await upload.read()
            result = fm.save_upload(workspace_id, filename, content)
            if result.is_duplicate:
                duplicates.append(
                    {
                        "filename": filename,
                        "document_id": result.document["id"],
                        "reason": "duplicate_sha256",
                    }
                )
            else:
                job = jq.submit_document(result.document["id"], workspace_id)
                doc_out = _format_document(result.document)
                doc_out["job_id"] = job["id"]
                doc_out["status"] = "queued"
                accepted.append(doc_out)
        except SecurityError as exc:
            rejected.append({"filename": filename, "error": str(exc)})
        except Exception as exc:
            rejected.append({"filename": filename, "error": str(exc)})

    return {
        "workspace_id": workspace_id,
        "documents": accepted,
        "duplicates": duplicates,
        "rejected": rejected,
    }


@router.get("/workspaces/{workspace_id}/documents")
def list_workspace_documents(workspace_id: str) -> dict[str, Any]:
    db = get_db()
    if WorkspaceRepository(db).get(workspace_id) is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    docs = [_format_document(d) for d in DocumentRepository(db).list_by_workspace(workspace_id)]
    return {"workspace_id": workspace_id, "documents": docs, "count": len(docs)}


@router.get("/documents/{doc_id}")
def get_document(doc_id: str) -> dict[str, Any]:
    doc = DocumentRepository(get_db()).get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    return _format_document(doc)


@router.get("/documents/{doc_id}/status")
def get_document_status(doc_id: str) -> dict[str, Any]:
    db = get_db()
    doc = DocumentRepository(db).get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    jobs = JobRepository(db).list_by_document(doc_id)
    latest_job = jobs[0] if jobs else None
    return {
        "document_id": doc_id,
        "status": doc["status"],
        "stage": doc.get("status_stage"),
        "progress": latest_job["progress"] if latest_job else (1.0 if doc["status"] in ("completed", "completed_with_warnings") else 0.0),
        "processing_time_ms": _compute_processing_time_ms(doc, db=db),
        "error_message": doc.get("error_message"),
        "warnings": doc.get("warnings", []),
        "updated_at": doc["updated_at"],
    }


@router.get("/documents/{doc_id}/content")
def get_document_content(doc_id: str) -> dict[str, Any]:
    db = get_db()
    doc = DocumentRepository(db).get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    content_repo = DocumentContentRepository(db)
    pages = content_repo.get_pages(doc_id)
    blocks = content_repo.get_blocks(doc_id)
    tables = content_repo.get_tables(doc_id)

    blocks_by_unit: dict[str, list[dict[str, Any]]] = {}
    for b in blocks:
        blocks_by_unit.setdefault(b.get("unit_id") or "", []).append(b)

    tables_by_unit: dict[str, list[dict[str, Any]]] = {}
    for t in tables:
        # Build 2D rows array for easy UI rendering
        rows: list[list[str]] = []
        r_count = int(t.get("row_count") or 0)
        c_count = int(t.get("col_count") or 0)
        if r_count > 0 and c_count > 0:
            grid = [["" for _ in range(c_count)] for _ in range(r_count)]
            for cell in t.get("cells") or []:
                ri, ci = int(cell["row_index"]), int(cell["col_index"])
                if 0 <= ri < r_count and 0 <= ci < c_count:
                    grid[ri][ci] = str(cell.get("value") or "")
            rows = grid
        t_out = dict(t)
        t_out["rows"] = rows
        tables_by_unit.setdefault(t.get("unit_id") or "", []).append(t_out)

    units: list[dict[str, Any]] = []
    for p in pages:
        uid = p.get("unit_id") or p.get("id") or ""
        units.append(
            {
                "unit_id": uid,
                "unit_type": p.get("unit_type", "page"),
                "page_number": p.get("page_number"),
                "sheet_name": p.get("label") if p.get("unit_type") == "sheet" else None,
                "label": p.get("label"),
                "blocks": blocks_by_unit.get(uid, []),
                "tables": tables_by_unit.get(uid, []),
                "warnings": p.get("warnings", []),
            }
        )

    return {
        "document_id": doc_id,
        "status": doc["status"],
        "original_filename": doc["original_filename"],
        "units": units,
        "total_blocks": len(blocks),
        "total_tables": len(tables),
    }


@router.post("/documents/{doc_id}/reprocess", status_code=202)
def reprocess_document(doc_id: str, request: Request) -> dict[str, Any]:
    db = get_db()
    doc = DocumentRepository(db).get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    jq = _get_job_queue(request)
    job = jq.submit_document(doc_id, doc["workspace_id"], job_type="reprocess")
    return {
        "document_id": doc_id,
        "job_id": job["id"],
        "status": "queued",
    }


@router.delete("/documents/{doc_id}")
def delete_document(doc_id: str) -> dict[str, Any]:
    db = get_db()
    doc_repo = DocumentRepository(db)
    doc = doc_repo.get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    fm = FileManager(db=db, settings=get_settings())
    fm.delete_document_file(doc["stored_filename"])
    doc_repo.delete(doc_id)
    return {"deleted": True, "document_id": doc_id}


# ---------------------------------------------------------------------------
# Queries & Evidence
# ---------------------------------------------------------------------------

@router.post("/queries")
def submit_query(payload: QueryRequest) -> dict[str, Any]:
    query_started_perf = time.perf_counter()
    db = get_db()
    if WorkspaceRepository(db).get(payload.workspace_id) is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")

    explicit_pages: list[int] | None = (
        sorted({int(p) for p in payload.page_numbers if int(p) >= 1})
        if payload.page_numbers
        else None
    )

    q_repo = QueryRepository(db)
    query_row = q_repo.create(
        workspace_id=payload.workspace_id,
        prompt=payload.prompt,
        document_ids=payload.document_ids,
        output_format=payload.output_format,
    )
    query_id = query_row["id"]

    try:
        q_repo.update_status(query_id, QueryStatus.PLANNING)
        retriever = HybridRetriever(db)
        outcome = retriever.search_and_answer(
            workspace_id=payload.workspace_id,
            prompt=payload.prompt,
            document_ids=payload.document_ids,
            page_numbers=explicit_pages,
            output_format=payload.output_format,
            top_k=payload.top_k,
        )

        plan = outcome["plan"]
        q_repo.update_status(query_id, QueryStatus.RETRIEVING, plan=plan)

        mode = outcome["mode"]
        answer = outcome["answer"]
        structured_data = outcome["structured_data"] if isinstance(outcome["structured_data"], dict) else {}
        warnings = list(outcome["warnings"])
        evidence_list = list(outcome["evidence"])
        llm_latency_ms: float | None = None

        # Route ALL natural-language prompts through persistent local offline LLM when available.
        llm_engine = get_llm_engine()
        ready_doc_ids = outcome["documents_searched"]
        selected_pages_map: dict[str, list[int]] = {}
        if ready_doc_ids and should_use_llm(payload.prompt, payload.output_format) and llm_engine.is_available():
            q_repo.update_status(query_id, QueryStatus.GENERATING, plan=plan)
            content_repo = DocumentContentRepository(db)
            layout_chunks: list[str] = []
            if explicit_pages:
                max_total_chars = 8000
            else:
                is_large_prompt = len(payload.prompt) > 1500
                max_total_chars = 3200 if is_large_prompt else 5000
                max_pages = 2 if is_large_prompt else 3
            per_doc_budget = max(2000, max_total_chars // max(len(ready_doc_ids), 1))
            doc_repo = DocumentRepository(db)
            for did in ready_doc_ids:
                d_meta = doc_repo.get(did)
                d_name = d_meta["original_filename"] if d_meta else did
                blks = content_repo.get_blocks(did)
                if explicit_pages:
                    allowed_set = set(explicit_pages)
                    filtered_blks = [b for b in blks if b.get("page_number") in allowed_set]
                    layout_txt = build_layout_text(filtered_blks, max_chars=per_doc_budget)
                    picked_pages = sorted({
                        int(b["page_number"])
                        for b in filtered_blks
                        if b.get("page_number") is not None
                    })
                else:
                    layout_txt, picked_pages = select_relevant_blocks(
                        blks,
                        payload.prompt,
                        max_chars=per_doc_budget,
                        max_pages=max_pages,
                    )
                if picked_pages:
                    selected_pages_map[d_name] = picked_pages
                if layout_txt:
                    layout_chunks.append(f"### DOCUMENT: {d_name} ({did}) ###\n{layout_txt}")
            context_text = "\n\n".join(layout_chunks)[:max_total_chars]

            expect_json = (
                (payload.output_format or "").lower() == "json"
                or ("{" in payload.prompt and "}" in payload.prompt)
                or "json" in payload.prompt.lower()
            )
            llm_res = llm_engine.generate_extraction(
                payload.prompt,
                context_text,
                expect_json=expect_json,
                max_tokens=1024 if expect_json else 768,
            )
            llm_latency_ms = llm_res.get("latency_ms")
            if llm_res.get("error"):
                warnings.append(f"Local LLM error (fell back to keyword mode): {llm_res['error']}")
            elif llm_res.get("text"):
                mode = "local_llm_offline"
                answer = llm_res["text"]
                structured_data["mode"] = mode
                structured_data["llm_model"] = llm_res.get("model_name")
                structured_data["llm_runtime"] = llm_res.get("runtime")
                structured_data["llm_latency_ms"] = llm_latency_ms
                structured_data["llm_json"] = llm_res.get("json_data")
                if llm_res.get("json_data") is not None:
                    structured_data["found"] = True

        pages_searched = explicit_pages if explicit_pages else sorted(
            {p for plist in selected_pages_map.values() for p in plist}
        )
        query_time_ms = round((time.perf_counter() - query_started_perf) * 1000.0, 1)
        structured_data["selected_pages"] = selected_pages_map
        structured_data["pages_searched"] = pages_searched
        structured_data["query_time_ms"] = query_time_ms
        structured_data["llm_latency_ms"] = llm_latency_ms

        saved_evidence = q_repo.save_evidence(query_id, evidence_list)
        q_repo.save_result(
            query_id,
            answer=answer,
            structured_data=structured_data,
            documents_searched=outcome["documents_searched"],
            documents_pending=outcome["documents_pending"],
            mode=mode,
            warnings=warnings,
        )

        final_status = (
            QueryStatus.COMPLETED_WITH_WARNINGS
            if warnings
            else QueryStatus.COMPLETED
        )
        q_repo.update_status(query_id, final_status, plan=plan)

        return {
            "query_id": query_id,
            "workspace_id": payload.workspace_id,
            "status": final_status.value,
            "prompt": payload.prompt,
            "output_format": payload.output_format,
            "retrieval_mode": mode,
            "query_plan": plan.model_dump(),
            "answer": answer,
            "structured_output": structured_data,
            "documents_searched": outcome["documents_searched"],
            "documents_pending": outcome["documents_pending"],
            "unprocessed_documents": outcome["pending_details"],
            "pages_searched": pages_searched,
            "query_time_ms": query_time_ms,
            "llm_latency_ms": llm_latency_ms,
            "warnings": warnings,
            "evidence": [_format_evidence(e) for e in saved_evidence],
        }
    except Exception as exc:
        q_repo.update_status(query_id, QueryStatus.FAILED, error_message=str(exc))
        raise HTTPException(status_code=500, detail=f"Query failed: {exc}")


@router.get("/queries/{query_id}")
def get_query(query_id: str) -> dict[str, Any]:
    db = get_db()
    q_repo = QueryRepository(db)
    q = q_repo.get(query_id)
    if q is None:
        raise HTTPException(status_code=404, detail="Query not found.")
    res = q_repo.get_result(query_id) or {}
    sdata = res.get("structured_data") if isinstance(res.get("structured_data"), dict) else {}
    evidence = [_format_evidence(e) for e in q_repo.get_evidence(query_id)]
    return {
        "query_id": q["id"],
        "workspace_id": q["workspace_id"],
        "status": q["status"],
        "prompt": q["prompt"],
        "output_format": q["output_format"],
        "retrieval_mode": res.get("mode", "keyword_offline"),
        "query_plan": q.get("plan"),
        "answer": res.get("answer", ""),
        "structured_output": res.get("structured_data"),
        "documents_searched": res.get("documents_searched", []),
        "documents_pending": res.get("documents_pending", []),
        "pages_searched": sdata.get("pages_searched", []),
        "query_time_ms": sdata.get("query_time_ms"),
        "llm_latency_ms": sdata.get("llm_latency_ms"),
        "warnings": res.get("warnings", []),
        "error_message": q.get("error_message"),
        "evidence": evidence,
        "created_at": q["created_at"],
        "completed_at": q.get("completed_at"),
    }


@router.get("/queries/{query_id}/evidence")
def get_query_evidence(query_id: str) -> dict[str, Any]:
    db = get_db()
    q_repo = QueryRepository(db)
    if q_repo.get(query_id) is None:
        raise HTTPException(status_code=404, detail="Query not found.")
    items = [_format_evidence(e) for e in q_repo.get_evidence(query_id)]
    return {"query_id": query_id, "evidence": items, "count": len(items)}


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

@router.post("/exports", status_code=201)
def create_export(payload: ExportRequest) -> dict[str, Any]:
    db = get_db()
    q_repo = QueryRepository(db)
    q = q_repo.get(payload.query_id)
    if q is None:
        raise HTTPException(status_code=404, detail="Query not found.")
    res = q_repo.get_result(payload.query_id) or {}
    evidence = [_format_evidence(e) for e in q_repo.get_evidence(payload.query_id)]

    settings = get_settings()
    exporter = ExportService(settings.exports_dir)
    export_id = f"exp_{uuid4().hex[:16]}"
    try:
        file_info = exporter.export_query_result(
            export_id=export_id,
            query_id=payload.query_id,
            prompt=q["prompt"],
            answer=res.get("answer", ""),
            fmt=payload.format,
            evidence=evidence,
            structured_output=res.get("structured_data"),
            metadata={
                "retrieval_mode": res.get("mode", "keyword_offline"),
                "documents_searched": res.get("documents_searched", []),
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    exp_repo = ExportRepository(db)
    exp_repo.create(
        export_id=export_id,
        workspace_id=q["workspace_id"],
        query_id=payload.query_id,
        export_format=file_info["format"],
        filename=file_info["filename"],
        status="completed",
        size_bytes=file_info["file_size"],
    )

    return {
        "export_id": export_id,
        "query_id": payload.query_id,
        "format": file_info["format"],
        "filename": file_info["filename"],
        "size_bytes": file_info["file_size"],
        "download_url": f"/api/v1/exports/{export_id}/download",
    }


@router.get("/exports/{export_id}")
def get_export(export_id: str) -> dict[str, Any]:
    exp = ExportRepository(get_db()).get(export_id)
    if exp is None:
        raise HTTPException(status_code=404, detail="Export not found.")
    return {
        "export_id": exp["id"],
        "workspace_id": exp["workspace_id"],
        "query_id": exp.get("query_id"),
        "format": exp["format"],
        "filename": exp["filename"],
        "status": exp["status"],
        "size_bytes": exp.get("size_bytes"),
        "download_url": f"/api/v1/exports/{exp['id']}/download",
        "created_at": exp["created_at"],
    }


@router.get("/exports/{export_id}/download")
def download_export(export_id: str) -> FileResponse:
    exp = ExportRepository(get_db()).get(export_id)
    if exp is None:
        raise HTTPException(status_code=404, detail="Export not found.")
    settings = get_settings()
    try:
        file_path = safe_join(settings.exports_dir, exp["filename"])
    except SecurityError:
        raise HTTPException(status_code=400, detail="Invalid export filename.")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Export file missing on disk.")
    exporter = ExportService(settings.exports_dir)
    return FileResponse(
        path=str(file_path),
        media_type=exporter.mime_type_for(exp["format"]),
        filename=exp["filename"],
    )


# ---------------------------------------------------------------------------
# System Health & Capabilities
# ---------------------------------------------------------------------------

@router.get("/system/health")
def system_health(request: Request) -> dict[str, Any]:
    jq = _get_job_queue(request)
    return {
        "status": "ok",
        "offline_mode": True,
        "worker_running": jq.is_running() if jq else False,
        "queue_pending": jq.pending_count() if jq else 0,
        "database": "sqlite_fts5",
    }


@router.get("/system/capabilities")
def system_capabilities(request: Request) -> dict[str, Any]:
    ocr_manager = getattr(request.app.state, "ocr_manager", None) or OCRManager()
    ocr_statuses = ocr_manager.get_engine_statuses()
    active_ocr = ocr_manager.get_active_engine_name()
    llm_status = get_llm_engine().get_status()

    parsers = ["pdf", "docx", "xlsx", "csv", "pptx", "txt", "markdown"]
    return {
        "offline_mode": True,
        "cpu_only": True,
        "worker_concurrency": 1,
        "ocr_active_engine": active_ocr,
        "ocr_engines": ocr_statuses,
        "parsers": parsers,
        "retrieval_mode": "local_llm_offline" if llm_status.get("available") else "keyword_offline",
        "embeddings_available": False,
        "llm": llm_status,
        "memory": _get_memory_info(),
        "export_formats": ["json", "csv", "xlsx", "markdown", "txt"],
    }
