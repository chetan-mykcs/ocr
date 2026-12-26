"""Tests for OCRManager graceful detection and real offline CPU OCR on a synthetic invoice PNG."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from backend.app.services.ocr import OCRManager


def _get_font(size: int = 28) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in ("arial.ttf", "DejaVuSans.ttf", "consola.ttf"):
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _create_synthetic_invoice_png(path: Path) -> tuple[Path, list[str]]:
    expected_tokens = ["TAX INVOICE", "INV-2026-00421", "27AABCU9603R1ZM", "18500.50"]
    img = Image.new("RGB", (960, 400), color="white")
    draw = ImageDraw.Draw(img)
    title_font = _get_font(34)
    body_font = _get_font(28)

    draw.rectangle([20, 20, 940, 380], outline="black", width=3)
    draw.text((50, 45), "TAX INVOICE", fill="black", font=title_font)
    draw.text((50, 120), "Invoice Number: INV-2026-00421", fill="black", font=body_font)
    draw.text((50, 190), "GSTIN: 27AABCU9603R1ZM", fill="black", font=body_font)
    draw.text((50, 260), "Grand Total: 18500.50 INR", fill="black", font=body_font)
    img.save(str(path))
    return path, expected_tokens


def test_ocr_manager_graceful_detection() -> None:
    mgr = OCRManager()
    statuses = mgr.get_engine_statuses()
    assert isinstance(statuses, list)
    assert len(statuses) >= 1
    assert any(s.get("available") for s in statuses), f"No offline OCR engine available: {statuses}"
    active = mgr.get_active_engine_name()
    assert active is not None
    assert mgr.is_ocr_available() is True


def test_offline_cpu_ocr_synthetic_invoice_extraction_and_benchmark(tmp_path: Path) -> None:
    invoice_path, expected_tokens = _create_synthetic_invoice_png(tmp_path / "synthetic_invoice.png")
    image_arr = np.array(Image.open(invoice_path).convert("RGB"))

    mgr = OCRManager()
    t0 = time.perf_counter()
    result = mgr.recognize(image_arr, language="en")
    latency_ms = (time.perf_counter() - t0) * 1000.0

    assert result.engine_name
    assert len(result.lines) >= 3
    full_text = "\n".join(line.text for line in result.lines).upper()

    # Check bounding boxes and confidence scores
    for line in result.lines:
        assert line.text.strip() != ""
        assert line.bbox is not None and len(line.bbox) == 4
        assert 0.0 <= line.confidence <= 1.0

    matched = [tok for tok in expected_tokens if tok.upper() in full_text]
    token_accuracy = len(matched) / len(expected_tokens)

    # Print benchmark info so pytest -s / summary captures it clearly
    print(
        f"\n[OCR_BENCHMARK] engine={result.engine_name} "
        f"latency_ms={latency_ms:.1f} lines={len(result.lines)} "
        f"avg_conf={result.average_confidence if hasattr(result, 'average_confidence') else sum(l.confidence for l in result.lines)/len(result.lines):.3f} "
        f"token_accuracy={token_accuracy:.2f} ({len(matched)}/{len(expected_tokens)})"
    )

    assert token_accuracy >= 0.75, f"Low OCR accuracy {token_accuracy:.2f}. Extracted:\n{full_text}"
    assert latency_ms < 30000.0
