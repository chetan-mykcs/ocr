"""Local Tesseract OCR adapter.

Checks strictly for a local binary under ``models/tesseract/`` or system ``PATH``.
Never downloads binaries or language packs at runtime.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .base import OCREngine, OCRLine, OCRResult

# backend/app/services/ocr/tesseract_engine.py -> project root is parents[4]
_PROJECT_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_TESSERACT_DIR = _PROJECT_ROOT / "models" / "tesseract"


def _find_tesseract_binary(local_dir: Path) -> Path | None:
    candidates = [
        local_dir / "tesseract.exe",
        local_dir / "bin" / "tesseract.exe",
        local_dir / "tesseract",
        local_dir / "bin" / "tesseract",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("tesseract")
    return Path(found) if found else None


def _find_tessdata_dir(local_dir: Path) -> Path | None:
    for cand in (local_dir / "tessdata", local_dir):
        if cand.is_dir() and any(cand.glob("*.traineddata")):
            return cand
    return None


class TesseractEngine(OCREngine):
    """Offline Tesseract CLI / pytesseract adapter."""

    engine_name = "tesseract"

    def __init__(self, models_dir: str | Path | None = None) -> None:
        self.models_dir = Path(models_dir) if models_dir else _DEFAULT_TESSERACT_DIR
        self._binary = _find_tesseract_binary(self.models_dir)
        self._tessdata = _find_tessdata_dir(self.models_dir)

    def _has_pytesseract(self) -> bool:
        try:
            import pytesseract  # noqa: F401

            return True
        except ImportError:
            return False

    def is_available(self) -> bool:
        return self._binary is not None and self._has_pytesseract()

    def _get_version(self) -> str | None:
        if not self._binary:
            return None
        try:
            proc = subprocess.run(
                [str(self._binary), "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            first = (proc.stdout or proc.stderr or "").splitlines()
            return first[0].strip() if first else None
        except (OSError, subprocess.SubprocessError):
            return None

    def get_status(self) -> dict[str, Any]:
        has_pkg = self._has_pytesseract()
        available = self._binary is not None and has_pkg
        reason = None
        if self._binary is None:
            reason = f"Tesseract binary not found in {self.models_dir} or PATH."
        elif not has_pkg:
            reason = "pytesseract Python package is not installed."
        return {
            "engine": self.engine_name,
            "available": available,
            "offline": True,
            "binary_found": self._binary is not None,
            "tessdata_found": self._tessdata is not None,
            "version": self._get_version() if self._binary else None,
            "reason": reason,
        }

    def recognize(self, image: np.ndarray, language: str = "en") -> OCRResult:
        if not self.is_available():
            raise RuntimeError("Tesseract OCR engine is unavailable locally.")

        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = str(self._binary)
        h, w = image.shape[:2]
        ocr_img = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

        lang_map = {"en": "eng", "hi": "hin", "en+hi": "eng+hin", "hin": "hin", "eng": "eng"}
        tess_lang = lang_map.get(language.lower(), language)
        config = f'--tessdata-dir "{self._tessdata}"' if self._tessdata else ""

        data = pytesseract.image_to_data(
            ocr_img,
            lang=tess_lang,
            config=config,
            output_type=pytesseract.Output.DICT,
        )

        # Group word tokens into lines by (block_num, par_num, line_num)
        grouped: dict[tuple[int, int, int], list[tuple[str, int, int, int, int, float | None]]] = {}
        n_items = len(data.get("text", []))
        for i in range(n_items):
            txt = str(data["text"][i]).strip()
            if not txt:
                continue
            key = (int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i]))
            left = int(data["left"][i])
            top = int(data["top"][i])
            right = left + int(data["width"][i])
            bottom = top + int(data["height"][i])
            raw_conf = data["conf"][i]
            try:
                conf_val = float(raw_conf)
                conf = round(conf_val / 100.0, 4) if conf_val >= 0 else None
            except (TypeError, ValueError):
                conf = None
            grouped.setdefault(key, []).append((txt, left, top, right, bottom, conf))

        lines: list[OCRLine] = []
        for tokens in grouped.values():
            line_text = " ".join(t[0] for t in tokens)
            x0 = min(t[1] for t in tokens)
            y0 = min(t[2] for t in tokens)
            x1 = max(t[3] for t in tokens)
            y1 = max(t[4] for t in tokens)
            confs = [t[5] for t in tokens if t[5] is not None]
            avg_conf = round(sum(confs) / len(confs), 4) if confs else None
            lines.append(
                OCRLine(
                    text=line_text,
                    bbox=[float(x0), float(y0), float(x1), float(y1)],
                    confidence=avg_conf,
                    language=tess_lang,
                )
            )

        lines.sort(key=lambda ln: (ln.bbox[1], ln.bbox[0]))

        return OCRResult(
            lines=lines,
            engine_name=self.engine_name,
            model_version=self._get_version(),
            language=tess_lang,
            image_size=(int(w), int(h)),
            coordinate_system="image_pixels",
        )
