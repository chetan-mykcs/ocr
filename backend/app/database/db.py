"""SQLite connection manager, WAL configuration, and schema migrations."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from backend.app.core.config import get_settings

SCHEMA_VERSION = 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL,
    format TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'uploaded',
    status_stage TEXT,
    error_message TEXT,
    page_count INTEGER,
    content_kind TEXT,
    recommended_parser TEXT,
    encrypted INTEGER NOT NULL DEFAULT 0,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_documents_workspace ON documents(workspace_id);
CREATE INDEX IF NOT EXISTS idx_documents_sha256 ON documents(workspace_id, sha256);
CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);

CREATE TABLE IF NOT EXISTS document_pages (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    unit_type TEXT NOT NULL DEFAULT 'page',
    page_number INTEGER,
    label TEXT,
    width REAL,
    height REAL,
    content_kind TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_document_pages_doc ON document_pages(document_id, page_number);

CREATE TABLE IF NOT EXISTS content_blocks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    page_number INTEGER,
    block_order INTEGER NOT NULL DEFAULT 0,
    block_type TEXT NOT NULL DEFAULT 'paragraph',
    text TEXT NOT NULL,
    bbox_json TEXT,
    source_method TEXT NOT NULL DEFAULT 'native',
    confidence REAL,
    language TEXT,
    engine TEXT,
    model_version TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE,
    FOREIGN KEY (unit_id) REFERENCES document_pages(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_content_blocks_doc ON content_blocks(document_id, page_number, block_order);
CREATE INDEX IF NOT EXISTS idx_content_blocks_ws ON content_blocks(workspace_id);

CREATE TABLE IF NOT EXISTS document_tables (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    page_number INTEGER,
    sheet_name TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    col_count INTEGER NOT NULL DEFAULT 0,
    bbox_json TEXT,
    source_method TEXT NOT NULL DEFAULT 'native',
    caption TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE,
    FOREIGN KEY (unit_id) REFERENCES document_pages(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_document_tables_doc ON document_tables(document_id, page_number);

CREATE TABLE IF NOT EXISTS table_cells (
    id TEXT PRIMARY KEY,
    table_id TEXT NOT NULL,
    row_index INTEGER NOT NULL,
    col_index INTEGER NOT NULL,
    row_span INTEGER NOT NULL DEFAULT 1,
    col_span INTEGER NOT NULL DEFAULT 1,
    value TEXT NOT NULL DEFAULT '',
    formula TEXT,
    sheet_name TEXT,
    cell_coordinate TEXT,
    bbox_json TEXT,
    confidence REAL,
    FOREIGN KEY (table_id) REFERENCES document_tables(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_table_cells_table ON table_cells(table_id, row_index, col_index);

CREATE TABLE IF NOT EXISTS processing_jobs (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    job_type TEXT NOT NULL DEFAULT 'ingest',
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT,
    progress REAL NOT NULL DEFAULT 0.0,
    error_message TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_processing_jobs_doc ON processing_jobs(document_id);
CREATE INDEX IF NOT EXISTS idx_processing_jobs_status ON processing_jobs(status);

CREATE TABLE IF NOT EXISTS queries (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    prompt TEXT NOT NULL,
    document_ids_json TEXT,
    output_format TEXT NOT NULL DEFAULT 'answer',
    status TEXT NOT NULL DEFAULT 'queued',
    plan_json TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_queries_workspace ON queries(workspace_id, created_at);

CREATE TABLE IF NOT EXISTS query_results (
    id TEXT PRIMARY KEY,
    query_id TEXT NOT NULL UNIQUE,
    answer TEXT NOT NULL DEFAULT '',
    structured_data_json TEXT,
    documents_searched_json TEXT NOT NULL DEFAULT '[]',
    documents_pending_json TEXT NOT NULL DEFAULT '[]',
    mode TEXT NOT NULL DEFAULT 'keyword_offline',
    warnings_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    FOREIGN KEY (query_id) REFERENCES queries(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    query_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    unit_id TEXT,
    page_number INTEGER,
    block_id TEXT,
    table_id TEXT,
    cell_coordinate TEXT,
    sheet_name TEXT,
    bbox_json TEXT,
    text TEXT NOT NULL,
    source_method TEXT,
    confidence REAL,
    score REAL,
    validation_status TEXT NOT NULL DEFAULT 'source_matched',
    FOREIGN KEY (query_id) REFERENCES queries(id) ON DELETE CASCADE,
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_evidence_query ON evidence(query_id);

CREATE TABLE IF NOT EXISTS model_registry (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    model_type TEXT NOT NULL,
    version TEXT,
    engine TEXT,
    local_path TEXT,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'unavailable',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_runs (
    id TEXT PRIMARY KEY,
    model_id TEXT,
    task_type TEXT NOT NULL,
    document_id TEXT,
    query_id TEXT,
    latency_ms REAL,
    status TEXT NOT NULL DEFAULT 'completed',
    error_message TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (model_id) REFERENCES model_registry(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS corrections (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    query_id TEXT,
    field_name TEXT,
    block_id TEXT,
    original_value TEXT,
    corrected_value TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_corrections_doc ON corrections(document_id);

CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    query_id TEXT,
    format TEXT NOT NULL,
    filename TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    size_bytes INTEGER,
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE,
    FOREIGN KEY (query_id) REFERENCES queries(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_exports_workspace ON exports(workspace_id);

-- FTS5 index for exact-match & keyword retrieval (invoice numbers, GSTINs, vehicle numbers)
CREATE VIRTUAL TABLE IF NOT EXISTS content_blocks_fts USING fts5(
    text,
    block_id UNINDEXED,
    document_id UNINDEXED,
    workspace_id UNINDEXED,
    unit_id UNINDEXED,
    page_number UNINDEXED,
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS trg_content_blocks_ai AFTER INSERT ON content_blocks
BEGIN
    INSERT INTO content_blocks_fts(text, block_id, document_id, workspace_id, unit_id, page_number)
    VALUES (NEW.text, NEW.id, NEW.document_id, NEW.workspace_id, NEW.unit_id, NEW.page_number);
END;

CREATE TRIGGER IF NOT EXISTS trg_content_blocks_ad AFTER DELETE ON content_blocks
BEGIN
    DELETE FROM content_blocks_fts WHERE block_id = OLD.id;
END;

CREATE TRIGGER IF NOT EXISTS trg_content_blocks_au AFTER UPDATE OF text, document_id, workspace_id, unit_id, page_number ON content_blocks
BEGIN
    DELETE FROM content_blocks_fts WHERE block_id = OLD.id;
    INSERT INTO content_blocks_fts(text, block_id, document_id, workspace_id, unit_id, page_number)
    VALUES (NEW.text, NEW.id, NEW.document_id, NEW.workspace_id, NEW.unit_id, NEW.page_number);
END;
"""


