"""Configurable OpenCV image preprocessing pipeline for offline OCR.

Preserves the original image untouched (always operates on a copy) and returns
both the processed numpy array and an ordered ``applied_ops`` metadata list
for reproducibility (PROJECT.md §6.6).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np


@dataclass(slots=True)
class PreprocessConfig:
    """Knobs controlling which preprocessing operations are applied."""

    max_dimension: int = 3000
    min_dimension: int = 600
    upscale_small: bool = False
    grayscale: bool = True
    denoise: bool = True
    denoise_strength: int = 5  # bilateral filter diameter
    clahe: bool = True
    clahe_clip_limit: float = 2.0
    clahe_tile_grid_size: tuple[int, int] = (8, 8)
    deskew: bool = True
    deskew_max_angle: float = 15.0
    deskew_min_angle: float = 0.5
    adaptive_threshold: bool = False
    adaptive_block_size: int = 31
    adaptive_c: int = 11


@dataclass(slots=True)
class PreprocessResult:
    """Output of preprocessing: transformed image + audit trail."""

    image: np.ndarray
    original_shape: tuple[int, ...]
    processed_shape: tuple[int, ...]
    applied_ops: list[dict[str, Any]] = field(default_factory=list)


def load_image(path: str | Path) -> np.ndarray:
    """Load an image file into a BGR numpy array without touching the source file."""
    file_path = Path(path)
    # Use imdecode(fromfile) to handle Unicode/Windows paths safely.
    raw = np.fromfile(str(file_path), dtype=np.uint8)
    if raw.size == 0:
        raise ValueError(f"Image file is empty or unreadable: {file_path.name}")
    img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Failed to decode image file: {file_path.name}")
    return img


def _estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate small document skew angle in degrees via cv2.minAreaRect."""
    # Invert so ink is white on black background.
    _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    if coords.shape[0] < 100:
        return 0.0
    rect = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))
    angle = float(rect[-1])
    if angle < -45.0:
        angle = 90.0 + angle
    elif angle > 45.0:
        angle = angle - 90.0
    return angle


def _rotate_image(img: np.ndarray, angle: float) -> np.ndarray:
    """Rotate image around its center using white border fill."""
    h, w = img.shape[:2]
    center = (w / 2.0, h / 2.0)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    border_val = 255 if img.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(
        img,
        matrix,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )


def preprocess_image(
    image: np.ndarray | str | Path,
    config: PreprocessConfig | None = None,
) -> PreprocessResult:
    """Run configurable preprocessing without mutating the input image.

    Returns ``PreprocessResult(image, original_shape, processed_shape, applied_ops)``.
    """
    cfg = config or PreprocessConfig()
    src = load_image(image) if isinstance(image, (str, Path)) else image.copy()
    original_shape = tuple(int(v) for v in src.shape)
    applied_ops: list[dict[str, Any]] = []
    work = src

    # 1. Resolution check (downscale huge scans; optionally upscale tiny images)
    h, w = work.shape[:2]
    max_side = max(h, w)
    if max_side > cfg.max_dimension:
        scale = cfg.max_dimension / float(max_side)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        work = cv2.resize(work, (new_w, new_h), interpolation=cv2.INTER_AREA)
        applied_ops.append({"op": "downscale", "scale": round(scale, 4), "size": [new_w, new_h]})
    elif cfg.upscale_small and max_side < cfg.min_dimension and max_side > 0:
        scale = min(2.0, cfg.min_dimension / float(max_side))
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        work = cv2.resize(work, (new_w, new_h), interpolation=cv2.INTER_CUBIC)
        applied_ops.append({"op": "upscale", "scale": round(scale, 4), "size": [new_w, new_h]})

    # 2. Grayscale conversion
    if cfg.grayscale and work.ndim == 3:
        work = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        applied_ops.append({"op": "grayscale"})

    # 3. Light denoising (edge-preserving bilateral filter)
    if cfg.denoise:
        d = max(3, int(cfg.denoise_strength))
        if work.ndim == 2:
            work = cv2.bilateralFilter(work, d=d, sigmaColor=35, sigmaSpace=35)
        else:
            work = cv2.bilateralFilter(work, d=d, sigmaColor=40, sigmaSpace=40)
        applied_ops.append({"op": "bilateral_denoise", "d": d})

    # 4. CLAHE contrast enhancement (only on grayscale or luminance channel)
    if cfg.clahe:
        clahe_obj = cv2.createCLAHE(
            clipLimit=float(cfg.clahe_clip_limit),
            tileGridSize=tuple(cfg.clahe_tile_grid_size),
        )
        if work.ndim == 2:
            work = clahe_obj.apply(work)
        else:
            lab = cv2.cvtColor(work, cv2.COLOR_BGR2LAB)
            l_ch, a_ch, b_ch = cv2.split(lab)
            l_ch = clahe_obj.apply(l_ch)
            work = cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)
        applied_ops.append({"op": "clahe", "clip_limit": cfg.clahe_clip_limit})

    # 5. Deskew via minAreaRect (skip tiny noise angles or extreme rotations)
    if cfg.deskew:
        gray_for_angle = work if work.ndim == 2 else cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        angle = _estimate_skew_angle(gray_for_angle)
        if cfg.deskew_min_angle <= abs(angle) <= cfg.deskew_max_angle:
            work = _rotate_image(work, -angle)
            applied_ops.append({"op": "deskew", "angle_deg": round(angle, 3)})

    # 6. Optional adaptive threshold (off by default; helpful for faded black-and-white scans)
    if cfg.adaptive_threshold:
        gray_for_thresh = work if work.ndim == 2 else cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        block_size = max(3, int(cfg.adaptive_block_size))
        if block_size % 2 == 0:
            block_size += 1
        work = cv2.adaptiveThreshold(
            gray_for_thresh,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block_size,
            int(cfg.adaptive_c),
        )
        applied_ops.append(
            {"op": "adaptive_threshold", "block_size": block_size, "c": int(cfg.adaptive_c)}
        )

    processed_shape = tuple(int(v) for v in work.shape)
    return PreprocessResult(
        image=work,
        original_shape=original_shape,
        processed_shape=processed_shape,
        applied_ops=applied_ops,
    )
