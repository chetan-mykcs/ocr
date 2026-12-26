"""Local CPU RapidOCR (ONNX Runtime) adapter.

Uses bundled ONNX models shipped inside the ``rapidocr_onnxruntime`` wheel
with zero internet calls and a lazy singleton loader to avoid repeated RAM spikes.
"""

from __future__ import annotations

import threading
from typing import Any

import cv2
import numpy as np

from .base import OCREngine, OCRLine, OCRResult

_LOCK = threading.Lock()
_SHARED_INSTANCE: Any = None
_SHARED_VERSION: str | None = None


def _quad_to_bbox(quad: Any) -> tuple[list[float], list[list[float]] | None]:
    try:
        pts = [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in quad]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return [min(xs), min(ys), max(xs), max(ys)], pts
    except (TypeError, ValueError, IndexError):
        return [0.0, 0.0, 0.0, 0.0], None


class RapidOCREngine(OCREngine):
    """Offline CPU OCR adapter powered by ``rapidocr_onnxruntime``."""

    engine_name = "rapidocr"

    def __init__(self) -> None:
        self._available_cache: bool | None = None

    def is_available(self) -> bool:
        if self._available_cache is not None:
            return self._available_cache
        try:
            import rapidocr_onnxruntime  # noqa: F401

            self._available_cache = True
        except ImportError:
            self._available_cache = False
        return self._available_cache

    def _get_engine(self) -> tuple[Any, str | None]:
        global _SHARED_INSTANCE, _SHARED_VERSION
        if _SHARED_INSTANCE is not None:
            return _SHARED_INSTANCE, _SHARED_VERSION

        with _LOCK:
            if _SHARED_INSTANCE is None:
                import rapidocr_onnxruntime
                from rapidocr_onnxruntime import RapidOCR

                _SHARED_VERSION = getattr(rapidocr_onnxruntime, "__version__", "bundled")
                _SHARED_INSTANCE = RapidOCR()
        return _SHARED_INSTANCE, _SHARED_VERSION

    def get_status(self) -> dict[str, Any]:
        available = self.is_available()
        version = None
        if available:
            try:
                import rapidocr_onnxruntime

                version = getattr(rapidocr_onnxruntime, "__version__", "installed")
            except ImportError:
                available = False
        return {
            "engine": self.engine_name,
            "available": available,
            "offline": True,
            "version": version,
            "reason": None if available else "rapidocr_onnxruntime is not installed in this environment.",
        }

    def recognize(self, image: np.ndarray, language: str = "en") -> OCRResult:
        if not self.is_available():
            raise RuntimeError("RapidOCR engine is unavailable (rapidocr_onnxruntime not installed).")

        engine, version = self._get_engine()
        h, w = image.shape[:2]
        # RapidOCR accepts BGR or RGB 3-channel arrays reliably.
        ocr_input = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR) if image.ndim == 2 else image

        raw_result, elapsed = engine(ocr_input)
        lines: list[OCRLine] = []

        if raw_result:
            for entry in raw_result:
                if not entry or len(entry) < 3:
                    continue
                quad, text, score = entry[0], str(entry[1]).strip(), entry[2]
                if not text:
                    continue
                bbox, polygon = _quad_to_bbox(quad)
                try:
                    conf = round(float(score), 4)
                except (TypeError, ValueError):
                    conf = None
                lines.append(
                    OCRLine(
                        text=text,
                        bbox=bbox,
                        confidence=conf,
                        polygon=polygon,
                        language=language,
                    )
                )

        # Sort lines roughly top-to-bottom, left-to-right for deterministic reading order.
        lines.sort(key=lambda ln: (round(ln.bbox[1] / 12.0), ln.bbox[0]))

        return OCRResult(
            lines=lines,
            engine_name=self.engine_name,
            model_version=version,
            language=language,
            image_size=(int(w), int(h)),
            coordinate_system="image_pixels",
            metadata={"elapsed_sec": elapsed} if elapsed is not None else {},
        )