class DatabaseManager:
    """Thread-safe SQLite connection manager with WAL mode and foreign keys enabled."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is None:
            settings = get_settings()
            settings.ensure_directories()
            self.db_path = settings.database_path
        else:
            self.db_path = Path(db_path).resolve()
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_lock = threading.Lock()
        self._initialized = False

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA recursive_triggers = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._init_lock:
            with self.connection() as conn:
                conn.executescript(_SCHEMA_SQL)
                row = conn.execute(
                    "SELECT version FROM schema_migrations WHERE version = ?",
                    (SCHEMA_VERSION,),
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO schema_migrations(version) VALUES (?)",
                        (SCHEMA_VERSION,),
                    )
            self._initialized = True

    def ensure_initialized(self) -> None:
        if not self._initialized:
            self.init_schema()


_DEFAULT_DB: DatabaseManager | None = None
_DEFAULT_DB_LOCK = threading.Lock()


def get_db() -> DatabaseManager:
    """Return the singleton DatabaseManager initialized for the configured SQLite path."""
    global _DEFAULT_DB
    with _DEFAULT_DB_LOCK:
        if _DEFAULT_DB is None:
            _DEFAULT_DB = DatabaseManager()
            _DEFAULT_DB.init_schema()
        return _DEFAULT_DB


def reset_db(db_path: Path | str | None = None) -> DatabaseManager:
    """Reset the singleton DatabaseManager (useful for isolated tests)."""
    global _DEFAULT_DB
    with _DEFAULT_DB_LOCK:
        _DEFAULT_DB = DatabaseManager(db_path=db_path)
        _DEFAULT_DB.init_schema()
        return _DEFAULT_DB
