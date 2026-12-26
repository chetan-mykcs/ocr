"""Immutable file upload storage, validation, hashing, and deduplication."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

from backend.app.core.config import Settings, get_settings
from backend.app.core.security import (
    SecurityError,
    compute_sha256,
    detect_magic_mime,
    safe_join,
    sanitize_filename,
    validate_extension,
    validate_mime_matches_extension,
    validate_upload_size,
)
from backend.app.database.db import DatabaseManager, get_db
from backend.app.database.repositories import DocumentRepository, WorkspaceRepository
from backend.app.schemas.document import DocumentStatus


@dataclass
class SaveUploadResult:
    document: dict[str, Any]
    original_path: Path
    is_duplicate: bool = False


class FileManager:
    """Manages immutable original uploads inside data/originals/."""

    def __init__(
        self,
        db: DatabaseManager | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.settings.ensure_directories()
        self.db = db or get_db()
        self.workspaces = WorkspaceRepository(self.db)
        self.documents = DocumentRepository(self.db)

    def _read_bytes_limited(self, content: bytes | BinaryIO) -> bytes:
        max_bytes = self.settings.max_upload_size_bytes
        if isinstance(content, (bytes, bytearray)):
            data = bytes(content)
            validate_upload_size(len(data), max_bytes)
            return data

        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = content.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise SecurityError(
                    f"Uploaded file size exceeds maximum allowed ({max_bytes} bytes)."
                )
            chunks.append(chunk)
        validate_upload_size(total, max_bytes)
        return b"".join(chunks)

    def save_upload(
        self,
        workspace_id: str,
        filename: str,
        content: bytes | BinaryIO,
        *,
        allow_duplicate: bool = False,
    ) -> SaveUploadResult:
        """Validate, hash, deduplicate per workspace, persist original, and record DB row."""
        if self.workspaces.get(workspace_id) is None:
            raise KeyError(f"Workspace not found: {workspace_id}")

        clean_name = sanitize_filename(filename)
        ext = validate_extension(
            clean_name,
            {e.lower() for e in self.settings.security.allowed_extensions},
        )
        raw_bytes = self._read_bytes_limited(content)
        mime_type = detect_magic_mime(raw_bytes, filename=clean_name)
        validate_mime_matches_extension(mime_type, clean_name)

        sha256 = compute_sha256(raw_bytes)
        if not allow_duplicate:
            existing = self.documents.find_by_sha256(workspace_id, sha256)
            if existing is not None:
                existing_path = safe_join(self.settings.originals_dir, existing["stored_filename"])
                return SaveUploadResult(
                    document=existing,
                    original_path=existing_path,
                    is_duplicate=True,
                )

        doc_id = f"doc_{uuid4().hex[:16]}"
        stored_filename = f"{doc_id}{ext}"
        dest_path = safe_join(self.settings.originals_dir, stored_filename)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(raw_bytes)

        file_format = ext.lstrip(".").lower()
        if file_format == "jpeg":
            file_format = "jpg"
        elif file_format == "tif":
            file_format = "tiff"

        doc = self.documents.create(
            doc_id=doc_id,
            workspace_id=workspace_id,
            original_filename=clean_name,
            stored_filename=stored_filename,
            file_format=file_format,
            mime_type=mime_type,
            size_bytes=len(raw_bytes),
            sha256=sha256,
            status=DocumentStatus.UPLOADED,
            status_stage="uploaded",
        )
        return SaveUploadResult(
            document=doc,
            original_path=dest_path,
            is_duplicate=False,
        )

    def get_original_path(self, doc_id: str) -> Path:
        """Resolve the immutable original file path for a stored document."""
        doc = self.documents.get(doc_id)
        if doc is None:
            raise KeyError(f"Document not found: {doc_id}")
        return safe_join(self.settings.originals_dir, doc["stored_filename"])

    def delete_document_file(self, stored_filename: str) -> bool:
        """Safely delete a stored original file inside data/originals/."""
        path = safe_join(self.settings.originals_dir, stored_filename)
        if path.is_file():
            path.unlink()
            return True
        return False


def save_upload(
    workspace_id: str,
    filename: str,
    content: bytes | BinaryIO,
    *,
    allow_duplicate: bool = False,
    db: DatabaseManager | None = None,
    settings: Settings | None = None,
) -> SaveUploadResult:
    """Module-level convenience wrapper around FileManager.save_upload."""
    manager = FileManager(db=db, settings=settings)
    return manager.save_upload(
        workspace_id=workspace_id,
        filename=filename,
        content=content,
        allow_duplicate=allow_duplicate,
    )
