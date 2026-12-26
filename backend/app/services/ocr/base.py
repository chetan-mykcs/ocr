"""Base OCR engine interface and result dataclasses (PROJECT.md §6.5)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np


@dataclass(slots=True)
class OCRLine:
    """Single recognized text line or word box emitted by an OCR engine."""

    text: str
    bbox: list[float]  # [x0, y0, x1, y1] in image pixel coordinates
    confidence: float | None = None
    polygon: list[list[float]] | None = None
    language: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "bbox": list(self.bbox),
            "confidence": self.confidence,
            "polygon": self.polygon,
            "language": self.language,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class OCRResult:
    """Structured OCR output for a single image/page."""

    lines: list[OCRLine] = field(default_factory=list)
    engine_name: str = ""
    model_version: str | None = None
    language: str = "en"
    image_size: tuple[int, int] = (0, 0)  # (width, height)
    coordinate_system: str = "image_pixels"
    applied_ops: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def full_text(self) -> str:
        return "\n".join(ln.text for ln in self.lines if ln.text.strip())

    @property
    def average_confidence(self) -> float | None:
        scores = [ln.confidence for ln in self.lines if ln.confidence is not None]
        if not scores:
            return None
        return round(sum(scores) / len(scores), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_name": self.engine_name,
            "model_version": self.model_version,
            "language": self.language,
            "image_size": list(self.image_size),
            "coordinate_system": self.coordinate_system,
            "average_confidence": self.average_confidence,
            "applied_ops": list(self.applied_ops),
            "warnings": list(self.warnings),
            "lines": [ln.to_dict() for ln in self.lines],
            "metadata": dict(self.metadata),
        }


class OCREngine(ABC):
    """Abstract base class for strictly offline, CPU-only OCR adapters."""

    engine_name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True only when the engine and its local assets are ready offline."""

    @abstractmethod
    def get_status(self) -> dict[str, Any]:
        """Return diagnostic availability status without downloading anything."""

    @abstractmethod
    def recognize(self, image: np.ndarray, language: str = "en") -> OCRResult:
        """Run OCR on an in-memory BGR or grayscale numpy image."""
