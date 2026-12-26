"""Configuration loader strictly scoped inside the project root."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _resolve_inside_root(project_root: Path, raw_path: str | Path) -> Path:
    """Resolve a path relative to project_root and reject paths escaping it."""
    root = project_root.resolve()
    candidate = Path(raw_path)
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Configured path escapes project root: {raw_path!r}") from exc
    return resolved


def _load_yaml_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


class AppConfig(BaseModel):
    name: str = "Universal Offline Document Intelligence System"
    version: str = "0.1.0"
    host: str = "127.0.0.1"
    port: int = 8000
    offline_runtime: bool = True
    telemetry_enabled: bool = False
    debug: bool = False
    data_dir: str = "data"
    models_dir: str = "models"
    database_path: str = "data/app.db"
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:8000",
            "http://localhost:8000",
            "http://127.0.0.1:4200",
            "http://localhost:4200",
        ]
    )


class ModelsConfig(BaseModel):
    llm_enabled: bool = False
    llm_model_path: str = "models/llm"
    llm_max_loaded: int = 1
    llm_context_length: int = 4096
    embeddings_enabled: bool = False
    embeddings_model_path: str = "models/embeddings"
    ocr_engine_priority: list[str] = Field(
        default_factory=lambda: ["rapidocr", "paddleocr", "tesseract"]
    )
    paddleocr_model_path: str = "models/paddleocr"
    tesseract_model_path: str = "models/tesseract"
    layout_model_path: str = "models/layout"


class ProcessingConfig(BaseModel):
    ocr_workers: int = 1
    pdf_render_dpi: int = 200
    pdf_digital_text_min_chars: int = 40
    max_pages_per_pdf: int = 500
    max_ram_mb: int = 12288
    chunk_size_chars: int = 1000
    chunk_overlap_chars: int = 150
    enable_preprocessing: bool = True
    sequential_page_processing: bool = True


class SecurityConfig(BaseModel):
    max_upload_size_mb: int = 100
    max_zip_entries: int = 2000
    max_zip_uncompressed_mb: int = 250
    allowed_extensions: list[str] = Field(
        default_factory=lambda: [
            ".pdf",
            ".png",
            ".jpg",
            ".jpeg",
            ".tif",
            ".tiff",
            ".bmp",
            ".docx",
            ".xlsx",
            ".xlsm",
            ".pptx",
            ".csv",
            ".txt",
            ".md",
        ]
    )
    prompt_max_chars: int = 4000
    evidence_max_chars_per_block: int = 12000
    localhost_only: bool = True


class Settings(BaseModel):
    project_root: Path
    app: AppConfig = Field(default_factory=AppConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    processing: ProcessingConfig = Field(default_factory=ProcessingConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)

    model_config = {"arbitrary_types_allowed": True}

    @property
    def data_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.app.data_dir)

    @property
    def originals_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.data_dir / "originals")

    @property
    def rendered_pages_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.data_dir / "rendered_pages")

    @property
    def extracted_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.data_dir / "extracted")

    @property
    def indexes_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.data_dir / "indexes")

    @property
    def exports_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.data_dir / "exports")

    @property
    def temp_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.data_dir / "temp")

    @property
    def database_path(self) -> Path:
        return _resolve_inside_root(self.project_root, self.app.database_path)

    @property
    def models_dir(self) -> Path:
        return _resolve_inside_root(self.project_root, self.app.models_dir)

    @property
    def max_upload_size_bytes(self) -> int:
        return int(self.security.max_upload_size_mb) * 1024 * 1024

    def resolve_path(self, raw_path: str | Path) -> Path:
        return _resolve_inside_root(self.project_root, raw_path)

    def ensure_directories(self) -> None:
        for path in (
            self.data_dir,
            self.originals_dir,
            self.rendered_pages_dir,
            self.extracted_dir,
            self.indexes_dir,
            self.exports_dir,
            self.temp_dir,
            self.models_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def _extract_app_config(raw: dict[str, Any]) -> dict[str, Any]:
    app_section = raw.get("app") if isinstance(raw.get("app"), dict) else raw
    server = raw.get("server") if isinstance(raw.get("server"), dict) else {}
    paths = raw.get("paths") if isinstance(raw.get("paths"), dict) else {}
    result: dict[str, Any] = {}
    for key in AppConfig.model_fields:
        if key in app_section:
            result[key] = app_section[key]
        elif key in server:
            result[key] = server[key]
        elif key in paths:
            result[key] = paths[key]
        elif key in raw:
            result[key] = raw[key]
    return result


def _extract_flat(raw: dict[str, Any], model_cls: type[BaseModel]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for value in raw.values():
        if isinstance(value, dict):
            for k, v in value.items():
                if k in model_cls.model_fields:
                    merged[k] = v
    for k, v in raw.items():
        if k in model_cls.model_fields:
            merged[k] = v
    return merged


def _build_settings(project_root: Path | None = None) -> Settings:
    root = (project_root or PROJECT_ROOT).resolve()
    config_dir = root / "config"

    app_raw = _load_yaml_file(config_dir / "app.yaml")
    models_raw = _load_yaml_file(config_dir / "models.yaml")
    processing_raw = _load_yaml_file(config_dir / "processing.yaml")
    security_raw = _load_yaml_file(config_dir / "security.yaml")

    settings = Settings(
        project_root=root,
        app=AppConfig.model_validate(_extract_app_config(app_raw)),
        models=ModelsConfig.model_validate(_extract_flat(models_raw, ModelsConfig)),
        processing=ProcessingConfig.model_validate(_extract_flat(processing_raw, ProcessingConfig)),
        security=SecurityConfig.model_validate(_extract_flat(security_raw, SecurityConfig)),
    )
    # Validate all resolved directories stay inside project root.
    _ = settings.data_dir
    _ = settings.models_dir
    _ = settings.database_path
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance loaded from config/*.yaml."""
    return _build_settings()


def reload_settings(project_root: Path | None = None) -> Settings:
    """Clear cache and reload settings (useful for tests)."""
    get_settings.cache_clear()
    if project_root is not None:
        return _build_settings(project_root)
    return get_settings()
