"""Document normalizer and deterministic chunker (PROJECT.md §6.9).

Normalizes extracted text with Unicode NFC and safe whitespace cleanup while
NEVER corrupting meaningful identifiers such as GSTINs, invoice numbers,
vehicle registration numbers, leading zeros, decimal separators, or dates.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from ..parsers.base import ParseResult

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_MULTI_SPACE_RE = re.compile(r"[ \t\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def normalize_text(text: str) -> str:
    """Apply lossless Unicode NFC normalization and safe whitespace cleanup.

    Intentionally preserves:
    - punctuation, hyphens, slashes, colons (invoice numbers, dates)
    - decimal separators and commas in numbers
    - leading zeros in IDs/codes/phone numbers
    - alphanumeric casing (GSTINs, vehicle numbers)
    """
    if not text:
        return ""
    # NFC preserves combined glyphs (important for Hindi/Devanagari & accented text).
    cleaned = unicodedata.normalize("NFC", text)
    # Normalize CRLF / CR to LF.
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    # Remove invisible zero-width joiners/BOM artifacts without touching real chars.
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    # Collapse horizontal whitespace runs line by line so table tabs remain readable.
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in cleaned.split("\n")]
    cleaned = "\n".join(lines)
    # Collapse 3+ consecutive newlines down to a single blank line.
    cleaned = _MULTI_NEWLINE_RE.sub("\n\n", cleaned)
    return cleaned.strip()


@dataclass(slots=True)
class DocumentChunk:
    """Deterministic retrievable chunk with full source provenance."""

    chunk_id: str
    document_id: str
    unit_id: str
    page_number: int | None
    block_id: str
    text: str
    bbox: list[float] | None = None
    source_method: str = "native"
    engine_name: str | None = None
    confidence: float | None = None
    sheet_name: str | None = None
    block_type: str = "paragraph"
    chunk_index: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "unit_id": self.unit_id,
            "page_number": self.page_number,
            "block_id": self.block_id,
            "text": self.text,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "source_method": self.source_method,
            "engine_name": self.engine_name,
            "confidence": self.confidence,
            "sheet_name": self.sheet_name,
            "block_type": self.block_type,
            "chunk_index": self.chunk_index,
            "metadata": dict(self.metadata),
        }


class DocumentNormalizer:
    """Normalizes ``ParseResult`` objects in place (or copy) and builds chunks."""

    def __init__(self, max_chunk_chars: int = 1200, chunk_overlap_chars: int = 150) -> None:
        self.max_chunk_chars = max(200, int(max_chunk_chars))
        self.chunk_overlap_chars = max(0, min(int(chunk_overlap_chars), self.max_chunk_chars // 2))

    def normalize(self, result: ParseResult) -> ParseResult:
        """Normalize block and table cell text inside ``result`` safely."""
        for unit in result.units:
            for block in unit.blocks:
                raw = block.text
                cleaned = normalize_text(raw)
                if raw != cleaned and "raw_text" not in block.metadata:
                    block.metadata["normalized"] = True
                block.text = cleaned
            for table in unit.tables:
                for cell in table.cells:
                    cell.text = normalize_text(cell.text)
        return result

    def create_chunks(self, result: ParseResult) -> list[DocumentChunk]:
        """Deterministically split normalized blocks into traceable chunks.

        Preserves ``document_id``, ``unit_id``, ``page_number``, ``block_id``,
        ``bbox``, and ``source_method`` on every chunk.
        """
        chunks: list[DocumentChunk] = []
        global_index = 0

        for unit in result.units:
            ordered_blocks = sorted(unit.blocks, key=lambda b: b.reading_order)
            for block in ordered_blocks:
                text = normalize_text(block.text)
                if not text:
                    continue

                if len(text) <= self.max_chunk_chars:
                    global_index += 1
                    chunks.append(
                        DocumentChunk(
                            chunk_id=f"{result.document_id}_chk_{global_index:05d}",
                            document_id=result.document_id,
                            unit_id=unit.unit_id,
                            page_number=unit.page_number,
                            block_id=block.block_id,
                            text=text,
                            bbox=list(block.bbox) if block.bbox is not None else None,
                            source_method=block.source_method,
                            engine_name=block.engine_name,
                            confidence=block.confidence,
                            sheet_name=unit.sheet_name,
                            block_type=block.block_type,
                            chunk_index=global_index - 1,
                        )
                    )
                    continue

                # Split long blocks cleanly at whitespace boundaries with overlap.
                start = 0
                text_len = len(text)
                part = 0
                while start < text_len:
                    end = min(start + self.max_chunk_chars, text_len)
                    if end < text_len:
                        # Prefer breaking on newline or space in the last 25% of the window.
                        split_floor = start + int(self.max_chunk_chars * 0.75)
                        nl = text.rfind("\n", split_floor, end)
                        sp = text.rfind(" ", split_floor, end)
                        cut = nl if nl >= split_floor else sp
                        if cut > start:
                            end = cut

                    snippet = text[start:end].strip()
                    if snippet:
                        part += 1
                        global_index += 1
                        chunks.append(
                            DocumentChunk(
                                chunk_id=f"{result.document_id}_chk_{global_index:05d}",
                                document_id=result.document_id,
                                unit_id=unit.unit_id,
                                page_number=unit.page_number,
                                block_id=block.block_id,
                                text=snippet,
                                bbox=list(block.bbox) if block.bbox is not None else None,
                                source_method=block.source_method,
                                engine_name=block.engine_name,
                                confidence=block.confidence,
                                sheet_name=unit.sheet_name,
                                block_type=block.block_type,
                                chunk_index=global_index - 1,
                                metadata={"part": part, "char_start": start, "char_end": end},
                            )
                        )

                    if end >= text_len:
                        break
                    next_start = max(start + 1, end - self.chunk_overlap_chars)
                    start = next_start

        return chunks

    def normalize_and_chunk(self, result: ParseResult) -> tuple[ParseResult, list[DocumentChunk]]:
        """Convenience method returning ``(normalized_result, chunks)``."""
        self.normalize(result)
        return result, self.create_chunks(result)
