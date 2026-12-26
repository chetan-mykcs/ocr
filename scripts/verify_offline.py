"""Verify isolated offline Python environment, local directories, configs, and imports."""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_DIRS = [
    ".venv",
    ".cache/pip",
    ".cache/hf",
    ".cache/paddle",
    ".cache/tmp",
    "config",
    "models/llm",
    "models/embeddings",
    "models/paddleocr",
    "models/tesseract",
    "models/layout",
    "data/originals",
    "data/rendered_pages",
    "data/extracted",
    "data/indexes",
    "data/exports",
    "data/temp",
    "offline_packages/wheels",
    "offline_packages/system_installers",
    "scripts",
    "benchmarks/documents",
    "benchmarks/ground_truth",
    "benchmarks/reports",
    "docs",
]

REQUIRED_CONFIGS = [
    "config/app.yaml",
    "config/models.yaml",
    "config/processing.yaml",
    "config/security.yaml",
]

CORE_IMPORTS = [
    "fastapi",
    "uvicorn",
    "pydantic",
    "pydantic_settings",
    "yaml",
    "multipart",
    "fitz",  # PyMuPDF
    "docx",  # python-docx
    "openpyxl",
    "pptx",  # python-pptx
    "PIL",  # Pillow
    "numpy",
    "cv2",  # opencv-python-headless
    "chardet",
    "httpx",
    "pytest",
]

OPTIONAL_OCR_IMPORTS = [
    "rapidocr_onnxruntime",
    "onnxruntime",
    "paddleocr",
    "pytesseract",
]

SUSPECT_CLOUD_ENV_VARS = [
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "COHERE_API_KEY",
    "MISTRAL_API_KEY",
    "HUGGINGFACE_HUB_TOKEN",
]


def check_venv_isolation() -> dict[str, Any]:
    exe = Path(sys.executable).resolve()
    venv_dir = (PROJECT_ROOT / ".venv").resolve()
    inside_venv = venv_dir in exe.parents
    return {
        "ok": inside_venv,
        "executable": str(exe),
        "expected_venv": str(venv_dir),
    }


def check_directories() -> dict[str, Any]:
    missing = [d for d in REQUIRED_DIRS if not (PROJECT_ROOT / d).is_dir()]
    return {"ok": len(missing) == 0, "missing": missing, "checked": len(REQUIRED_DIRS)}


def check_configs() -> dict[str, Any]:
    loaded: dict[str, Any] = {}
    errors: list[str] = []
    for rel in REQUIRED_CONFIGS:
        path = PROJECT_ROOT / rel
        if not path.is_file():
            errors.append(f"Missing {rel}")
            continue
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh)
            if not isinstance(data, dict):
                errors.append(f"Invalid YAML root in {rel}")
            else:
                loaded[rel] = data
        except Exception as exc:
            errors.append(f"Failed to parse {rel}: {exc}")

    # Verify offline & localhost constraints
    app_cfg = loaded.get("config/app.yaml", {})
    sec_cfg = loaded.get("config/security.yaml", {})
    if app_cfg.get("runtime", {}).get("offline_runtime") is not True:
        errors.append("config/app.yaml runtime.offline_runtime must be true")
    if app_cfg.get("server", {}).get("host") not in {"127.0.0.1", "localhost"}:
        errors.append("config/app.yaml server.host must be localhost/127.0.0.1")
    if sec_cfg.get("network", {}).get("bind_localhost_only") is not True:
        errors.append("config/security.yaml network.bind_localhost_only must be true")
    if sec_cfg.get("network", {}).get("allow_external_calls") is not False:
        errors.append("config/security.yaml network.allow_external_calls must be false")

    return {"ok": len(errors) == 0, "errors": errors, "loaded_files": list(loaded.keys())}


def check_imports() -> dict[str, Any]:
    core_ok: dict[str, str] = {}
    core_fail: dict[str, str] = {}
    for mod in CORE_IMPORTS:
        try:
            m = importlib.import_module(mod)
            core_ok[mod] = str(getattr(m, "__version__", "installed"))
        except Exception as exc:
            core_fail[mod] = str(exc)

    ocr_status: dict[str, str] = {}
    for mod in OPTIONAL_OCR_IMPORTS:
        try:
            m = importlib.import_module(mod)
            ocr_status[mod] = str(getattr(m, "__version__", "installed"))
        except Exception:
            ocr_status[mod] = "not_installed"

    return {
        "ok": len(core_fail) == 0,
        "core_installed": core_ok,
        "core_failed": core_fail,
        "ocr_engines": ocr_status,
    }


def check_env_leaks() -> dict[str, Any]:
    present = [k for k in SUSPECT_CLOUD_ENV_VARS if os.environ.get(k)]
    return {"ok": True, "cloud_env_vars_present": present}


def main() -> int:
    report = {
        "project_root": str(PROJECT_ROOT),
        "python_version": sys.version.split()[0],
        "venv": check_venv_isolation(),
        "directories": check_directories(),
        "configs": check_configs(),
        "imports": check_imports(),
        "env_audit": check_env_leaks(),
    }
    all_ok = (
        report["venv"]["ok"]
        and report["directories"]["ok"]
        and report["configs"]["ok"]
        and report["imports"]["ok"]
    )
    report["status"] = "PASS" if all_ok else "FAIL"
    print(json.dumps(report, indent=2))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
