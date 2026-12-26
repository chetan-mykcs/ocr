"""Offline CPU OCR engines package."""

from .base import OCREngine, OCRLine, OCRResult
from .manager import OCRManager, OCRUnavailableError
from .paddleocr_engine import PaddleOCREngine
from .rapidocr_engine import RapidOCREngine
from .tesseract_engine import TesseractEngine

__all__ = [
    "OCREngine",
    "OCRLine",
    "OCRResult",
    "OCRManager",
    "OCRUnavailableError",
    "RapidOCREngine",
    "PaddleOCREngine",
    "TesseractEngine",
]
