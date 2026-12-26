"""Unified Document Model and core API Pydantic v2 schemas."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class DocumentStatus(str, Enum):
    UPLOADED = "uploaded"
    VALIDATING = "validating"
    QUEUED = "queued"
    EXTRACTING = "extracting"
    OCR_PROCESSING = "ocr_processing"
    NORMALIZING = "normalizing"
    INDEXING = "indexing"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed_with_warnings"
    FAILED = "failed"


class QueryStatus(str, Enum):
    QUEUED = "queued"
    PLANNING = "planning"
    RETRIEVING = "retrieving"
    GENERATING = "generating"
    VALIDATING = "validating"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed_with_warnings"
    FAILED = "failed"


class ContentKind(str, Enum):
    DIGITAL = "digital"
    SCANNED = "scanned"
    MIXED = "mixed"
    STRUCTURED = "structured"
    IMAGE = "image"
    UNKNOWN = "unknown"


class ExtractionWarning(BaseModel):
    code: str
    message: str
    stage: str = "extraction"
    page_number: int | None = None
    severity: Literal["info", "warning", "error"] = "warning"


class ContentBlock(BaseModel):
    block_id: str
    block_type: str = "paragraph"
    text: str
    bbox: list[float] | None = None
    source_method: str = "native"
    confidence: float | None = None
    language: str | None = None
    engine: str | None = None
    model_version: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TableCell(BaseModel):
    cell_id: str
    row_index: int
    col_index: int
    row_span: int = 1
    col_span: int = 1
    value: str = ""
    formula: str | None = None
    sheet_name: str | None = None
    cell_coordinate: str | None = None
    bbox: list[float] | None = None
    confidence: float | None = None


class DocumentTable(BaseModel):
    table_id: str
    sheet_name: str | None = None
    row_count: int = 0
    col_count: int = 0
    cells: list[TableCell] = Field(default_factory=list)
    bbox: list[float] | None = None
    source_method: str = "native"
    caption: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentUnit(BaseModel):
    unit_id: str
    unit_type: Literal["page", "slide", "sheet", "document"] = "page"
    page_number: int | None = None
    label: str | None = None
    width: float | None = None
    height: float | None = None
    content_kind: str | None = None
    blocks: list[ContentBlock] = Field(default_factory=list)
    tables: list[DocumentTable] = Field(default_factory=list)
    warnings: list[ExtractionWarning] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentModel(BaseModel):
    document_id: str
    workspace_id: str | None = None
    source_file: str
    format: str
    mime_type: str | None = None
    sha256: str | None = None
    units: list[DocumentUnit] = Field(default_factory=list)
    warnings: list[ExtractionWarning] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceRef(BaseModel):
    evidence_id: str | None = None
    document_id: str
    source_file: str
    page_number: int | None = None
    unit_id: str | None = None
    block_id: str | None = None
    table_id: str | None = None
    cell_coordinate: str | None = None
    sheet_name: str | None = None
    bbox: list[float] | None = None
    text: str
    source_method: str | None = None
    confidence: float | None = None
    score: float | None = None
    validation_status: str = "source_matched"


class QueryPlan(BaseModel):
    intent: str = "search"
    scope: str = "workspace"
    entities: list[str] = Field(default_factory=list)
    exact_terms: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    keyword_search: bool = True
    vector_search: bool = False
    output_format: str = "answer"
    require_evidence: bool = True
    missing_value_policy: str = "null"
    document_ids: list[str] | None = None


class QueryRequest(BaseModel):
    workspace_id: str
    prompt: str = Field(..., min_length=1, max_length=32000)
    document_ids: list[str] | None = None
    page_numbers: list[int] | None = Field(default=None, max_length=200)
    output_format: str = "answer"
    top_k: int = Field(default=12, ge=1, le=100)

    @field_validator("page_numbers")
    @classmethod
    def _validate_page_numbers(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if len(value) > 200:
            raise ValueError("page_numbers cannot exceed 200 entries.")
        cleaned: list[int] = []
        seen: set[int] = set()
        for page in value:
            if page < 1:
                raise ValueError("page_numbers entries must be positive integers (>= 1).")
            if page not in seen:
                seen.add(page)
                cleaned.append(page)
        return sorted(cleaned) if cleaned else None


class QueryResult(BaseModel):
    query_id: str
    workspace_id: str
    status: QueryStatus
    prompt: str
    plan: QueryPlan | None = None
    answer: str = ""
    structured_data: Any | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)
    documents_searched: list[str] = Field(default_factory=list)
    documents_pending: list[str] = Field(default_factory=list)
    mode: str = "keyword_offline"
    warnings: list[str] = Field(default_factory=list)
    error_message: str | None = None
    created_at: str
    completed_at: str | None = None


class WorkspaceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)


class WorkspaceResponse(BaseModel):
    id: str
    name: str
    description: str | None = None
    document_count: int = 0
    created_at: str
    updated_at: str


class DocumentResponse(BaseModel):
    id: str
    workspace_id: str
    original_filename: str
    stored_filename: str
    format: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: DocumentStatus
    status_stage: str | None = None
    error_message: str | None = None
    page_count: int | None = None
    content_kind: str | None = None
    recommended_parser: str | None = None
    encrypted: bool = False
    is_duplicate: bool = False
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str
    updated_at: str
