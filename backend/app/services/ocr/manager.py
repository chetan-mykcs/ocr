"""OCR engine manager selecting the first available offline CPU engine.

Selection order: RapidOCR -> PaddleOCR -> Tesseract.
Supports explicit engine preference for testing/benchmarking and surfaces
structured warnings when no offline OCR engine is available.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from .base import OCREngine, OCRResult
from .paddleocr_engine import PaddleOCREngine
from .rapidocr_engine import RapidOCREngine
from .tesseract_engine import TesseractEngine


class OCRUnavailableError(RuntimeError):
    """Raised when no offline OCR engine is available for a requested task."""

    def __init__(self, message: str, statuses: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.statuses = statuses or []


class OCRManager:
    """Manages registered offline OCR engines and dispatches recognition requests."""

    DEFAULT_PRIORITY = ("rapidocr", "paddleocr", "tesseract")

    def __init__(
        self,
        engines: list[OCREngine] | None = None,
        preferred_engine: str | None = None,
    ) -> None:
        if engines is not None:
            self._engines: dict[str, OCREngine] = {e.engine_name: e for e in engines}
        else:
            self._engines = {
                "rapidocr": RapidOCREngine(),
                "paddleocr": PaddleOCREngine(),
                "tesseract": TesseractEngine(),
            }
        self.preferred_engine = preferred_engine.lower() if preferred_engine else None

    def get_engine_statuses(self) -> list[dict[str, Any]]:
        """Return availability diagnostics for every registered engine."""
        statuses: list[dict[str, Any]] = []
        for name in self.DEFAULT_PRIORITY:
            eng = self._engines.get(name)
            if eng is not None:
                statuses.append(eng.get_status())
        for name, eng in self._engines.items():
            if name not in self.DEFAULT_PRIORITY:
                statuses.append(eng.get_status())
        return statuses

    def get_active_engine(self, preferred: str | None = None) -> OCREngine | None:
        """Select the preferred engine (if requested) or first available offline engine."""
        choice = (preferred or self.preferred_engine or "").strip().lower()
        if choice and choice != "auto":
            eng = self._engines.get(choice)
            if eng is not None and eng.is_available():
                return eng
            return None

        for name in self.DEFAULT_PRIORITY:
            eng = self._engines.get(name)
            if eng is not None and eng.is_available():
                return eng
        for name, eng in self._engines.items():
            if name not in self.DEFAULT_PRIORITY and eng.is_available():
                return eng
        return None

    def get_active_engine_name(self, preferred: str | None = None) -> str | None:
        engine = self.get_active_engine(preferred=preferred)
        return engine.engine_name if engine is not None else None

    def is_ocr_available(self, preferred: str | None = None) -> bool:
        return self.get_active_engine(preferred=preferred) is not None

    def recognize(
        self,
        image: np.ndarray,
        language: str = "en",
        preferred_engine: str | None = None,
    ) -> OCRResult:
        """Run OCR with the selected offline engine or raise ``OCRUnavailableError``."""
        engine = self.get_active_engine(preferred=preferred_engine)
        if engine is None:
            choice = preferred_engine or self.preferred_engine
            msg = (
                f"Requested OCR engine '{choice}' is unavailable locally."
                if choice and choice.lower() != "auto"
                else "No offline OCR engine is available. Install rapidocr-onnxruntime, PaddleOCR local weights, or Tesseract."
            )
            raise OCRUnavailableError(msg, statuses=self.get_engine_statuses())
        return engine.recognize(image, language=language)
