"""Download required external runtime & model assets into their exact project paths.

Setup-time script ONLY (never imported or invoked at application runtime).
Uses Python standard library only so it works before installing packages.

Behavior:
- If an asset is already downloaded (and matches expected size/SHA-256 where pinned),
  prints a clear message and skips downloading.
- If an asset is missing, downloads it directly to the folder where the app uses it
  (via a temporary `.part` file and atomic rename) and verifies integrity.

Usage:
    python scripts/download_assets.py
    python scripts/download_assets.py --check-only
    python scripts/download_assets.py --skip-hash   # faster check using file size only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

LLAMA_CPP_RELEASE = "b13718"
LLAMA_CPP_ARCHIVE_NAME = f"llama-{LLAMA_CPP_RELEASE}-bin-win-cpu-x64.zip"
LLAMA_CPP_URL = (
    f"https://github.com/ggml-org/llama.cpp/releases/download/"
    f"{LLAMA_CPP_RELEASE}/{LLAMA_CPP_ARCHIVE_NAME}"
)

MODEL_FILENAME = "qwen2.5-3b-instruct-q4_k_m.gguf"
MODEL_URL = (
    f"https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/{MODEL_FILENAME}"
)
MODEL_EXPECTED_SIZE = 2104932768
MODEL_EXPECTED_SHA256 = "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d"


def _load_manifest_defaults() -> dict[str, Any]:
    """Read pinned values from models/llm/manifest.json if present."""
    manifest_path = PROJECT_ROOT / "models" / "llm" / "manifest.json"
    if not manifest_path.is_file():
        return {}
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _download_file(url: str, dest: Path, label: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "offline-doc-intel-setup/1.0"})

    print(f"[DOWNLOAD] {label}")
    print(f"           From: {url}")
    print(f"           To:   {dest}")

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            last_pct = -1
            with part.open("wb") as out:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if total > 0:
                        pct = int(downloaded * 100 / total)
                        if pct != last_pct and (pct % 5 == 0 or pct == 100):
                            print(
                                f"           Progress: {pct:3d}% "
                                f"({_format_mb(downloaded)} / {_format_mb(total)})",
                                flush=True,
                            )
                            last_pct = pct
                    elif downloaded % (20 * 1024 * 1024) < 1024 * 1024:
                        print(f"           Downloaded: {_format_mb(downloaded)}", flush=True)
    except urllib.error.URLError as exc:
        if part.exists():
            part.unlink(missing_ok=True)
        raise RuntimeError(f"Download failed for {label}: {exc}") from exc
    except Exception:
        if part.exists():
            part.unlink(missing_ok=True)
        raise

    part.replace(dest)
    print(f"[DONE]     Saved {dest.name} ({_format_mb(dest.stat().st_size)})")


def _safe_extract_zip(archive: Path, target_dir: Path) -> None:
    """Extract zip safely into target_dir (blocks path traversal / zip-slip)."""
    target_dir.mkdir(parents=True, exist_ok=True)
    target_resolved = target_dir.resolve()
    with zipfile.ZipFile(archive, "r") as zf:
        for member in zf.infolist():
            member_path = (target_dir / member.filename).resolve()
            if not str(member_path).startswith(str(target_resolved)):
                raise RuntimeError(f"Unsafe path in archive: {member.filename}")
        zf.extractall(target_dir)


def ensure_llama_runtime(*, check_only: bool, force: bool) -> bool:
    runtime_dir = PROJECT_ROOT / "models" / "llm" / "runtime"
    archive_path = PROJECT_ROOT / "offline_packages" / "system_installers" / LLAMA_CPP_ARCHIVE_NAME
    server_exe = runtime_dir / "llama-server.exe"
    completion_exe = runtime_dir / "llama-completion.exe"

    if not force and server_exe.is_file() and completion_exe.is_file():
        print(f"[OK]       Already downloaded: llama.cpp CPU runtime ({runtime_dir})")
        return True

    if check_only:
        print(f"[MISSING]  llama.cpp CPU runtime not found in {runtime_dir}")
        return False

    if force or not archive_path.is_file():
        _download_file(LLAMA_CPP_URL, archive_path, f"llama.cpp {LLAMA_CPP_RELEASE} Windows x64 CPU")
    else:
        print(f"[INFO]     Found existing archive, skipping download: {archive_path}")

    print(f"[EXTRACT]  Extracting {archive_path.name} -> {runtime_dir}")
    _safe_extract_zip(archive_path, runtime_dir)

    if not (server_exe.is_file() and completion_exe.is_file()):
        raise RuntimeError(
            f"Extraction finished, but llama-server.exe / llama-completion.exe not found in {runtime_dir}"
        )
    print(f"[OK]       Runtime ready at {runtime_dir}")
    return True


def ensure_llm_model(*, check_only: bool, force: bool, skip_hash: bool) -> bool:
    manifest = _load_manifest_defaults()
    filename = manifest.get("filename") or MODEL_FILENAME
    expected_size = int(manifest.get("size_bytes") or MODEL_EXPECTED_SIZE)
    expected_sha256 = str(manifest.get("sha256") or MODEL_EXPECTED_SHA256).lower()

    model_path = PROJECT_ROOT / "models" / "llm" / filename

    if not force and model_path.is_file():
        actual_size = model_path.stat().st_size
        if actual_size == expected_size:
            if skip_hash:
                print(
                    f"[OK]       Already downloaded: {filename} "
                    f"({_format_mb(actual_size)}, size verified)"
                )
                return True
            print(f"[CHECK]    Verifying SHA-256 for existing {filename} ...")
            actual_hash = _sha256_file(model_path)
            if actual_hash == expected_sha256:
                print(f"[OK]       Already downloaded & verified: {model_path}")
                return True
            print(
                f"[WARN]     SHA-256 mismatch for {filename} "
                f"(got {actual_hash[:12]}..., expected {expected_sha256[:12]}...)."
            )
        else:
            print(
                f"[WARN]     Size mismatch for {filename} "
                f"(got {actual_size}, expected {expected_size})."
            )

    if check_only:
        print(f"[MISSING]  LLM model not ready at {model_path}")
        return False

    _download_file(MODEL_URL, model_path, filename)

    actual_size = model_path.stat().st_size
    if actual_size != expected_size:
        raise RuntimeError(
            f"Downloaded {filename} size mismatch: got {actual_size}, expected {expected_size}"
        )
    if not skip_hash:
        print(f"[CHECK]    Verifying SHA-256 for downloaded {filename} ...")
        actual_hash = _sha256_file(model_path)
        if actual_hash != expected_sha256:
            raise RuntimeError(
                f"Downloaded {filename} SHA-256 mismatch: "
                f"got {actual_hash}, expected {expected_sha256}"
            )
    print(f"[OK]       Model ready & verified at {model_path}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download required offline runtime & GGUF model assets into project folders."
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Only check if required assets are already present; do not download.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and re-extract assets even if already present.",
    )
    parser.add_argument(
        "--skip-hash",
        action="store_true",
        help="Skip SHA-256 verification for faster local checks (checks exact byte size only).",
    )
    args = parser.parse_args()

    print(f"Project root: {PROJECT_ROOT}")
    ok_runtime = ensure_llama_runtime(check_only=args.check_only, force=args.force)
    ok_model = ensure_llm_model(
        check_only=args.check_only,
        force=args.force,
        skip_hash=args.skip_hash,
    )

    if ok_runtime and ok_model:
        print("\nAll required offline assets are already in place and ready.")
        return 0
    if args.check_only:
        print("\nOne or more assets are missing. Run: python scripts/download_assets.py")
        return 1
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[CANCELLED] Download interrupted by user.")
        sys.exit(130)
    except Exception as err:
        print(f"\n[ERROR] {err}", file=sys.stderr)
        sys.exit(1)
