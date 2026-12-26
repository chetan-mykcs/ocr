"""Static offline-security audit for backend/app/ and frontend/."""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_APP = PROJECT_ROOT / "backend" / "app"
FRONTEND_DIR = PROJECT_ROOT / "frontend"

# Match any external http:// or https:// URL that is NOT localhost / 127.0.0.1
_EXTERNAL_URL_RE = re.compile(r"https?://(?!localhost\b|127\.0\.0\.1\b)[^\s'\"<>)]+", re.IGNORECASE)

_FORBIDDEN_IMPORTS = (
    "openai",
    "anthropic",
    "google.generativeai",
    "boto3",
    "azure.ai",
    "sentry_sdk",
    "posthog",
    "mixpanel",
    "requests",
    "urllib.request",
)


def _iter_source_files(root: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if not root.exists():
        return []
    return [
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in suffixes and "__pycache__" not in p.parts
    ]


def test_no_external_http_urls_in_backend_app() -> None:
    violations: list[str] = []
    for path in _iter_source_files(BACKEND_APP, (".py",)):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for idx, line in enumerate(text.splitlines(), start=1):
            for match in _EXTERNAL_URL_RE.findall(line):
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{idx}: {match}")
    assert not violations, "External HTTP URLs found in backend/app/:\n" + "\n".join(violations)


def test_no_external_urls_or_cdns_in_frontend() -> None:
    violations: list[str] = []
    for path in _iter_source_files(FRONTEND_DIR, (".html", ".css", ".js")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for idx, line in enumerate(text.splitlines(), start=1):
            for match in _EXTERNAL_URL_RE.findall(line):
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{idx}: {match}")
    assert not violations, "External URLs/CDNs found in frontend/:\n" + "\n".join(violations)


def test_no_cloud_sdks_or_telemetry_imports_in_backend_app() -> None:
    import_re = re.compile(r"^\s*(?:from|import)\s+(" + "|".join(re.escape(m) for m in _FORBIDDEN_IMPORTS) + r")\b")
    violations: list[str] = []
    for path in _iter_source_files(BACKEND_APP, (".py",)):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for idx, line in enumerate(text.splitlines(), start=1):
            if import_re.search(line):
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{idx}: {line.strip()}")
    assert not violations, "Forbidden cloud/telemetry/network imports found:\n" + "\n".join(violations)
