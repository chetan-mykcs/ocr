"""Pluggable PaddleOCR adapter loading strictly from local ``models/paddleocr/``.

Gracefully reports unavailable when PaddleOCR or local model weights are missing;
never attempts to download models from the internet at runtime.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .base import OCREngine, OCRLine, OCRResult

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_PADDLE_DIR = _PROJECT_ROOT / "models" / "paddleocr"

_LOCK = threading.Lock()
_INSTANCES: dict[str, Any] = {}


def _has_local_weights(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    return any(directory.rglob("*.pdmodel")) or any(directory.rglob("*.onnx")) or any(directory.rglob("inference.json"))


class PaddleOCREngine(OCREngine):
    """Offline PaddleOCR adapter requiring pre-downloaded local weights."""

    engine_name = "paddleocr"

    def __init__(self, models_dir: str | Path | None = None) -> None:
        self.models_dir = Path(models_dir) if models_dir else _DEFAULT_PADDLE_DIR

    def _has_package(self) -> bool:
        try:
            import paddleocr  # noqa: F401

            return True
        except ImportError:
            return False

    def is_available(self) -> bool:
        return self._has_package() and _has_local_weights(self.models_dir)

    def _get_engine(self, language: str) -> tuple[Any, str | None]:
        key = language.lower()
        if key in _INSTANCES:
            import paddleocr

            return _INSTANCES[key], getattr(paddleocr, "__version__", None)

        with _LOCK:
            if key not in _INSTANCES:
                import paddleocr
                from paddleocr import PaddleOCR

                det_dir = self.models_dir / "det"
                rec_dir = self.models_dir / "rec"
                cls_dir = self.models_dir / "cls"
                kwargs: dict[str, Any] = {
                    "use_angle_cls": cls_dir.is_dir(),
                    "lang": language,
                    "use_gpu": False,
                    "show_log": False,
                }
                if det_dir.is_dir():
                    kwargs["det_model_dir"] = str(det_dir)
                if rec_dir.is_dir():
                    kwargs["rec_model_dir"] = str(rec_dir)
                if cls_dir.is_dir():
                    kwargs["cls_model_dir"] = str(cls_dir)
                _INSTANCES[key] = PaddleOCR(**kwargs)
            else:
                import paddleocr

            return _INSTANCES[key], getattr(paddleocr, "__version__", None)

    def get_status(self) -> dict[str, Any]:
        has_pkg = self._has_package()
        has_weights = _has_local_weights(self.models_dir)
        available = has_pkg and has_weights
        reason = None
        if not has_pkg:
            reason = "paddleocr package is not installed."
        elif not has_weights:
            reason = f"No local PaddleOCR model weights found under {self.models_dir}."
        return {
            "engine": self.engine_name,
            "available": available,
            "offline": True,
            "package_installed": has_pkg,
            "local_weights_found": has_weights,
            "reason": reason,
        }

    def recognize(self, image: np.ndarray, language: str = "en") -> OCRResult:
        if not self.is_available():
            raise RuntimeError("PaddleOCR engine is unavailable locally (missing package or weights).")

        engine, version = self._get_engine(language)
        h, w = image.shape[:2]
        ocr_input = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR) if image.ndim == 2 else image
        raw = engine.ocr(ocr_input, cls=True)

        lines: list[OCRLine] = []
        if raw:
            page_items = raw[0] if isinstance(raw, list) and len(raw) > 0 and isinstance(raw[0], list) else raw
            for entry in page_items or []:
                if not entry or len(entry) < 2:
                    continue
                quad, rec = entry[0], entry[1]
                if not isinstance(rec, (list, tuple)) or len(rec) < 2:
                    continue
                text = str(rec[0]).strip()
                if not text:
                    continue
                try:
                    pts = [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in quad]
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    bbox = [min(xs), min(ys), max(xs), max(ys)]
                except (TypeError, ValueError, IndexError):
                    pts = None
                    bbox = [0.0, 0.0, 0.0, 0.0]
                try:
                    conf = round(float(rec[1]), 4)
                except (TypeError, ValueError):
                    conf = None
                lines.append(OCRLine(text=text, bbox=bbox, confidence=conf, polygon=pts, language=language))

        lines.sort(key=lambda ln: (round(ln.bbox[1] / 12.0), ln.bbox[0]))

        return OCRResult(
            lines=lines,
            engine_name=self.engine_name,
            model_version=version,
            language=language,
            image_size=(int(w), int(h)),
            coordinate_system="image_pixels",
        )
